"""SQLite storage: the configured printers. Live status and history come from the
printers themselves (Moonraker), so there is little to keep here."""

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS printers (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL,
    url       TEXT NOT NULL,
    api_key   TEXT NOT NULL DEFAULT '',
    webcam    TEXT NOT NULL DEFAULT '',   -- snapshot URL override, '' = from Moonraker
    position  INTEGER NOT NULL DEFAULT 0,
    created   REAL NOT NULL DEFAULT (strftime('%s','now'))
);
"""

FIELDS = ("name", "url", "api_key", "webcam")


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)

    def printers(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM printers ORDER BY position, id").fetchall()
        return [dict(r) for r in rows]

    def printer(self, pid: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM printers WHERE id = ?", (pid,)).fetchone()
        return dict(row) if row else None

    def add(self, data: dict) -> int:
        with self._lock, self._conn:
            pos = self._conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM printers").fetchone()[0]
            cur = self._conn.execute(
                "INSERT INTO printers (name, url, api_key, webcam, position) VALUES (?, ?, ?, ?, ?)",
                (*(data.get(f, "") for f in FIELDS), pos))
            return cur.lastrowid

    def update(self, pid: int, data: dict) -> None:
        sets = {f: data[f] for f in FIELDS if f in data}
        if not sets:
            return
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE printers SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                               (*sets.values(), pid))

    def delete(self, pid: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM printers WHERE id = ?", (pid,))

    def reorder(self, ids: list[int]) -> None:
        with self._lock, self._conn:
            for pos, pid in enumerate(ids, 1):
                self._conn.execute("UPDATE printers SET position = ? WHERE id = ?", (pos, pid))
