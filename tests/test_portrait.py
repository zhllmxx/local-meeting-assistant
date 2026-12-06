import io
import json
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import speaker_profile as portrait


def synthesis(evidence_id="utterance-1"):
    return {
        "summary": "本次发言关注实际数据。",
        "claims": [{"claimId": "focus-1", "statement": "对方要求提供数据。", "disposition": "hypothesis",
                    "evidenceIds": [evidence_id], "assessmentIds": [], "caveats": ["仅限当前话题。"]}],
        "knownUnknowns": [{"unknownId": f"unknown-{i}", "question": "其他场景是否也关注数据？",
                           "impact": "无法外推。", "evidenceIds": []} for i in range(5)],
        "predictions": [], "qualitativeWarnings": ["仅分析本次会话。"],
    }


class PortraitTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.sid = "20261116-120000"
        self.source = {"mode": "speaker_single", "transcript": [{"time": "12:00:00", "text": "请给出数据。"}]}
        self.runner = Mock(return_value=synthesis())
        self.service = portrait.PortraitService(self.root, lambda _: self.source, self.runner, lambda: True, Mock())
        self.addCleanup(self.cancel_timers)

    def cancel_timers(self):
        for timer in self.service.timers.values():
            timer.cancel()

    def join_job(self):
        for thread in threading.enumerate():
            if thread.name == "speaker-portrait":
                thread.join(3)
                self.assertFalse(thread.is_alive())

    def test_evidence_excludes_cleared_rows_and_preserves_source_indexes(self):
        rows = [{"time": "12:00:00", "text": f"原话-{i}"} for i in range(100)]
        evidence = portrait.make_evidence(self.sid, rows, 95)
        self.assertEqual([item["transcript_index"] for item in evidence], list(range(95, 100)))
        self.assertEqual(evidence[0]["evidenceId"], "utterance-96")
        self.assertEqual(len(portrait.make_evidence(self.sid, rows, 0)), 80)
        observed = datetime.fromisoformat(evidence[0]["observedAt"].replace("Z", "+00:00")).astimezone()
        self.assertEqual(observed.strftime("%Y-%m-%d %H:%M:%S"), "2026-11-16 12:00:00")

    def test_clear_discards_inflight_result_and_survives_restart(self):
        entered, release = threading.Event(), threading.Event()
        def run(packet):
            entered.set()
            self.assertTrue(release.wait(3))
            return synthesis()
        self.service.runner = run
        self.service.request(self.sid)
        try:
            self.assertTrue(entered.wait(2))
            self.service.clear(self.sid, 1)
        finally:
            release.set()
            self.join_job()
        self.assertIsNone(self.service.get(self.sid)["result"])
        restored = portrait.PortraitService(self.root, lambda _: self.source, self.runner, lambda: True, Mock())
        self.assertEqual(restored.get(self.sid)["baseline"], 1)
        with self.assertRaisesRegex(ValueError, "没有可分析"):
            restored.request(self.sid)

    def test_failure_preserves_previous_analysis(self):
        self.service.request(self.sid)
        self.join_job()
        self.runner.side_effect = RuntimeError("provider failed")
        self.service.request(self.sid)
        self.join_job()
        state = self.service.get(self.sid)
        self.assertEqual(state["status"], "error")
        self.assertEqual(state["result"]["summary"], "本次发言关注实际数据。")
        self.assertNotIn("provider failed", state["error"])

    def test_new_transcript_is_coalesced_while_analysis_is_running(self):
        entered, release = threading.Event(), threading.Event()
        def run(packet):
            entered.set()
            self.assertTrue(release.wait(3))
            return synthesis()
        self.service.runner = run
        self.service.request(self.sid)
        try:
            self.assertTrue(entered.wait(2))
            self.source["transcript"].append({"time": "12:00:01", "text": "请再给一个例子。"})
            self.service.notify(self.sid)
            self.assertIn(self.sid, self.service.dirty)
        finally:
            release.set()
            self.join_job()
        self.assertIn(self.sid, self.service.timers)
        self.assertEqual(self.service.get(self.sid)["status"], "queued")

    def test_general_mode_never_auto_assigns_evidence_to_one_person(self):
        self.source["mode"] = "general"
        self.service.notify(self.sid)
        self.assertFalse(self.service.timers)
        with self.assertRaisesRegex(ValueError, "单人模式"):
            self.service.request(self.sid)
        self.runner.assert_not_called()

    def test_model_request_disables_thinking_and_uses_original_engine_validation(self):
        packet = {"targetId": self.sid, "evidence": portrait.make_evidence(self.sid, self.source["transcript"], 0)}
        output = synthesis()
        response = {"choices": [{"message": {"content": json.dumps(output)}, "finish_reason": "stop"}]}
        def bridge(action, packet, **kwargs):
            return {"messages": [{"role": "system", "content": "original engine"}], "engine": "test"} if action == "prepare" else kwargs["output"]
        with patch.object(portrait, "bridge", side_effect=bridge) as engine, patch.object(
            portrait.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())
        ) as transport:
            result = portrait.analyze(packet, "https://test/chat/completions", "test-key", "test-model")
        payload = json.loads(transport.call_args.args[0].data)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(engine.call_args_list[1].args[0], "validate")
        self.assertEqual(result["engine"], "test")

    @unittest.skipUnless(portrait.engine_ready(), "External Social Copilot is optional")
    def test_actual_social_copilot_parser_rejects_fabricated_sources_and_stable_claims(self):
        packet = {"targetId": self.sid, "evidence": portrait.make_evidence(self.sid, self.source["transcript"], 0)}
        prepared = portrait.bridge("prepare", packet)
        self.assertIn("persona-synthesis", prepared["engine"])
        self.assertEqual(portrait.bridge("validate", packet, output=synthesis())["summary"], synthesis()["summary"])
        with self.assertRaises(RuntimeError):
            portrait.bridge("validate", packet, output=synthesis("fabricated-source"))
        invalid = synthesis()
        invalid["claims"][0]["disposition"] = "supported"
        with self.assertRaises(RuntimeError):
            portrait.bridge("validate", packet, output=invalid)


if __name__ == "__main__":
    unittest.main()
