"""Continuous Doubao Realtime transcription for an already-open PCM pipe."""

import asyncio
import base64
import threading
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Any, BinaryIO, Callable

import aiohttp

from settings import value


URL = value("DOUBAO_REALTIME_URL", "wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime")
SAMPLE_RATE = 16000
BYTES_PER_MS = SAMPLE_RATE * 2 // 1000
PACKET_BYTES = BYTES_PER_MS * 100
TRANSCRIPTION_EVENT = "conversation.item.input_audio_transcription."


class RealtimeError(RuntimeError):
    pass


class VoiceprintControl:
    """Thread-safe voiceprint updates for the active realtime connection."""

    def __init__(self, voiceprints: list[str]):
        self._lock = threading.Lock()
        self._voiceprints = list(dict.fromkeys(voiceprints))
        self._generation = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._changed: asyncio.Event | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loop = loop
            self._changed = asyncio.Event()

    def update(self, voiceprints: list[str]) -> bool:
        voiceprints = list(dict.fromkeys(voiceprints))
        with self._lock:
            if voiceprints == self._voiceprints:
                return False
            self._voiceprints = voiceprints
            self._generation += 1
            if self._loop is not None and self._changed is not None and self._loop.is_running():
                try:
                    self._loop.call_soon_threadsafe(self._changed.set)
                except RuntimeError:
                    pass
            return True

    def begin_connection(self) -> tuple[list[str], int]:
        with self._lock:
            if self._changed is not None:
                self._changed.clear()
            return list(self._voiceprints), self._generation

    def is_current(self, generation: int) -> bool:
        with self._lock:
            return generation == self._generation

    async def wait_for_change(self) -> None:
        event = self._changed
        if event is not None:
            await event.wait()


def request_config(voiceprints: list[str]) -> dict[str, Any]:
    controls: dict[str, Any] = {"enable_speaker_info": True}
    if voiceprints:
        controls.update(ssd_mode=2, voiceprints=[{"id": speaker} for speaker in voiceprints])
    return {
        "session": {"type": "transcription", "audio": {"input": {
            "format": {"type": "pcm", "rate": SAMPLE_RATE},
            "transcription": {"model": "seed-asr-realtime-2.0", "delay": "medium"},
            "turn_detection": {"type": "server_vad", "silence_duration_ms": 800},
        }}},
        "extension": {"request": controls},
    }


async def stream_audio(
    pipe: BinaryIO,
    *,
    key: str,
    voiceprints: list[str],
    recording: Path | None,
    on_event: Callable[[int, int, dict[str, Any]], None],
    on_audio: Callable[[int, bytes], None],
    on_reconnect: Callable[[], None],
    control: VoiceprintControl | None = None,
) -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=PACKET_BYTES * 10)
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), pipe)
    control = control or VoiceprintControl(voiceprints)
    control.bind(loop)
    audio_queue: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue(maxsize=600)
    pending: list[tuple[int, bytes]] = []
    captured_bytes = 0
    source_eof = False
    source_complete = False

    async def capture(output: BinaryIO | None) -> None:
        nonlocal captured_bytes, source_eof
        while not source_eof:
            try:
                chunk = await reader.readexactly(PACKET_BYTES)
            except asyncio.IncompleteReadError as exc:
                chunk = exc.partial
                source_eof = True
            chunk = chunk[:len(chunk) - len(chunk) % 2]
            if chunk:
                if output is not None:
                    output.write(chunk)
                on_audio(captured_bytes, chunk)
                await audio_queue.put((captured_bytes, chunk))
                captured_bytes += len(chunk)
        await audio_queue.put(None)

    async def run_connection(client: aiohttp.ClientSession, connection: int) -> str:
        nonlocal source_eof, source_complete
        voiceprints, generation = control.begin_connection()
        async with client.ws_connect(URL, headers={"X-Api-Key": key}, heartbeat=20) as ws:
            async def send(kind: str, **fields: Any) -> None:
                await ws.send_json({"type": kind, "event_id": uuid.uuid4().hex, **fields})

            async def receive(timeout: float | None = None) -> dict[str, Any]:
                message = await ws.receive(timeout=timeout)
                if message.type != aiohttp.WSMsgType.TEXT:
                    raise ConnectionError("火山实时识别连接已断开。")
                return message.json()

            await send("session.create", **request_config(voiceprints))
            event = await receive(timeout=10)
            if event.get("type") != "session.created":
                code = (event.get("error") or {}).get("code", event.get("type"))
                raise RealtimeError(f"火山实时识别建连失败（{code}）。")
            if not control.is_current(generation):
                await send("session.close")
                while (await receive()).get("type") != "session.closed":
                    pass
                return "reconfigure"

            while True:
                try:
                    frame = audio_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if frame is None:
                    source_eof = True
                    source_complete = True
                    break
                pending.append(frame)
            base_ms = pending[0][0] // BYTES_PER_MS if pending else captured_bytes // BYTES_PER_MS
            on_event(connection, base_ms, event)

            async def pump() -> None:
                nonlocal source_eof, source_complete
                while True:
                    if not control.is_current(generation):
                        return "reconfigure"
                    if pending:
                        frame = pending[0]
                    else:
                        if source_complete:
                            return "eof"
                        audio_task = asyncio.create_task(audio_queue.get())
                        change_task = asyncio.create_task(control.wait_for_change())
                        done, waiting = await asyncio.wait(
                            {audio_task, change_task}, return_when=asyncio.FIRST_COMPLETED,
                        )
                        for task in waiting:
                            task.cancel()
                        await asyncio.gather(*waiting, return_exceptions=True)
                        if audio_task not in done:
                            if control.is_current(generation):
                                continue
                            return "reconfigure"
                        frame = audio_task.result()
                        if frame is None:
                            source_eof = True
                            source_complete = True
                            return "eof"
                        pending.append(frame)
                    await send("input_audio_buffer.append", audio=base64.b64encode(frame[1]).decode("ascii"))
                    pending.pop(0)

            session_closing = False

            async def listen() -> None:
                while True:
                    event = await receive()
                    kind = event.get("type")
                    if kind == "session.closed":
                        if not session_closing:
                            raise ConnectionError("火山实时识别会话提前结束。")
                        return
                    if kind in {"error", "session.failed"}:
                        code = (event.get("error") or {}).get("code", kind)
                        if code in {"audio_input_timeout", "internal_error", "server_overloaded"}:
                            raise ConnectionError(f"火山实时识别中断（{code}）。")
                        raise RealtimeError(f"火山实时识别失败（{code}）。")
                    on_event(connection, base_ms, event)

            sender = asyncio.create_task(pump())
            receiver = asyncio.create_task(listen())
            try:
                done, _ = await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
                if receiver in done:
                    await receiver
                result = await sender
                if result in {"eof", "reconfigure"}:
                    session_closing = True
                    await send("session.close")
                await asyncio.wait_for(receiver, timeout=12)
                return result
            finally:
                for task in (sender, receiver):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)

    try:
        writer = recording.open("wb", buffering=0) if recording else nullcontext(None)
        with writer as output:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10)) as client:
                capture_task = asyncio.create_task(capture(output))
                connection = 0
                failures = 0
                try:
                    while True:
                        connection += 1
                        try:
                            result = await run_connection(client, connection)
                            failures = 0
                            if result == "eof":
                                return
                            on_reconnect()
                        except aiohttp.WSServerHandshakeError as exc:
                            raise RealtimeError(f"火山实时连接返回 HTTP {exc.status}。") from exc
                        except (aiohttp.ClientError, ConnectionError, TimeoutError) as exc:
                            failures += 1
                            if source_eof or failures >= 3:
                                raise RealtimeError("火山实时连接中断，已收到的转写和问答已保留。") from exc
                            on_reconnect()
                            await asyncio.sleep(0.5 * failures)
                finally:
                    if not capture_task.done():
                        capture_task.cancel()
                    await asyncio.gather(capture_task, return_exceptions=True)
    finally:
        transport.close()
