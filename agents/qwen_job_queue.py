"""Persistent dashboard queue. Store a claim before launch; never retry a claim automatically."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Iterator

MAX_WAITING = 50


class JobQueue:
    def __init__(self, path: Path):
        self.path = path
        self.initialized = False

    @contextlib.contextmanager
    def _db(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.path, timeout=4)) as db:
            db.row_factory = sqlite3.Row
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    def initialize(self, owner_alive) -> None:
        with self._db(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, position INTEGER NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, owner_pid INTEGER, owner_started INTEGER)")
            db.execute("INSERT OR REPLACE INTO settings VALUES (1, 1)")
            for row in db.execute("SELECT id, owner_pid, owner_started FROM jobs WHERE status='claimed'").fetchall():
                if not owner_alive(row["owner_pid"], row["owner_started"]):
                    db.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (row["id"],))
        self.initialized = True

    def snapshot(self) -> dict[str, Any]:
        with self._db() as db:
            rows = db.execute("SELECT id, payload, status FROM jobs ORDER BY position, id").fetchall()
            paused = bool(db.execute("SELECT paused FROM settings WHERE id=1").fetchone()[0])
        return {"paused": paused, "jobs": [
            {"id": row["id"], "task": e["task"][:160], "status": row["status"]}
            for row in rows for e in [json.loads(row["payload"])]
        ]}

    def pause(self, paused: bool = True) -> None:
        with self._db(True) as db:
            db.execute("UPDATE settings SET paused=? WHERE id=1", (int(paused),))

    def enqueue(self, payload: dict[str, Any]) -> str:
        ident = uuid.uuid4().hex
        with self._db(True) as db:
            count, position = db.execute("SELECT count(*), coalesce(max(position), 0) FROM jobs").fetchone()
            if count >= MAX_WAITING:
                raise ValueError(f"Queue is full ({MAX_WAITING} jobs). Remove a waiting or interrupted job first.")
            db.execute("INSERT INTO jobs VALUES (?, ?, ?, 'queued', NULL, NULL)",
                       (ident, position + 1, json.dumps(payload, ensure_ascii=False)))
        return ident

    def mutate(self, ident: str, action: str) -> None:
        with self._db(True) as db:
            job = db.execute("SELECT position,status FROM jobs WHERE id=?", (ident,)).fetchone()
            if not job or job["status"] == "claimed":
                raise ValueError("This job is no longer waiting.")
            if action == "cancel":
                db.execute("DELETE FROM jobs WHERE id=?", (ident,))
                return
            if job["status"] != "queued" or action not in ("up", "down"):
                raise ValueError("Only waiting jobs can be reordered.")
            op, direction = ("<", "DESC") if action == "up" else (">", "ASC")
            other = db.execute(f"SELECT id,position FROM jobs WHERE status='queued' AND position {op} ? ORDER BY position {direction} LIMIT 1", (job["position"],)).fetchone()
            if other:
                db.execute("UPDATE jobs SET position=? WHERE id=?", (other["position"], ident))
                db.execute("UPDATE jobs SET position=? WHERE id=?", (job["position"], other["id"]))

    def claim(self, pid: int, started: int | None) -> tuple[str, dict[str, Any]] | None:
        with self._db(True) as db:
            if db.execute("SELECT paused FROM settings WHERE id=1").fetchone()[0] or db.execute("SELECT 1 FROM jobs WHERE status='claimed'").fetchone():
                return None
            row = db.execute("SELECT id,payload FROM jobs WHERE status='queued' ORDER BY position,id LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("UPDATE jobs SET status='claimed',owner_pid=?,owner_started=? WHERE id=?", (pid, started, row["id"]))
            return row["id"], json.loads(row["payload"])

    def finish(self, ident: str, *, launched: bool) -> None:
        with self._db(True) as db:
            if launched:
                db.execute("DELETE FROM jobs WHERE id=? AND status='claimed'", (ident,))
            else:
                db.execute("UPDATE jobs SET status='interrupted' WHERE id=? AND status='claimed'", (ident,))
                db.execute("UPDATE settings SET paused=1 WHERE id=1")

