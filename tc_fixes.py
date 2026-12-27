"""The user's own answers: saved first, then the sorted copy is moved. No GUI code.

Fixes live in their own file. The saved results can be thrown away and rebuilt; these cannot.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from tc_labels import BLANK, REVIEW
from tc_plan import free_path, refile, right_place
from tc_store import Store, content_key

_RESERVED = {"con", "prn", "aux", "nul", *(f"{d}{n}" for d in ("com", "lpt") for n in range(1, 10))}


class FixesUnreadable(Exception):
    """The file of fixes is there but cannot be used. Sorting without it would undo the user's work."""

    def __init__(self, path: Path, why: object):
        super().__init__(f"Your saved fixes could not be read ({why}). Nothing was sorted, because sorting without "
                         f"them could undo your fixes. Close any other TrailCam Sorter window and try again. "
                         f"The file is {path}")


def fixes_path(results_path: Path) -> Path:
    return results_path.with_name("fixes.db")


def check_name(text: str) -> str:
    """A name the user typed, tidied, or ValueError saying what is wrong with it."""
    name = " ".join(text.split())
    if not name:
        raise ValueError("Type a name first.")
    if len(name) > 60:
        raise ValueError("Keep the name to 60 characters.")
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or ".." in name:
        raise ValueError('A name cannot contain  < > : " / \\ | ? *  or two dots in a row.')
    if " + " in f" {name} ":
        raise ValueError("Add one animal at a time instead of using a plus sign.")
    if name.endswith(".") or name.startswith("."):
        raise ValueError("A name cannot start or end with a dot.")
    if re.search(r"_\d+$", name):
        raise ValueError("A name cannot end with an underscore and a number.")
    if name.split(".")[0].strip().lower() in _RESERVED:
        raise ValueError(f"Windows does not allow a folder called {name}.")
    return name


@dataclass(frozen=True)
class Move:
    """One sorted copy waiting to go to its new place. Paths are relative to the output folder."""
    root: str
    path: str
    target: str
    key: str
    names: tuple[str, ...]


class Fixes:
    """Answers by photo content. Opening it never creates the file; saving the first fix does."""

    def __init__(self, path: Path):
        self.path = path
        self._db: Optional[sqlite3.Connection] = None
        try:
            there = path.exists()
            if there and path.stat().st_size == 0:
                raise FixesUnreadable(path, "the file is empty")
        except OSError as e:
            raise FixesUnreadable(path, e) from e
        if there:
            self._open()

    def _open(self) -> None:
        try:
            self._db = sqlite3.connect(self.path, timeout=10)
            if self._db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("the file is damaged")
            self._answers = {k: json.loads(v) for k, v in self._db.execute("SELECT key, names FROM fixes")}
            self._db.execute("SELECT root, path, target, key, names FROM waiting LIMIT 1").fetchone()
        except (sqlite3.Error, ValueError) as e:
            self.close()
            raise FixesUnreadable(self.path, e) from e

    def _create(self) -> None:
        """Built under another name first, so a half-made file is never mistaken for the real one."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_name(f"{self.path.name}.{os.getpid()}.new")
        part.unlink(missing_ok=True)
        db = sqlite3.connect(part)
        try:
            db.execute("CREATE TABLE fixes(key TEXT PRIMARY KEY, names TEXT NOT NULL)")
            db.execute("CREATE TABLE waiting(root TEXT, path TEXT, target TEXT, key TEXT, names TEXT, "
                       "PRIMARY KEY(root, path))")
            db.commit()
        finally:
            db.close()
        try:
            os.rename(part, self.path)
        except FileExistsError:
            part.unlink(missing_ok=True)  # another window was first
        self._open()

    _answers: dict[str, list[str]] = {}

    def get(self, key: str) -> Optional[list[str]]:
        return self._answers.get(key)

    def save(self, changes: dict[str, Optional[list[str]]], moves: list[Move]) -> None:
        """Remember answers (None forgets one) and the moves they call for, all or nothing."""
        if self._db is None:
            self._create()
        with self._db:
            for key, names in changes.items():
                if names is None:
                    self._db.execute("DELETE FROM fixes WHERE key=?", (key,))
                else:
                    self._db.execute("INSERT OR REPLACE INTO fixes VALUES(?,?)", (key, json.dumps(names)))
            self._db.executemany("INSERT OR REPLACE INTO waiting VALUES(?,?,?,?,?)",
                                 [(m.root, m.path, m.target, m.key, json.dumps(m.names)) for m in moves])
        for key, names in changes.items():
            if names is None:
                self._answers.pop(key, None)
            else:
                self._answers[key] = list(names)

    def waiting(self, root: Path) -> list[Move]:
        if self._db is None:
            return []
        try:
            rows = self._db.execute("SELECT root, path, target, key, names FROM waiting").fetchall()
        except sqlite3.Error as e:
            raise FixesUnreadable(self.path, e) from e
        return [Move(r, p, t, k, tuple(json.loads(n))) for r, p, t, k, n in rows if r.lower() == str(root).lower()]

    def done(self, move: Move) -> None:
        with self._db:
            self._db.execute("DELETE FROM waiting WHERE root=? AND path=?", (move.root, move.path))

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None


def carry_out(move: Move, fixes: Fixes, store: Store) -> tuple[Optional[Path], str]:
    """Move one sorted copy. Returns where it is now, or None and what to tell the user."""
    root = Path(move.root)
    old, dst = root / move.path, root / move.target
    home = root.resolve()
    if home not in old.resolve().parents or home not in dst.resolve().parents:
        fixes.done(move)
        return None, f"{old.name} was left alone, because its new place is outside the output folder."
    try:
        if not old.exists():
            fixes.done(move)
            return None, f"{old.name} is no longer where it was sorted to, so only the name was saved."
        if content_key(old) != move.key:
            fixes.done(move)
            return None, f"{old.name} has changed since it was sorted, so it was left where it is."
        n = 2
        while dst.exists():
            dst = (root / move.target).with_stem(f"{Path(move.target).stem}_{n}")
            n += 1
        refile(root, old, dst, list(move.names), store)
    except OSError as e:
        return None, f"{old.name} could not be moved now ({e.strerror or e}). The next sort will move it."
    fixes.done(move)
    return dst, ""


def finish_waiting(fixes: Fixes, store: Store, root: Path, log: logging.Logger) -> None:
    """Carry out moves that were saved but not made, because the app closed or a file was open."""
    for move in fixes.waiting(root):
        path, problem = carry_out(move, fixes, store)
        log.info("%s", problem or f"Finished an earlier fix: {path.relative_to(root)}")


@dataclass
class Record:
    """What a sort did with one file, for the Check tab."""
    key: str
    source: Path
    when: str                    # YYYYMMDD_HHMMSS
    root: Path                   # output folder
    subfolders: bool
    names: list[str]             # what it is really filed under
    suggested: list[str]         # what the rules say
    status: str                  # ok | blank | review
    score: float = 0.0           # certainty of the name it is filed under
    paths: list[Path] = field(default_factory=list)  # sorted copies; empty after a dry run
    is_original: bool = False    # the sorted file is the user's own original, so it stays
    renamed: bool = False        # given another species by its burst
    by_burst: bool = False       # any name that came from its burst, so the score is another photo's
    burst: Optional[int] = None
    fixed: bool = False
    at: Optional[float] = None   # where in a video the animal was found
    box: Optional[list[float]] = None  # x, y, width, height, as parts of the picture

    @property
    def folder(self) -> str:
        return self.names[0]

    @property
    def picture(self) -> Path:
        return self.paths[0] if self.paths else self.source


@dataclass
class _Was:
    record: Record
    names: list[str]
    fixed: bool
    old: Optional[Path] = None   # the copy before the fix, and after it
    new: Optional[Path] = None
    placement: Optional[list[str]] = None
    by_burst: bool = False


class Fixer:
    """Applies Right, Fix and Undo to the records of the last sort."""

    def __init__(self, open_fixes: Callable[[], Fixes], open_store: Callable[[], Store]):
        self._open_fixes, self._open_store = open_fixes, open_store
        self._records: list[Record] = []
        self._undo: list[tuple[dict[str, Optional[list[str]]], list[_Was]]] = []

    def set_records(self, records: list[Record]) -> None:
        self._records = records

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    def right(self, records: list[Record]) -> list[str]:
        """The files are filed correctly. Remembered, so no later sort changes them."""
        return self._apply([(r, list(r.names)) for r in records])

    def fix(self, records: list[Record], names: list[str]) -> list[str]:
        """Refile under names, the first one being the folder. Returns anything the user should know."""
        for alone in (BLANK, REVIEW):
            if alone in names:
                names = [alone]
        names = list({n.lower(): n for n in reversed(names)}.values())[::-1]
        return self._apply([(r, list(names)) for r in records]) if names else []

    def _apply(self, answers: list[tuple[Record, list[str]]]) -> list[str]:
        by_key = {r.key: names for r, names in answers}
        # Every identical copy gets the same answer.
        touched = [r for r in self._records if r.key in by_key] or [r for r, _ in answers]
        try:
            fixes = self._open_fixes()
        except FixesUnreadable as e:
            return [str(e)]
        store = self._open_store()
        try:
            before = {key: fixes.get(key) for key in by_key}
            undo, moves, taken = [], [], set()
            for r in touched:
                names = by_key[r.key]
                was = _Was(r, r.names, r.fixed)
                undo.append(was)
                if r.is_original:
                    continue
                for path in r.paths:
                    if right_place(r.root, path, names, r.subfolders) or names == r.names:
                        continue
                    rel = path.relative_to(r.root).as_posix()
                    dst = free_path(r.root, r.when, names, path.suffix, r.subfolders, taken)
                    moves.append((Move(str(r.root), rel, dst.relative_to(r.root).as_posix(), r.key, tuple(names)),
                                  _Was(r, r.names, r.fixed, path, None, store.placement(r.root, rel),
                                       store.from_burst(r.root, rel))))
            try:
                fixes.save(by_key, [m for m, _ in moves])
            except (sqlite3.Error, OSError, FixesUnreadable) as e:
                return [f"The fix could not be saved, so nothing was moved ({e})."]
            problems = []
            for r in touched:
                r.names, r.fixed = by_key[r.key], True
            for move, was in moves:
                was.new, problem = carry_out(move, fixes, store)
                if problem:
                    problems.append(problem)
                else:
                    was.record.paths[was.record.paths.index(was.old)] = was.new
                    undo.append(was)
            self._undo.append((before, undo))
            return problems
        finally:
            store.close()
            fixes.close()

    def undo(self) -> list[str]:
        """Reverse the last Right or Fix, and put its files back where they were."""
        if not self._undo:
            return []
        before, items = self._undo[-1]
        try:
            fixes = self._open_fixes()
        except FixesUnreadable as e:
            return [str(e)]
        store = self._open_store()
        try:
            moves = []
            for was in items:
                if was.new is not None:
                    root = was.record.root
                    moves.append((Move(str(root), was.new.relative_to(root).as_posix(),
                                       was.old.relative_to(root).as_posix(), was.record.key,
                                       tuple(was.placement or was.names)), was))
            try:
                fixes.save(before, [m for m, _ in moves])
            except (sqlite3.Error, OSError, FixesUnreadable) as e:
                return [f"The undo could not be saved, so nothing was moved ({e})."]
            self._undo.pop()
            problems = []
            for move, was in moves:
                back, problem = carry_out(move, fixes, store)
                if problem:
                    problems.append(problem)
                    continue
                rel = back.relative_to(was.record.root).as_posix()
                if was.placement is None:
                    store.forget_place(was.record.root, rel)  # sorted before 1.5, so there was no record
                elif was.by_burst:
                    store.plan_place(was.record.root, rel, was.placement, True)
                # A sort since then has made new records for the same files.
                for r in self._records:
                    r.paths = [back if p == was.new else p for p in r.paths]
                was.record.paths = [back if p == was.new else p for p in was.record.paths]
            current: dict[str, list[Record]] = {}
            for r in self._records:
                current.setdefault(r.key, []).append(r)
            for was in items:
                if was.new is None:
                    same = current.get(was.record.key, [])
                    for r in [was.record] if was.record in same or not same else same:
                        r.names, r.fixed = was.names, was.fixed
            return problems
        finally:
            store.close()
            fixes.close()
