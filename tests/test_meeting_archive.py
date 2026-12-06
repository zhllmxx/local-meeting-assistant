import io
import json
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

import app
from meeting_archive import MeetingArchive


class MeetingArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.runs = self.root / "runs"
        self.id = "20261206-120000-000001"
        self.folder = self.runs / self.id
        self.folder.mkdir(parents=True)
        (self.folder / "session.json").write_text(json.dumps({"capture_mode": app.REALTIME_MEETING,
            "meeting_started_at": "2026-12-06T12:00:00+08:00", "ended_at": "2026-12-06T12:10:00+08:00"}))
        self.append("transcript.jsonl", {"text": "什么时候确认预算？", "speaker_id": 1, "time": "12:00:02", "start_ms": 2000})
        self.append("qa.jsonl", {"event": "query", "id": "q-1", "question": "预算什么时候确认？", "status": "queued"})
        self.append("qa.jsonl", {"event": "lane_update", "id": "q-1", "lane": "api",
                                "result": {"status": "answered", "answer": "周五确认。"}})
        self.append("qa.jsonl", {"event": "lane_update", "id": "q-1", "lane": "agent",
                                "result": {"status": "answered", "answer": "以会议纪要为准。", "tools": [{"tool": "read_file"}]}})
        self.archive = MeetingArchive(self.root / "meeting-archive.sqlite3", self.runs,
                                      app.read_session, app.transcript_speaker_label)

    def append(self, name, item):
        with (self.folder / name).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")

    def test_reindexes_legacy_and_current_sessions_and_preserves_notes(self):
        older = self.runs / "20261205-120000"
        older.mkdir()
        (older / "transcript.jsonl").write_text('{"time":"12:00:01","text":"旧会议原话"}\n', encoding="utf-8")
        rows = self.archive.list_sessions()
        self.assertEqual([row["id"] for row in rows], [self.id, older.name])
        first = self.archive.detail(self.id)
        self.assertEqual(first["turns"][0]["speaker_label"], "说话人 A")
        self.assertEqual(first["queries"][0]["api"]["answer"], "周五确认。")
        self.assertEqual(first["queries"][0]["agent"]["tools"], [{"tool": "read_file"}])
        self.assertEqual(first["session"]["ended_at"], "2026-12-06T12:10:00+08:00")
        self.archive.save_review(self.id, "项目例会", "复核预算")
        self.append("transcript.jsonl", {"event": "speaker_named", "speaker_id": 1, "speaker_name": "王五",
                                        "speaker_person_id": "person-1", "speaker_speak_id": "fixture-voice"})
        detail = self.archive.detail(self.id)
        self.assertEqual(detail["turns"][0]["speaker_label"], "王五（说话人 A）")
        self.assertEqual(detail["participants"], ["王五"])
        self.assertEqual(detail["review"]["notes"], "复核预算")
        self.assertEqual(detail["session"]["title"], "项目例会")
        (self.folder / "qa.jsonl").unlink()
        self.assertEqual(self.archive.detail(self.id)["queries"], [])
        self.assertEqual(self.archive.detail(self.id)["review"]["notes"], "复核预算")
        with self.archive.connection() as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_recording_endpoint_serves_seekable_wav_from_pcm(self):
        pcm = bytes(range(256)) * 8
        (self.folder / "source-realtime.pcm").write_bytes(pcm)
        with patch.object(app, "RUNS", self.runs):
            with app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                url = f"http://127.0.0.1:{server.server_port}/api/review/recording/{self.id}"
                try:
                    with urlopen(url, timeout=3) as response, wave.open(io.BytesIO(response.read()), "rb") as recording:
                        self.assertEqual(recording.getframerate(), 16000)
                        self.assertEqual(recording.readframes(len(pcm) // 2), pcm)
                    request = Request(url, headers={"Range": "bytes=42-49"})
                    with urlopen(request, timeout=3) as response:
                        self.assertEqual(response.status, 206)
                        self.assertEqual(response.read()[2:], pcm[:6])
                    with self.assertRaises(HTTPError) as error:
                        urlopen(Request(url, headers={"Range": "bytes=5000-"}), timeout=3)
                    self.assertEqual(error.exception.code, 416)
                finally:
                    server.shutdown()
                    thread.join()

    def test_voiceprint_candidate_requires_five_seconds_and_downloads_wav(self):
        candidate = app.voiceprint_candidate_path(self.folder, 1)
        candidate.write_bytes(b"\x12\x34" * (4 * app.PCM_RATE))
        with patch.object(app, "RUNS", self.runs):
            with app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                url = f"http://127.0.0.1:{server.server_port}/api/meeting/voiceprint-candidate/{self.id}/1"
                try:
                    with self.assertRaises(HTTPError) as error:
                        urlopen(url, timeout=3)
                    self.assertEqual(error.exception.code, 409)
                    with candidate.open("ab") as output:
                        output.write(b"\x56\x78" * app.PCM_RATE)
                    with urlopen(url, timeout=3) as response:
                        self.assertIn("attachment; filename=\"voiceprint-speaker-001.wav\"",
                                      response.headers["Content-Disposition"])
                        with wave.open(io.BytesIO(response.read()), "rb") as sample:
                            self.assertEqual(sample.getframerate(), app.PCM_RATE)
                            self.assertEqual(sample.getnframes(), 5 * app.PCM_RATE)
                finally:
                    server.shutdown()
                    thread.join()
