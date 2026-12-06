import io
import json
import queue
import struct
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


class StopWorker(BaseException):
    pass


class FiniteQueue(queue.Queue):
    def get(self, *args, **kwargs):
        if self.empty():
            raise StopWorker()
        return super().get(*args, **kwargs)


class SpeakerModeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.runs = Path(self.directory.name)
        for name, value in (
            ("RUNS", self.runs), ("SESSION_DATA", {}),
            ("STATE", {"session_id": None, "capture": "stopped", "capture_mode": "general"}),
            ("QUERY_QUEUE", FiniteQueue()),
            ("AGENT_QUERY_QUEUE", FiniteQueue()),
        ):
            patcher = patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("debug_log", "publish_live_event", "publish_query_event", "ensure_query_worker"):
            patcher = patch.object(app, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        config = patch.object(app, "load_huoshan_config", return_value=("https://test/v1/chat/completions", "test"))
        config.start()
        self.addCleanup(config.stop)

    def test_single_speaker_rejects_microphones_and_mixed_inputs(self):
        for device, microphone in (("avfoundation:MacBook Pro麦克风", None), ("screen", "avfoundation:mic")):
            with self.subTest(device=device, microphone=microphone), self.assertRaises(ValueError):
                app.start_capture(device, microphone, "speaker_single")
        with self.assertRaises(ValueError):
            app.start_capture("screen", None, "unknown")

    def test_native_screen_route_is_listed_without_ffmpeg(self):
        with patch.object(app, "FFMPEG", str(self.runs / "missing-ffmpeg")):
            devices = app.list_audio_devices()
        self.assertIn(app.SCREEN_AUDIO_ID, {item["id"] for item in devices})

    def test_transcription_uses_only_doubao_with_partial_updates(self):
        callback = Mock()
        path = Path("speech.wav")
        with patch.object(app.doubao_asr, "transcribe", return_value="你好") as transcribe:
            self.assertEqual(app.transcribe(path, callback), "你好")
        transcribe.assert_called_once_with(path, pace_audio=False, on_partial=callback)

    def test_session_mode_survives_restore_and_legacy_sessions_still_load(self):
        folder = self.runs / "20261113-190000"
        folder.mkdir()
        metadata = folder / "session.json"
        metadata.write_text(json.dumps({"capture_mode": "speaker_single"}))
        app.restore_latest_session()
        self.assertEqual(app.STATE["capture_mode"], "speaker_single")
        self.assertEqual(app.SESSION_DATA[folder.name]["capture_mode"], "speaker_single")
        metadata.unlink()
        app.restore_latest_session()
        self.assertEqual(app.STATE["capture_mode"], "general")

    def cut_audio(self, pause_frames):
        speech = struct.pack("<320h", *([2500, -2500] * 160))
        silence = bytes(app.PCM_FRAME_BYTES)
        pcm = speech * 20 + silence * pause_frames + speech * 20 + silence * 40
        items = queue.Queue()
        process = Mock(stdout=io.BytesIO(pcm))
        app.capture_worker(self.runs / "vad", process, threading.Event(), items)
        results = []
        while not items.empty():
            item = items.get_nowait()
            if item and item["kind"] == "final":
                results.append(item)
        return results

    def test_pause_below_800ms_stays_in_one_query(self):
        self.assertEqual(len(self.cut_audio(39)), 1)

    def test_800ms_silence_creates_two_queries(self):
        self.assertEqual(len(self.cut_audio(40)), 2)

    def test_new_query_keeps_inflight_answer_and_inherits_history(self):
        session_id = "20261113-190001"
        session = {
            "capture_mode": "speaker_single", "transcript": [], "queries": [], "answers": [],
            "history_generation": 0, "transcript_baseline": 0,
        }
        app.SESSION_DATA[session_id] = session
        app.STATE["session_id"] = session_id
        requests = []

        def answer(messages, on_partial=None):
            requests.append(messages)
            self.assertIn("扬声器单人模式", messages[0]["content"])
            if len(requests) == 1:
                app.enqueue_query("第二个追问", session_id, source="audio")
                self.assertEqual(session["queries"][0]["status"], "answering")
                return "第一题的完整回答"
            self.assertIn({"role": "assistant", "content": "第一题的完整回答"}, messages)
            return "第二题的完整回答"

        with patch.object(app.KNOWLEDGE_BASE, "retrieve", return_value="测试简历材料"), \
                patch.object(app, "call_huoshan_llm", side_effect=answer):
            app.enqueue_query("第一个问题", session_id, source="audio")
            with self.assertRaises(StopWorker):
                app.query_worker()
        self.assertEqual([item["api"]["status"] for item in session["queries"]], ["answered", "answered"])
        with patch.object(app.KNOWLEDGE_BASE, "retrieve", return_value="测试简历材料"), patch.object(app, "call_agent", return_value="资料回答"):
            with self.assertRaises(StopWorker):
                app.query_worker("agent")
        self.assertEqual([item["status"] for item in session["queries"]], ["answered", "answered"])
        self.assertEqual(len(requests), 2)

        app.clear_queries(session_id)
        with patch.object(app.KNOWLEDGE_BASE, "retrieve", return_value="测试简历材料"):
            messages = app.build_plan_messages(session_id, "new", "新问题", "")
        self.assertEqual(len(messages), 2)
        self.assertNotIn("第一题的完整回答", json.dumps(messages, ensure_ascii=False))

    def test_preview_does_not_create_duplicate_queries(self):
        folder = self.runs / "20261113-190002"
        folder.mkdir()
        items = queue.Queue()
        for kind in ("preview", "final"):
            items.put({"kind": kind, "index": 1, "pcm": bytes(3200), "queued_at": 0, "generation": 0})
        items.put(None)
        with patch.object(app, "transcribe", return_value="对方的问题"), patch.object(app, "enqueue_query") as enqueue:
            app.asr_worker(folder, items)
        enqueue.assert_called_once_with("对方的问题", folder.name, source="audio", expected_generation=0)

    def test_multi_speaker_subsegments_keep_audio_and_labels_after_restore(self):
        folder = self.runs / "20261113-190003"
        folder.mkdir()
        (folder / "session.json").write_text(json.dumps({"capture_mode": "speaker_multi"}))
        app.STATE["session_id"] = folder.name
        pcm = bytes(3200)
        items = queue.Queue()
        for index in (1, 2):
            items.put({"kind": "final", "index": index, "pcm": pcm, "queued_at": 0, "generation": 0})
        items.put(None)
        tracker = Mock()
        tracker.split.side_effect = [[(1, pcm[:1600]), (2, pcm[1600:])], [(None, pcm)]]
        with patch.object(app, "transcribe", side_effect=["第一句", "第二句", "短发言"]), \
                patch.object(app, "RETAIN_UTTERANCE_AUDIO", True), patch.object(app, "enqueue_query") as enqueue:
            app.asr_worker(folder, items, tracker)
        enqueue.assert_not_called()
        self.assertEqual(items.unfinished_tasks, 0)
        app.STATE["transcript"][1]["speaker_name"] = "王五"
        app.enqueue_query("说话人 A：第一句", folder.name)
        for jobs in (app.QUERY_QUEUE, app.AGENT_QUERY_QUEUE):
            job = jobs.get_nowait()
            self.assertIn("说话人 A：第一句", job["query"])
            self.assertIn("王五（说话人 B）：第二句", job["transcript_snapshot"])
            self.assertIn("说话人未确认：短发言", job["transcript_snapshot"])
        app.restore_latest_session()
        transcript = app.STATE["transcript"]
        self.assertEqual(app.STATE["capture_mode"], "speaker_multi")
        self.assertEqual([item["speaker_id"] for item in transcript], [1, 2, None])
        self.assertEqual([item["utterance"] for item in transcript], [1, 2, 3])
        self.assertIn("说话人 B：第二句", app.format_transcript_entry(transcript[1]))
        self.assertIn("说话人未确认：短发言", app.format_transcript_entry(transcript[2]))
        self.assertTrue(all(item["audio_url"].endswith(f"/{item['utterance']}") for item in transcript))

    def test_realtime_turn_enqueues_before_naming_and_later_turn_uses_name(self):
        folder = self.runs / "20261206-121000-000001"
        folder.mkdir()
        mode = app.REALTIME_MEETING
        roster = [{"id": "existing", "name": "王五", "speak_id": "registered-id", "provider_label": "person_017"}]
        (folder / "session.json").write_text(json.dumps({"capture_mode": mode, "participants": roster}))
        control = Mock()
        session = {"transcript": [], "queries": [], "answers": [], "capture_mode": mode,
                   "meeting_started_at": datetime.now().astimezone(), "participants": roster,
                   "realtime_control": control}
        app.SESSION_DATA[folder.name] = session
        app.STATE.update(session_id=folder.name, capture_mode=mode, transcript=session["transcript"])

        first = {"item_id": "first", "extension": {"segments": [
            {"speaker": "0", "text": "第一句", "start_ms": 0, "end_ms": 1200},
            {"speaker": "person_017", "text": "已登记发言", "start_ms": 1200, "end_ms": 2400},
        ]}}
        app.save_realtime_turn(folder, None, 1, 0, first, {})
        with patch.object(app, "VAR", self.runs / "runtime"):
            app.remember_meeting_people([{"name": "王五", "speak_id": "registered-id",
                                          "provider_label": "person_017"}])
            with self.assertRaises(ValueError):
                app.name_meeting_speaker(folder.name, 1, speak_id="unknown")
            app.name_meeting_speaker(folder.name, 1, name="李明", speak_id="li-speak-id")
            app.name_meeting_speaker(folder.name, 2, speak_id="registered-id")
        control.update.assert_called_once_with(["registered-id", "li-speak-id"])
        saved_metadata = json.loads((folder / "session.json").read_text())
        self.assertEqual([person["speak_id"] for person in saved_metadata["participants"]],
                         ["registered-id", "li-speak-id"])
        second = {"item_id": "second", "extension": {"segments": [{"speaker": "0", "text": "继续说"}]}}
        app.save_realtime_turn(folder, None, 1, 0, second, {})
        for jobs in (app.QUERY_QUEUE, app.AGENT_QUERY_QUEUE):
            initial = jobs.get_nowait()
            followup = jobs.get_nowait()
            self.assertEqual(initial["query"], "说话人 A：第一句\n王五（说话人 B）：已登记发言")
            self.assertIn("说话人 A：第一句", initial["transcript_snapshot"])
            self.assertEqual(followup["query"], "李明（说话人 A）：继续说")
            self.assertIn("李明（说话人 A）：第一句", followup["transcript_snapshot"])
        app.restore_latest_session()
        self.assertEqual([row["speaker_name"] for row in app.STATE["transcript"]], ["李明", "王五", "李明"])
        self.assertEqual([row["speaker_speak_id"] for row in app.STATE["transcript"]],
                         ["li-speak-id", "registered-id", "li-speak-id"])

    def test_realtime_payload_uses_individual_voiceprints_only_when_present(self):
        empty = app.realtime_asr.request_config([])["extension"]["request"]
        selected = app.realtime_asr.request_config(["speak-a", "speak-b"])["extension"]["request"]
        self.assertEqual(empty, {"enable_speaker_info": True})
        self.assertEqual(selected, {"enable_speaker_info": True, "ssd_mode": 2,
                                    "voiceprints": [{"id": "speak-a"}, {"id": "speak-b"}]})

    def test_unregistered_speaker_pcm_accumulates_to_five_seconds_and_caps_at_thirty(self):
        folder = self.runs / "20261207-121100-000001"
        folder.mkdir()
        pcm = b"\x12\x34" * (36 * app.PCM_RATE)
        recording = folder / "source-realtime.pcm"
        recording.write_bytes(pcm)
        session = {"transcript": [], "queries": [], "answers": [], "capture_mode": app.REALTIME_MEETING,
                   "meeting_started_at": datetime.now().astimezone(), "participants": []}
        app.SESSION_DATA[folder.name] = session
        app.STATE.update(session_id=folder.name, capture_mode=app.REALTIME_MEETING,
                         transcript=session["transcript"])

        def save_turn(item_id, start_ms, end_ms):
            app.save_realtime_turn(folder, recording, 1, 0, {
                "item_id": item_id,
                "extension": {"segments": [{"speaker": "anonymous-1", "text": "未登记发言",
                                               "start_ms": start_ms, "end_ms": end_ms}]},
            }, {})

        save_turn("first", 0, 4000)
        self.assertEqual(app.voiceprint_candidate_status(folder)["1"]["ready"], False)
        save_turn("second", 5000, 7000)
        self.assertTrue(app.voiceprint_candidate_status(folder)["1"]["ready"])
        save_turn("third", 7000, 32000)

        candidate = app.voiceprint_candidate_path(folder, 1)
        self.assertEqual(candidate.stat().st_size, 30 * app.PCM_RATE * 2)
        self.assertEqual(session["transcript"][0]["speaker_id"], 1)
        self.assertEqual({item["speaker_id"] for item in session["transcript"]}, {1})

    def test_overlay_keeps_visible_answer_and_limits_snapshot_to_current_meeting(self):
        meeting = "20261206-121500"
        app.STATE.update(session_id=meeting, capture="recording", capture_mode=app.REALTIME_MEETING)
        app.enqueue_query("第一问")
        app.enqueue_query("下一问")
        first, second = app.STATE["queries"]
        first["api"].update(answer="第一答", status="answered")
        app.STATE["transcript"] = [
            {"speaker_id": 1, "utterance": 1, "text": "匿名发言"},
            {"speaker_id": 2, "utterance": 2, "text": "第二位说话人"},
        ]
        state = app.overlay_snapshot(meeting, first["id"], 1)
        self.assertEqual(state["latest"]["id"], second["id"])
        self.assertEqual(state["visible"]["api"]["answer"], "第一答")
        self.assertEqual(state["pinned"]["id"], first["id"])
        self.assertEqual(state["pending_speaker"]["label"], "说话人 B")
        stale = app.overlay_snapshot("previous-meeting", first["id"], 100)
        self.assertIsNone(stale["pinned"])
        self.assertEqual(stale["pending_speaker"]["label"], "说话人 A")


if __name__ == "__main__":
    unittest.main()
