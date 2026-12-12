"""SQLite storage for notes and small bits of state."""
import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    client TEXT NOT NULL DEFAULT '',     -- salted hash of the client IP, for rate limits only
    deleted INTEGER NOT NULL DEFAULT 0,
    shown_at REAL
);
CREATE INDEX IF NOT EXISTS notes_client ON notes(client, created_at);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    # -- notes
    def add_note(self, name: str, text: str, client: str) -> int:
        with self._lock, self._db:
            cur = self._db.execute("INSERT INTO notes (created_at, name, text, client) VALUES (?, ?, ?, ?)",
                                   (time.time(), name, text, client))
            return cur.lastrowid

    def latest_note(self):
        with self._lock:
            return self._db.execute("SELECT * FROM notes WHERE deleted = 0 ORDER BY id DESC LIMIT 1").fetchone()

    def get_note(self, note_id: int):
        with self._lock:
            return self._db.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()

    def list_notes(self, limit: int = 100, include_deleted: bool = True):
        q = "SELECT * FROM notes" + ("" if include_deleted else " WHERE deleted = 0") + " ORDER BY id DESC LIMIT ?"
        with self._lock:
            return self._db.execute(q, (limit,)).fetchall()

    def delete_note(self, note_id: int):
        with self._lock, self._db:
            self._db.execute("UPDATE notes SET deleted = 1 WHERE id = ?", (note_id,))

    def mark_shown(self, note_id: int):
        with self._lock, self._db:
            self._db.execute("UPDATE notes SET shown_at = ? WHERE id = ? AND shown_at IS NULL", (time.time(), note_id))

    def count_since(self, client: str, since: float) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM notes WHERE client = ? AND created_at >= ?",
                                    (client, since)).fetchone()[0]

    def last_from(self, client: str) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT MAX(created_at) FROM notes WHERE client = ?", (client,)).fetchone()
            return row[0]

    # -- key/value state (JSON encoded)
    def get(self, key: str, default=None):
        with self._lock:
            row = self._db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value):
        with self._lock, self._db:
            self._db.execute("INSERT INTO state (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))

    def close(self):
        with self._lock:
            self._db.close()
