import asyncio
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aiohttp
import app
import realtime_asr


class FakeMessage:
    def __init__(self, payload):
        self.type = aiohttp.WSMsgType.TEXT
        self.payload = payload

    def json(self):
        return self.payload


class FakeWebSocket:
    def __init__(self, client):
        self.client = client
        self.events = asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def send_json(self, payload):
        if payload["type"] == "session.create":
            self.client.configs.append(payload)
            await self.client.on_session_create()
            await self.events.put({"type": "session.created"})
        elif payload["type"] == "input_audio_buffer.append":
            self.client.audio_frames.append(base64.b64decode(payload["audio"]))
        elif payload["type"] == "session.close":
            await self.events.put({"type": "session.closed"})

    async def receive(self, timeout=None):
        return FakeMessage(await self.events.get())


class FakeClient:
    def __init__(self, write_during_reconnect, **_):
        self.configs = []
        self.audio_frames = []
        self.write_during_reconnect = write_during_reconnect
        self.first_session_ready = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    def ws_connect(self, *_args, **_kwargs):
        return FakeWebSocket(self)

    async def on_session_create(self):
        if len(self.configs) == 1:
            self.first_session_ready.set()
        elif len(self.configs) == 2:
            await self.write_during_reconnect()


class RealtimeAudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_voiceprint_update_reconnects_and_sends_buffered_pcm_first(self):
        read_fd, write_fd = os.pipe()
        pipe = os.fdopen(read_fd, "rb", buffering=0)
        self.addCleanup(pipe.close)
        cached_pcm = b"\x12\x34" * (realtime_asr.PACKET_BYTES * 3 // 2)
        live_pcm = b"\x56\x78" * (realtime_asr.PACKET_BYTES // 2)

        def write_audio(data, close=False):
            try:
                os.write(write_fd, data)
            finally:
                if close:
                    os.close(write_fd)

        await asyncio.to_thread(write_audio, cached_pcm)

        async def write_during_reconnect():
            await asyncio.to_thread(write_audio, live_pcm, True)

        control = realtime_asr.VoiceprintControl([])
        client = FakeClient(write_during_reconnect)

        def on_event(connection, _base_ms, event):
            if connection == 1 and event["type"] == "session.created":
                control.update(["new-speak-id"])

        with patch.object(realtime_asr.aiohttp, "ClientSession", return_value=client), \
                patch.object(realtime_asr.aiohttp, "ClientTimeout", return_value=None):
            await realtime_asr.stream_audio(
                pipe,
                key="test-key",
                voiceprints=[],
                recording=None,
                on_event=on_event,
                on_audio=lambda _offset, _pcm: None,
                on_reconnect=lambda: None,
                control=control,
            )

        self.assertEqual(len(client.configs), 2)
        self.assertEqual(client.configs[0]["extension"]["request"], {"enable_speaker_info": True})
        self.assertEqual(client.configs[1]["extension"]["request"]["voiceprints"],
                         [{"id": "new-speak-id"}])
        self.assertEqual(b"".join(client.audio_frames), cached_pcm + live_pcm)

    async def test_http_speaker_mapping_reconnects_active_asr_and_flushes_pcm(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            session_id = "20261207-121000-000001"
            folder = root / "runs" / session_id
            folder.mkdir(parents=True)
            (folder / "session.json").write_text(json.dumps({
                "capture_mode": app.REALTIME_MEETING,
                "participants": [],
            }), encoding="utf-8")
            (folder / "transcript.jsonl").write_text("", encoding="utf-8")
            (root / "var").mkdir()
            (root / "var" / "meeting-people.json").write_text(json.dumps([{
                "id": "person-new",
                "name": "新参会人",
                "speak_id": "new-speak-id",
                "provider_label": "",
            }]), encoding="utf-8")

            read_fd, write_fd = os.pipe()
            pipe = os.fdopen(read_fd, "rb", buffering=0)
            self.addCleanup(pipe.close)
            live_pcm = b"\x56\x78" * (realtime_asr.PACKET_BYTES // 2)

            def write_live_audio():
                try:
                    os.write(write_fd, live_pcm)
                finally:
                    os.close(write_fd)

            async def write_during_reconnect():
                await asyncio.to_thread(write_live_audio)

            control = realtime_asr.VoiceprintControl([])
            client = FakeClient(write_during_reconnect)
            session = {
                "capture_mode": app.REALTIME_MEETING,
                "participants": [],
                "transcript": [{"speaker_id": 1, "utterance": 1, "text": "未知说话人"}],
                "realtime_control": control,
            }
            server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            stream_task = None
            try:
                with patch.object(app, "RUNS", root / "runs"), \
                        patch.object(app, "VAR", root / "var"), \
                        patch.object(app, "SESSION_DATA", {session_id: session}), \
                        patch.object(app, "STATE", {"session_id": session_id}), \
                        patch.object(realtime_asr.aiohttp, "ClientSession", return_value=client), \
                        patch.object(realtime_asr.aiohttp, "ClientTimeout", return_value=None):
                    stream_task = asyncio.create_task(realtime_asr.stream_audio(
                        pipe,
                        key="test-key",
                        voiceprints=[],
                        recording=None,
                        on_event=lambda *_: None,
                        on_audio=lambda _offset, _pcm: None,
                        on_reconnect=lambda: None,
                        control=control,
                    ))
                    await asyncio.wait_for(client.first_session_ready.wait(), timeout=2)

                    payload = json.dumps({
                        "session_id": session_id,
                        "speaker_id": 1,
                        "speak_id": "new-speak-id",
                    }).encode("utf-8")
                    request = Request(
                        f"http://127.0.0.1:{server.server_port}/api/meeting/speaker",
                        data=payload,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with await asyncio.to_thread(urlopen, request, timeout=3) as response:
                        result = json.loads(response.read())
                    await asyncio.wait_for(stream_task, timeout=3)

                self.assertEqual(result["speaker_name"], "新参会人")
                self.assertEqual([person["speak_id"] for person in session["participants"]], ["new-speak-id"])
                self.assertEqual(len(client.configs), 2)
                self.assertEqual(client.configs[1]["extension"]["request"]["voiceprints"],
                                 [{"id": "new-speak-id"}])
                self.assertEqual(b"".join(client.audio_frames), live_pcm)
            finally:
                if stream_task is not None and not stream_task.done():
                    stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)
                server.shutdown()
                server.server_close()
                server_thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
