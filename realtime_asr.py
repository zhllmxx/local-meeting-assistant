"""Continuous Doubao Realtime transcription for an already-open PCM pipe."""

import asyncio
import base64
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
    on_audio: Callable[[bytes], None],
    on_reconnect: Callable[[], None],
) -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=PACKET_BYTES * 10)
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), pipe)
    offset_bytes = 0
    eof = False

    async def run_connection(client: aiohttp.ClientSession, output: BinaryIO | None, connection: int) -> None:
        nonlocal offset_bytes, eof
        base_ms = offset_bytes // BYTES_PER_MS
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
            on_event(connection, base_ms, event)

            async def pump() -> None:
                nonlocal offset_bytes, eof
                while not eof:
                    try:
                        chunk = await reader.readexactly(PACKET_BYTES)
                    except asyncio.IncompleteReadError as exc:
                        chunk = exc.partial
                        eof = True
                    chunk = chunk[:len(chunk) - len(chunk) % 2]
                    if chunk:
                        if output is not None:
                            output.write(chunk)
                        offset_bytes += len(chunk)
                        on_audio(chunk)
                        await send("input_audio_buffer.append", audio=base64.b64encode(chunk).decode("ascii"))
                await send("session.close")

            async def listen() -> None:
                while True:
                    event = await receive()
                    kind = event.get("type")
                    if kind == "session.closed":
                        if not eof:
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
                await sender
                await asyncio.wait_for(receiver, timeout=12)
            finally:
                for task in (sender, receiver):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)

    try:
        writer = recording.open("wb", buffering=0) if recording else nullcontext(None)
        with writer as output:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10)) as client:
                for connection in range(1, 4):
                    try:
                        await run_connection(client, output, connection)
                        return
                    except aiohttp.WSServerHandshakeError as exc:
                        raise RealtimeError(f"火山实时连接返回 HTTP {exc.status}。") from exc
                    except (aiohttp.ClientError, ConnectionError, TimeoutError) as exc:
                        if eof or connection == 3:
                            raise RealtimeError("火山实时连接中断，已收到的转写和问答已保留。") from exc
                        on_reconnect()
                        await asyncio.sleep(0.5 * connection)
    finally:
        transport.close()
