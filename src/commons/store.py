import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .metrics import now


def new_id(prefix):
    return prefix + uuid.uuid4().hex[:12]


def as_json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class WorkbenchError(ValueError):
    pass


class EventStore:
    def __init__(self, database: Path, run_id: str, actor_id="character_01", world_id="virtual:workroom"):
        self.database = database
        self.scope = (run_id, world_id, actor_id)
        database.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY,
                event_id TEXT NOT NULL UNIQUE,
                run_id TEXT NOT NULL,
                world_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT NOT NULL,
                visibility TEXT NOT NULL,
                sim_time REAL NOT NULL,
                recorded_at TEXT NOT NULL,
                caused_by TEXT,
                request_id TEXT,
                sources TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_scope ON events(run_id, world_id, actor_id, task_id, seq);
            CREATE UNIQUE INDEX IF NOT EXISTS applied_requests ON events(run_id, world_id, actor_id, request_id)
                WHERE kind = 'tool_result';
            CREATE TABLE IF NOT EXISTS notes (
                note_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                world_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                text TEXT NOT NULL,
                kind TEXT NOT NULL,
                sources TEXT NOT NULL,
                supersedes TEXT REFERENCES notes(note_id),
                created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS note_successor ON notes(supersedes) WHERE supersedes IS NOT NULL;
            CREATE TABLE IF NOT EXISTS body_state (
                run_id TEXT NOT NULL,
                world_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                fatigue INTEGER NOT NULL,
                last_event_seq INTEGER NOT NULL,
                PRIMARY KEY(run_id, world_id, actor_id)
            );
        """)
        self.db.execute("PRAGMA foreign_keys = ON")

    def __enter__(self):
        return self

    def __exit__(self, *details):
        self.db.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def append(self, task_id, kind, role, data, *, status="committed", visibility="actor",
               caused_by=None, request_id=None, sources=(), sim_time=0.0):
        event_id = new_id("E")
        self.db.execute("""
            INSERT INTO events(event_id, run_id, world_id, actor_id, task_id, kind, role, status,
                visibility, sim_time, recorded_at, caused_by, request_id, sources, data)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (event_id, *self.scope, task_id, kind, role, status, visibility, sim_time, now(),
              caused_by, request_id, as_json(list(sources)), as_json(data)))
        return event_id

    @staticmethod
    def event(row):
        result = dict(row)
        result["source_ids"] = json.loads(result.pop("sources"))
        result["data"] = json.loads(result["data"])
        result["schema_version"] = "0.3"
        return result

    def events(self, task_id=None, *, visible_only=False):
        query = "SELECT * FROM events WHERE run_id=? AND world_id=? AND actor_id=?"
        params = self.scope
        if task_id is not None:
            query += " AND task_id=?"
            params += (task_id,)
        if visible_only:
            query += " AND visibility='actor'"
        return [self.event(row) for row in self.db.execute(query + " ORDER BY seq", params)]

    def export(self, path):
        with path.open("w", encoding="utf-8", newline="\n") as log:
            for event in self.events():
                log.write(as_json(event) + "\n")

    def observe(self, task_id, text, origin, *, reply=False, request_id=None):
        if not text.strip() or len(text) > 8000:
            raise WorkbenchError("観測本文は1～8000文字で入力してください。")
        with self.transaction():
            events = self.events(task_id)
            if reply:
                if not events or self.phase(events) != "waiting":
                    raise WorkbenchError("確認質問を待機している課題がありません。")
                question = next(event for event in reversed(events) if event["kind"] == "question")
                waited = max(0.0, (datetime.fromisoformat(now()) - datetime.fromisoformat(question["recorded_at"])).total_seconds())
            else:
                if events:
                    raise WorkbenchError("同じ課題IDが既にあります。")
                question, waited = None, 0.0
            return self.append(task_id, "observation", "C", {
                "text": text.strip(), "origin": origin, "wait_seconds": waited,
            }, caused_by=question["event_id"] if question else None, request_id=request_id)

    @staticmethod
    def phase(events):
        for event in reversed(events):
            if event["kind"] in ("observation", "question", "speech", "stopped"):
                return {"observation": "ready", "question": "waiting", "speech": "complete",
                        "stopped": "stopped"}[event["kind"]]
        return "ready"

    def source_visible(self, source):
        return self.db.execute("""
            SELECT 1 FROM events WHERE run_id=? AND world_id=? AND actor_id=?
                AND event_id=? AND visibility='actor' AND status='committed'
        """, (*self.scope, source)).fetchone() is not None

    def existing_request(self, request_id):
        row = self.db.execute("""
            SELECT * FROM events WHERE run_id=? AND world_id=? AND actor_id=?
                AND request_id=? AND kind='tool_result'
        """, (*self.scope, request_id)).fetchone()
        return self.event(row) if row else None

    def read_notes(self, note_id=None):
        query = """
            SELECT n.*, NOT EXISTS (SELECT 1 FROM notes AS newer WHERE newer.supersedes = n.note_id) AS active
                FROM notes AS n WHERE n.run_id=? AND n.world_id=? AND n.actor_id=?
        """
        if note_id:
            rows = self.db.execute(query + " AND n.note_id=?", (*self.scope, note_id))
        else:
            rows = self.db.execute(query + " AND active=1 ORDER BY n.rowid DESC LIMIT 5", self.scope)
        return [{
            "note_id": row["note_id"], "text": row["text"], "kind": row["kind"],
            "sources": json.loads(row["sources"]), "supersedes": row["supersedes"],
            "active": bool(row["active"]), "created_at": row["created_at"],
        } for row in rows]

    def add_note(self, task_id, body, kind, sources, supersedes):
        if supersedes:
            original = self.read_notes(supersedes)
            if not original or not original[0]["active"]:
                raise WorkbenchError("訂正元の有効なノートを確認できません。")
        note_id = new_id("N")
        self.db.execute("""
            INSERT INTO notes(note_id, run_id, world_id, actor_id, task_id, text, kind, sources, supersedes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (note_id, *self.scope, task_id, body, kind, as_json(sources), supersedes, now()))
        return note_id

    def apply_body_events(self, task_id):
        """Apply fixed-world activity events in B, in the same transaction as its cursor."""
        with self.transaction():
            prior = self.db.execute("""
                SELECT fatigue, last_event_seq FROM body_state WHERE run_id=? AND world_id=? AND actor_id=?
            """, self.scope).fetchone()
            fatigue, last_event = prior or (0, 0)
            pending = self.db.execute("""
                SELECT seq, event_id, data FROM events WHERE run_id=? AND world_id=? AND actor_id=?
                    AND seq>? AND kind='body_event' AND role='C' AND status='committed' ORDER BY seq
            """, (*self.scope, last_event)).fetchall()
            for event in pending:
                activity = json.loads(event["data"])["activity"]
                fatigue = max(0, min(10, fatigue + {"work": 1, "rest": -1}[activity]))
                last_event = event["seq"]
                self.append(task_id, "body_update", "B", {"fatigue": fatigue}, caused_by=event["event_id"])
            if pending:
                self.db.execute("""
                    INSERT INTO body_state VALUES (?, ?, ?, ?, ?) ON CONFLICT(run_id, world_id, actor_id)
                    DO UPDATE SET fatigue=excluded.fatigue, last_event_seq=excluded.last_event_seq
                """, (*self.scope, fatigue, last_event))
            return fatigue
