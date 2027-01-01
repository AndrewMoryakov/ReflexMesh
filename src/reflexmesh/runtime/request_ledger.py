"""Durable admission tombstones. No page content, model tokens or task bodies.

task_id is an operation identity, not a retry counter. A crash before recording
a response leaves an admitted/unknown row; it must never cause automatic replay.
This is not exactly-once execution at the external website.
"""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


class RequestLedger:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def _transaction(self):
        # A sqlite3 connection used as a context manager commits but stays open, and on
        # Windows an open database file cannot be moved or removed.
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            conn.execute("PRAGMA synchronous=FULL")
            yield conn

    def claim(self, task_id: str, revision: int, chain_id: str):
        """Atomically reserve an operation before any browser/model activity."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS admissions (
                task_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                chain_id TEXT NOT NULL, state TEXT NOT NULL)""")
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT revision, chain_id, state FROM admissions WHERE task_id=?", (task_id,)).fetchone()
            if row is not None:
                return dict(revision=row[0], chain_id=row[1], state=row[2])
            conn.execute("INSERT INTO admissions VALUES (?, ?, ?, 'admitted_unknown')", (task_id, revision, chain_id))
        return None

    def returned(self, task_id: str, chain_id: str):
        with self._transaction() as conn:
            conn.execute("UPDATE admissions SET state='response_recorded' WHERE task_id=? AND chain_id=?",
                         (task_id, chain_id))
