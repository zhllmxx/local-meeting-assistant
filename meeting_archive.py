"""SQLite review index over the meeting service's durable session files."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator


SESSION_ID = re.compile(r"(?:manual-)?\d{8}-\d{6}(?:-\d{6})?")
RECORDINGS = ("source-realtime.pcm", "source-native.wav")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id TEXT PRIMARY KEY, started_at TEXT NOT NULL, capture_mode TEXT NOT NULL,
    ended_at TEXT, capture_error TEXT, recording TEXT, source_fingerprint TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS meetings_started ON meetings(started_at DESC);
CREATE TABLE IF NOT EXISTS participants (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    person_key TEXT NOT NULL, name TEXT NOT NULL, speak_id TEXT,
    PRIMARY KEY (meeting_id, person_key)
);
CREATE TABLE IF NOT EXISTS turns (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL, utterance INTEGER NOT NULL, time TEXT NOT NULL,
    start_ms INTEGER, end_ms INTEGER, speaker_label TEXT NOT NULL, speaker_id INTEGER,
    person_id TEXT, speak_id TEXT, text TEXT NOT NULL, audio_url TEXT,
    PRIMARY KEY (meeting_id, ordinal)
);
CREATE TABLE IF NOT EXISTS queries (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    id TEXT NOT NULL, ordinal INTEGER NOT NULL, time TEXT NOT NULL, question TEXT NOT NULL,
    meeting_answer TEXT NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY (meeting_id, id)
);
CREATE INDEX IF NOT EXISTS queries_order ON queries(meeting_id, ordinal);
CREATE TABLE IF NOT EXISTS answers (
    meeting_id TEXT NOT NULL, query_id TEXT NOT NULL, lane TEXT NOT NULL CHECK(lane IN ('api', 'agent')),
    status TEXT NOT NULL, text TEXT NOT NULL, error TEXT NOT NULL, elapsed_ms INTEGER, tools TEXT NOT NULL,
    PRIMARY KEY (meeting_id, query_id, lane),
    FOREIGN KEY (meeting_id, query_id) REFERENCES queries(meeting_id, id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS reviews (
    meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
    title TEXT NOT NULL, notes TEXT NOT NULL, updated_at TEXT NOT NULL
);
PRAGMA user_version = 1;
"""

OVERVIEW = """
SELECT meetings.id, started_at, ended_at, capture_error, capture_mode, recording,
       coalesce(reviews.title, '') AS title,
       (SELECT count(*) FROM turns WHERE meeting_id = meetings.id) AS turn_count,
       (SELECT count(*) FROM queries WHERE meeting_id = meetings.id) AS query_count,
       coalesce(reviews.notes, '') != '' AS has_notes
FROM meetings LEFT JOIN reviews ON meetings.id = reviews.meeting_id
"""


def recording_file(folder: Path) -> Path | None:
    return next((path for name in RECORDINGS if (path := folder / name).is_file() and not path.is_symlink()), None)


class MeetingArchive:
    def __init__(self, database: Path, runs: Path, read_session: Callable, speaker_label: Callable):
        self.database = database
        self.runs = runs
        self.read_session = read_session
        self.speaker_label = speaker_label

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.database.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
        with closing(sqlite3.connect(self.database, timeout=8)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(SCHEMA)
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db

    def sync(self, db: sqlite3.Connection, folder: Path) -> None:
        source_files = ("session.json", "transcript.jsonl", "qa.jsonl", *RECORDINGS)

        def fingerprint() -> str:
            stats = []
            for name in source_files:
                try:
                    stat = (folder / name).stat()
                    stats.append((int(stat.st_size > 0), 0) if name in RECORDINGS else (stat.st_mtime_ns, stat.st_size))
                except FileNotFoundError:
                    stats.append((0, 0))
            return json.dumps(stats)

        if not folder.is_dir() or folder.is_symlink():
            return
        key = folder.name
        revision = fingerprint()
        existing = db.execute("SELECT source_fingerprint FROM meetings WHERE id = ?", (key,)).fetchone()
        if existing and existing[0] == revision:
            return
        source = self.read_session(folder)
        recording = recording_file(folder)
        started = source["meeting_started_at"]
        if not started:
            try:
                started = datetime.strptime(key.removeprefix("manual-")[:15], "%Y%m%d-%H%M%S").astimezone().isoformat()
            except ValueError:
                return

        if fingerprint() != revision:
            return
        db.execute("""INSERT INTO meetings VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET started_at = excluded.started_at, capture_mode = excluded.capture_mode,
                   ended_at = excluded.ended_at, capture_error = excluded.capture_error,
                   recording = excluded.recording, source_fingerprint = excluded.source_fingerprint""",
                   (key, started, source["capture_mode"], source["ended_at"], source["capture_error"],
                    recording.name if recording and recording.stat().st_size else None, revision))
        for table in ("participants", "turns", "queries"):
            db.execute(f"DELETE FROM {table} WHERE meeting_id = ?", (key,))

        people = {person.get("id") or person["name"]: (person["name"], person.get("speak_id"))
                  for person in source["participants"]}
        for row in source["transcript"]:
            if row.get("speaker_name"):
                people[row.get("speaker_person_id") or row["speaker_name"]] = (row["speaker_name"], row.get("speaker_speak_id"))
        db.executemany("INSERT INTO participants VALUES (?, ?, ?, ?)",
                       ((key, identifier, name, speak_id) for identifier, (name, speak_id) in people.items()))
        db.executemany("INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            (key, index, row["utterance"], row.get("time", ""), row.get("start_ms"), row.get("end_ms"),
             self.speaker_label(row), row.get("speaker_id"), row.get("speaker_person_id"), row.get("speaker_speak_id"),
             row["text"], row.get("audio_url"))
            for index, row in enumerate(source["transcript"])
        ))
        for index, query in enumerate(source["queries"]):
            db.execute("INSERT INTO queries VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (key, query["id"], index, query.get("time", ""), query.get("question") or query.get("query", ""),
                        query.get("meeting_answer", ""), query.get("status", "")))
            for lane in ("api", "agent"):
                answer = query[lane]
                db.execute("INSERT INTO answers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (key, query["id"], lane, answer["status"], answer.get("answer", ""), answer.get("error", ""),
                            answer.get("elapsed_ms"), json.dumps(answer.get("tools", []), ensure_ascii=False)))

    @staticmethod
    def overview(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["recording_url"] = f"/api/review/recording/{item['id']}" if item.pop("recording") else None
        item["has_notes"] = bool(item["has_notes"])
        return item

    def list_sessions(self) -> list[dict[str, Any]]:
        with self.connection() as db:
            if self.runs.is_dir():
                for folder in self.runs.iterdir():
                    if SESSION_ID.fullmatch(folder.name):
                        self.sync(db, folder)
            return [self.overview(row) for row in db.execute(OVERVIEW + " ORDER BY started_at DESC, id DESC")]

    def detail(self, session_id: str) -> dict[str, Any] | None:
        if not SESSION_ID.fullmatch(session_id):
            return None
        with self.connection() as db:
            self.sync(db, self.runs / session_id)
            row = db.execute(OVERVIEW + " WHERE meetings.id = ?", (session_id,)).fetchone()
            if row is None:
                return None
            arguments = (session_id,)
            participants = [row[0] for row in db.execute(
                "SELECT DISTINCT name FROM participants WHERE meeting_id = ? ORDER BY name", arguments)]
            turns = [dict(row) for row in db.execute(
                """SELECT ordinal, utterance, time, start_ms, end_ms, speaker_label, text, audio_url
                   FROM turns WHERE meeting_id = ? ORDER BY ordinal""", arguments)]
            queries = {row["id"]: dict(row) for row in db.execute(
                """SELECT id, time, question, status, meeting_answer FROM queries
                   WHERE meeting_id = ? ORDER BY ordinal""", arguments)}
            for answer in db.execute("SELECT * FROM answers WHERE meeting_id = ?", arguments):
                queries[answer["query_id"]][answer["lane"]] = {
                    "status": answer["status"], "answer": answer["text"], "error": answer["error"],
                    "elapsed_ms": answer["elapsed_ms"], "tools": json.loads(answer["tools"]),
                }
            review = db.execute("SELECT title, notes, updated_at FROM reviews WHERE meeting_id = ?", arguments).fetchone()
            return {"session": self.overview(row), "participants": participants, "turns": turns,
                    "queries": list(queries.values()), "review": dict(review) if review else None}

    def save_review(self, session_id: str, title: str, notes: str) -> dict[str, str] | None:
        if not SESSION_ID.fullmatch(session_id):
            return None
        with self.connection() as db:
            self.sync(db, self.runs / session_id)
            if not db.execute("SELECT 1 FROM meetings WHERE id = ?", (session_id,)).fetchone():
                return None
            updated = datetime.now().astimezone().isoformat()
            db.execute("""INSERT INTO reviews VALUES (?, ?, ?, ?) ON CONFLICT(meeting_id) DO UPDATE SET
                       title = excluded.title, notes = excluded.notes, updated_at = excluded.updated_at""",
                       (session_id, title, notes, updated))
            return {"title": title, "notes": notes, "updated_at": updated}
