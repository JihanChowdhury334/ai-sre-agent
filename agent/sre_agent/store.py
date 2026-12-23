"""Incidents in SQLite, so a restart of the API loses nothing.

Two rules are enforced by the database, not by the code that calls it, so they hold for simultaneous requests:
    one open incident per alert    a partial unique index: the same alert firing again joins the open incident
    one decision per incident      claim() changes the status only if it is still what the caller expects
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

OPEN = ("investigating", "awaiting_approval", "applying")


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()  # one connection shared by the request threads and the workers
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        marks = ",".join(f"'{s}'" for s in OPEN)
        self.db.executescript(f"""
            CREATE TABLE IF NOT EXISTS incidents (
                id TEXT PRIMARY KEY, alert TEXT NOT NULL, agent TEXT NOT NULL, status TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL, data TEXT NOT NULL DEFAULT '{{}}');
            CREATE UNIQUE INDEX IF NOT EXISTS one_open_incident_per_alert ON incidents (alert) WHERE status IN ({marks});
        """)

    def _all(self, sql: str, *args) -> list[dict]:
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        return [{**{k: r[k] for k in r.keys() if k != "data"}, **json.loads(r["data"])} for r in rows]

    def create(self, alert: str, agent: str) -> tuple[dict, bool]:
        """Returns (incident, created). An open incident for the same alert is returned instead of a new one."""
        now, new_id = time.time(), uuid.uuid4().hex[:8]
        with self.lock:
            created = self.db.execute(
                "INSERT INTO incidents (id, alert, agent, status, created_at, updated_at) VALUES (?, ?, ?, 'investigating', ?, ?) "
                "ON CONFLICT DO NOTHING", (new_id, alert, agent, now, now)).rowcount == 1
        if created:
            return self.get(new_id), True
        marks = ",".join("?" * len(OPEN))
        found = self._all(f"SELECT * FROM incidents WHERE alert = ? AND status IN ({marks})", alert, *OPEN)
        return (found[0], False) if found else self.create(alert, agent)  # it closed in between: open a new one

    def get(self, incident_id: str) -> dict | None:
        found = self._all("SELECT * FROM incidents WHERE id = ?", incident_id)
        return found[0] if found else None

    def list(self, limit: int) -> list[dict]:
        return self._all("SELECT * FROM incidents ORDER BY created_at DESC LIMIT ?", limit)

    def claim(self, incident_id: str, expected: str, status: str, **data) -> bool:
        """Move from one status to another and merge data in. False if someone else got there first."""
        with self.lock:
            return self.db.execute(
                "UPDATE incidents SET status = ?, updated_at = ?, data = json_patch(data, ?) WHERE id = ? AND status = ?",
                (status, time.time(), json.dumps(data, default=str), incident_id, expected)).rowcount == 1

    def close_interrupted(self) -> int:
        """At startup: work that was running when the process stopped is not running any more."""
        with self.lock:
            return self.db.execute(
                "UPDATE incidents SET status = 'failed', updated_at = ?, data = json_patch(data, ?) "
                "WHERE status IN ('investigating', 'applying')",
                (time.time(), json.dumps({"outcome": "the API restarted while this was running; check the service by hand"}))).rowcount
