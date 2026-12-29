"""Saved results, so no file is identified twice. Never lets a sort fail."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Optional

SAMPLE = 64 * 1024


def default_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "TrailCamSorter" / "results.db"


def content_key(path: Path) -> str:
    """Identifies a file by content, because cameras reuse names: size plus its first and last 64 KB."""
    size = path.stat().st_size
    digest = hashlib.sha256(str(size).encode())
    with path.open("rb") as f:
        digest.update(f.read(SAMPLE))
        f.seek(max(0, size - SAMPLE))
        digest.update(f.read(SAMPLE))
    return digest.hexdigest()


class Store:
    """Identifications by content, and where the app put each file in an output folder.

    If the database cannot be used, the same calls work from memory for this run.
    """

    def __init__(self, path: Optional[Path], model: str, log: Optional[logging.Logger] = None,
                 wait: float = 30):
        self._wait = wait  # seconds to wait for another window that is saving
        self._model = model
        self._log = log or logging.getLogger(__name__)
        self._raw: dict[str, dict] = {}
        self._placed: dict[tuple[str, str], list[str]] = {}
        self._burst: dict[tuple[str, str], bool] = {}
        self._facts: dict[tuple[str, str], float] = {}
        self._db: Optional[sqlite3.Connection] = None
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self._open(path)
            except sqlite3.OperationalError:
                raise  # locked or unreachable, not damaged
            except sqlite3.DatabaseError as e:
                self._db.close()
                self._db = None
                os.replace(path, path.with_name(path.name + ".damaged"))
                self._log.warning("The saved results were damaged (%s); starting a new file.", e)
                self._open(path)
        except (sqlite3.Error, OSError) as e:
            self._give_up(e)

    def _open(self, path: Path) -> None:
        self._db = sqlite3.connect(path, timeout=self._wait)
        self._db.execute("CREATE TABLE IF NOT EXISTS results(key TEXT, model TEXT, raw TEXT, PRIMARY KEY(key, model))")
        self._db.execute("CREATE TABLE IF NOT EXISTS placed(root TEXT, path TEXT, names TEXT, PRIMARY KEY(root, path))")
        # A table of its own, so version 1.5 can still use this file.
        self._db.execute("CREATE TABLE IF NOT EXISTS burst_placed(root TEXT, path TEXT, PRIMARY KEY(root, path))")
        self._db.execute("CREATE TABLE IF NOT EXISTS facts(key TEXT, model TEXT, name TEXT, value REAL, "
                         "PRIMARY KEY(key, model, name))")
        self._db.commit()

    def _give_up(self, error: Exception) -> None:
        self._log.warning("Saved results are unavailable (%s); carrying on without them.", error)
        db, self._db = self._db, None
        if db is not None:
            try:
                db.close()
            except sqlite3.Error:
                pass

    def _run(self, sql: str, args: tuple) -> list:
        if self._db is None:
            return []
        try:
            return self._db.execute(sql, args).fetchall()
        except sqlite3.Error as e:
            self._give_up(e)
            return []

    def get(self, key: str) -> Optional[dict]:
        if key in self._raw:
            return self._raw[key]
        rows = self._run("SELECT raw FROM results WHERE key=? AND model=?", (key, self._model))
        try:
            return json.loads(rows[0][0]) if rows else None
        except ValueError:
            return None

    def put(self, key: str, raw: dict) -> None:
        self._raw[key] = raw
        self._run("INSERT OR REPLACE INTO results VALUES(?,?,?)", (key, self._model, json.dumps(raw)))

    def fact(self, key: str, name: str) -> Optional[float]:
        """A number worked out about a file earlier, such as its sharpness."""
        if (key, name) in self._facts:
            return self._facts[key, name]
        rows = self._run("SELECT value FROM facts WHERE key=? AND model=? AND name=?", (key, self._model, name))
        return rows[0][0] if rows else None

    def set_fact(self, key: str, name: str, value: float) -> None:
        self._facts[key, name] = value
        self._run("INSERT OR REPLACE INTO facts VALUES(?,?,?,?)", (key, self._model, name, value))

    @staticmethod
    def _place(root: Path, rel: str) -> tuple[str, str]:
        return str(root).lower(), rel.replace("\\", "/").lower()

    def placement(self, root: Path, rel: str) -> Optional[list[str]]:
        """The names the app filed this output path under, or None if the app did not put it there."""
        place = self._place(root, rel)
        if place in self._placed:
            return self._placed[place]
        rows = self._run("SELECT names FROM placed WHERE root=? AND path=?", place)
        try:
            return json.loads(rows[0][0]) if rows else None
        except ValueError:
            return None

    def from_burst(self, root: Path, rel: str) -> bool:
        """Whether the name this path was filed under came from the photos around it."""
        place = self._place(root, rel)
        if place in self._burst:
            return self._burst[place]
        return bool(self._run("SELECT 1 FROM burst_placed WHERE root=? AND path=?", place))

    def plan_place(self, root: Path, rel: str, names: list[str], by_burst: bool = False) -> None:
        """Record a destination. Called, and flushed, before the file goes there."""
        place = self._place(root, rel)
        self._placed[place] = list(names)
        self._burst[place] = by_burst
        self._run("INSERT OR REPLACE INTO placed VALUES(?,?,?)", (*place, json.dumps(names)))
        if by_burst:
            self._run("INSERT OR REPLACE INTO burst_placed VALUES(?,?)", place)
        else:
            self._run("DELETE FROM burst_placed WHERE root=? AND path=?", place)

    def forget_place(self, root: Path, rel: str) -> None:
        place = self._place(root, rel)
        self._placed.pop(place, None)
        self._burst.pop(place, None)
        self._run("DELETE FROM placed WHERE root=? AND path=?", place)
        self._run("DELETE FROM burst_placed WHERE root=? AND path=?", place)

    def flush(self) -> None:
        if self._db is not None:
            try:
                self._db.commit()
            except sqlite3.Error as e:
                self._give_up(e)

    def close(self) -> None:
        self.flush()
        if self._db is not None:
            self._db.close()
            self._db = None
