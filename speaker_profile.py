"""Session-scoped meeting portraits backed by an external Social Copilot engine."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from settings import value


SOCIAL_ROOT = Path(value("SOCIAL_COPILOT_ROOT", "")).expanduser()
NODE = value("PORTRAIT_NODE", shutil.which("node") or "node")
BRIDGE = Path("scripts/meeting-portrait-bridge.ts")


def engine_ready() -> bool:
    return bool(value("SOCIAL_COPILOT_ROOT", "")) and (SOCIAL_ROOT / BRIDGE).is_file()


def bridge(action: str, packet: dict[str, Any], **extra: Any) -> dict[str, Any]:
    if not engine_ready():
        raise ValueError("画像分析尚未连接本地 Social Copilot。")
    result = subprocess.run(
        [NODE, "--import", "tsx", str(BRIDGE)], cwd=SOCIAL_ROOT,
        input=json.dumps({"action": action, **packet, **extra}, ensure_ascii=False),
        text=True, capture_output=True, timeout=20,
    )
    if result.returncode:
        # Provider/model output and source evidence must not leak into diagnostic logs.
        raise RuntimeError("Social Copilot 画像校验失败，请重新分析。")
    return json.loads(result.stdout)


def analyze(packet: dict[str, Any], endpoint: str, api_key: str, model: str) -> dict[str, Any]:
    prepared = bridge("prepare", packet)
    payload = {
        "model": model, "messages": prepared["messages"], "temperature": 0.2,
        "thinking": {"type": "disabled"}, "stream": False, "max_tokens": 3000,
        "response_format": {"type": "json_object"},
    }
    request = urllib.request.Request(
        endpoint, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        body = json.load(response)
    choice = body["choices"][0]
    if choice.get("finish_reason") == "length":
        raise RuntimeError("画像内容超过输出上限，请重新分析。")
    output = json.loads(choice["message"]["content"])
    result = bridge("validate", packet, output=output)
    result["engine"] = prepared["engine"]
    return result


def make_evidence(session_id: str, rows: list[dict[str, Any]], baseline: int) -> list[dict[str, Any]]:
    """Bound the current transcript; retain stable indexes for source navigation."""
    evidence, remaining = [], 24000
    date = datetime.now().astimezone()
    if len(session_id) >= 8 and session_id[:8].isdigit():
        date = datetime.strptime(session_id[:8], "%Y%m%d").replace(tzinfo=date.tzinfo)
    for index in range(len(rows) - 1, max(baseline, len(rows) - 80) - 1, -1):
        row = rows[index]
        text = str(row.get("text", "")).strip()[:5000]
        if not text:
            continue
        if len(text) > remaining:
            break
        observed = date
        try:
            hour, minute, second = map(int, row["time"].split(":"))
            observed = date.replace(hour=hour, minute=minute, second=second)
        except (KeyError, TypeError, ValueError):
            pass
        evidence.append({
            "evidenceId": f"utterance-{index + 1}", "targetId": session_id,
            "excerpt": text, "observedAt": observed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "sourceType": "direct", "criticalIncident": False,
            "transcript_index": index, "time": row.get("time", ""),
        })
        remaining -= len(text)
    return list(reversed(evidence))


class PortraitService:
    """Coalesce automatic updates; old jobs cannot repopulate cleared sessions."""

    def __init__(self, runs: Path, source: Callable, runner: Callable, ready: Callable, log: Callable):
        self.runs, self.source, self.runner, self.ready, self.log = runs, source, runner, ready, log
        self.lock = threading.RLock()
        self.profiles: dict[str, dict[str, Any]] = {}
        self.timers: dict[str, threading.Timer] = {}
        self.active: dict[str, str] = {}
        self.last_started: dict[str, float] = {}
        self.dirty: set[str] = set()

    def _state(self, session_id: str) -> dict[str, Any]:
        if session_id not in self.profiles:
            saved: dict[str, Any] = {}
            try:
                root = self.runs() if callable(self.runs) else self.runs
                saved = json.loads((root / session_id / "portrait.json").read_text())
            except (OSError, ValueError):
                pass
            state = {"status": "idle", "result": None, "error": "", "baseline": 0,
                     "epoch": 0, "updated_at": None, "analyzed_count": 0, **saved}
            if state["status"] in {"queued", "analyzing"}:
                state.update(status="error", error="上次分析未完成，可点击重新分析。")
            self.profiles[session_id] = state
        return self.profiles[session_id]

    def get(self, session_id: str | None) -> dict[str, Any]:
        with self.lock:
            state = copy.deepcopy(self._state(session_id)) if session_id else {"status": "idle", "result": None}
            state["available"] = self.ready()
            state["session_id"] = session_id
            return state

    def _save(self, session_id: str) -> None:
        root = self.runs() if callable(self.runs) else self.runs
        path = root / session_id / "portrait.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self._state(session_id), ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        except OSError:
            self.log("portrait_persist_error", session_id=session_id)

    def clear(self, session_id: str, baseline: int) -> None:
        with self.lock:
            timer = self.timers.pop(session_id, None)
            if timer:
                timer.cancel()
            state = self._state(session_id)
            epoch = state["epoch"] + 1
            state.clear()
            state.update(status="idle", result=None, error="", baseline=baseline,
                         epoch=epoch, analyzed_count=0, updated_at=None)
            self.active.pop(session_id, None)
            self.dirty.discard(session_id)
            self.last_started.pop(session_id, None)
            self._save(session_id)

    def notify(self, session_id: str) -> None:
        if not self.ready():
            return
        source = self.source(session_id)
        if source.get("mode") != "speaker_single":
            return
        with self.lock:
            if session_id in self.active:
                self.dirty.add(session_id)
                return
            if session_id in self.timers:
                return
            state = self._state(session_id)
            if len(source["transcript"]) <= state["baseline"]:
                return
            delay = max(3.0, 30.0 - (time.monotonic() - self.last_started.get(session_id, 0)))
            timer = threading.Timer(delay, self._automatic, args=(session_id,))
            timer.daemon = True
            self.timers[session_id] = timer
            state["status"] = "queued"
            timer.start()

    def _automatic(self, session_id: str) -> None:
        try:
            self.request(session_id)
        except Exception:
            self.log("portrait_schedule_error", session_id=session_id)

    def request(self, session_id: str) -> dict[str, Any]:
        if not self.ready():
            raise ValueError("画像分析尚未连接本地 Social Copilot。")
        source = self.source(session_id)
        if source.get("mode") != "speaker_single":
            raise ValueError("请在扬声器单人模式下分析，确保转写属于同一人。")
        with self.lock:
            timer = self.timers.pop(session_id, None)
            if timer:
                timer.cancel()
            state = self._state(session_id)
            if session_id in self.active:
                return self.get(session_id)
            evidence = make_evidence(session_id, source["transcript"], state["baseline"])
            if not evidence:
                state["status"] = "idle"
                raise ValueError("当前没有可分析的对方转写。")
            token = f"{state['epoch']}:{time.monotonic_ns()}"
            self.active[session_id] = token
            self.last_started[session_id] = time.monotonic()
            state.update(status="analyzing", error="")
            packet = {"targetId": session_id, "evidence": evidence}
            total = len(source["transcript"]) - state["baseline"]
            self._save(session_id)
            threading.Thread(target=self._run, args=(session_id, token, packet, total), daemon=True,
                             name="speaker-portrait").start()
            return self.get(session_id)

    def _run(self, session_id: str, token: str, packet: dict[str, Any], total: int) -> None:
        started = time.monotonic()
        self.log("portrait_started", session_id=session_id, evidence_count=len(packet["evidence"]))
        try:
            result = self.runner(packet)
            result["evidence"] = packet["evidence"]
            with self.lock:
                if self.active.get(session_id) != token:
                    return
                self._state(session_id).update(
                    status="ready", result=result, error="", analyzed_count=len(packet["evidence"]),
                    total_count=total, updated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                    elapsed_ms=round((time.monotonic() - started) * 1000),
                )
            self.log("portrait_completed", session_id=session_id,
                     elapsed_ms=round((time.monotonic() - started) * 1000),
                     evidence_count=len(packet["evidence"]))
        except Exception as exc:
            with self.lock:
                if self.active.get(session_id) != token:
                    return
                self._state(session_id).update(status="error", error="画像分析失败，可点击重新分析；现有回答不受影响。")
            self.log("portrait_error", session_id=session_id, error_type=type(exc).__name__)
        finally:
            with self.lock:
                current = self.active.get(session_id) == token
                if current:
                    self.active.pop(session_id, None)
                    self._save(session_id)
                again = current and session_id in self.dirty
                if current:
                    self.dirty.discard(session_id)
            if again:
                self.notify(session_id)
