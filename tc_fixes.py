"""The user's own answers: saved first, then the sorted copy is moved. No GUI code.

Fixes live in their own file. The saved results can be thrown away and rebuilt; these cannot.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from tc_labels import SET_ASIDE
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
            self._db = sqlite3.connect(self.path, timeout=5)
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

    def latest(self, key: str) -> Optional[list[str]]:
        """The answer as it is now, in case another window saved one since this was opened."""
        try:
            if self._db is None:
                if not self.path.exists():
                    return None
                self._open()
            row = self._db.execute("SELECT names FROM fixes WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None
        except (sqlite3.Error, ValueError, OSError, FixesUnreadable):
            return self.get(key)

    def save(self, changes: dict[str, Optional[list[str]]], moves: list[Move]) -> None:
        """Remember answers (None forgets one) and the moves they call for, all or nothing.

        A new answer replaces any move still waiting for an earlier one.
        """
        if self._db is None:
            self._create()
        with self._db:
            for key, names in changes.items():
                if names is None:
                    self._db.execute("DELETE FROM fixes WHERE key=?", (key,))
                else:
                    self._db.execute("INSERT OR REPLACE INTO fixes VALUES(?,?)", (key, json.dumps(names)))
            self._db.executemany("DELETE FROM waiting WHERE key=?", [(key,) for key in changes])
            self._db.executemany("INSERT OR REPLACE INTO waiting VALUES(?,?,?,?,?)",
                                 [(m.root, m.path, m.target, m.key, json.dumps(m.names)) for m in moves])
        for key, names in changes.items():
            if names is None:
                self._answers.pop(key, None)
            else:
                self._answers[key] = list(names)

    def waiting(self, root: Optional[Path] = None) -> list[Move]:
        if self._db is None:
            return []
        try:
            rows = self._db.execute("SELECT root, path, target, key, names FROM waiting").fetchall()
        except sqlite3.Error as e:
            raise FixesUnreadable(self.path, e) from e
        return [Move(r, p, t, k, tuple(json.loads(n))) for r, p, t, k, n in rows
                if root is None or r.lower() == str(root).lower()]

    def done(self, move: Move) -> None:
        try:
            with self._db:
                self._db.execute("DELETE FROM waiting WHERE root=? AND path=?", (move.root, move.path))
        except sqlite3.Error:
            pass  # harmless: the next sort sees that the file has already moved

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
    later = f"{old.name} could not be moved now ({{}}). The next sort will move it."
    if not root.is_dir():
        return None, later.format("the output folder is not there")
    try:
        if not old.exists():
            moved = dst.exists() and content_key(dst) == move.key  # the app closed right after moving it
            store.forget_place(root, move.path)
            store.flush()
            fixes.done(move)
            return (dst, "") if moved else \
                (None, f"{old.name} is no longer where it was sorted to, so only the name was saved.")
        if content_key(old) != move.key:
            fixes.done(move)
            return None, f"{old.name} has changed since it was sorted, so it was left where it is."
        n = 2
        while dst.exists():
            dst = (root / move.target).with_stem(f"{Path(move.target).stem}_{n}")
            n += 1
        for wait in (0.1, 0.2, 0.3, 0.4, None):
            try:
                refile(root, old, dst, list(move.names), store)
                break
            except PermissionError:  # often only a picture still being read
                if wait is None:
                    store.forget_place(root, dst.relative_to(root).as_posix())
                    raise
                time.sleep(wait)
    except OSError as e:
        return None, later.format(e.strerror or e)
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
    suggested: list[str]         # what the rules say, leaving out any fix
    status: str                  # ok, or a key of SET_ASIDE
    score: float = 0.0           # certainty of the name it is filed under
    paths: list[Path] = field(default_factory=list)  # sorted copies; empty after a dry run
    is_original: bool = False    # the sorted file is the user's own original, so it stays
    renamed: bool = False        # given another species by its burst
    by_burst: bool = False       # any name that came from its burst, so the score is another photo's
    burst: Optional[int] = None
    fixed: bool = False
    at: Optional[float] = None   # where in a video the animal was found
    box: Optional[list[float]] = None  # x, y, width, height, as parts of the picture
    camera: Optional[tuple] = None  # folder, make and model
    taken: Optional[datetime] = None  # from the photo itself; None for videos

    @property
    def folder(self) -> str:
        return self.names[0]

    @property
    def picture(self) -> Path:
        return self.paths[0] if self.paths else self.source


@dataclass
class _Moved:
    move: Move
    names: list[str]             # what the file was filed under
    placement: Optional[list[str]]
    by_burst: bool
    now: Optional[Path] = None   # None while the move is still waiting


@dataclass
class _Click:
    """One Right or Fix, with what it takes to reverse it."""
    before: dict[str, Optional[list[str]]]
    after: dict[str, list[str]]
    looked: list[tuple[Record, list[str]]]
    moved: list[_Moved]
    replaced: list[Move]         # moves that were still waiting for an earlier answer
    stood: set[Path]             # where the files were when the user clicked


class Fixer:
    """Applies Right, Fix and Undo to the records of the last sort."""

    def __init__(self, open_fixes: Callable[[], Fixes], open_store: Callable[[], Store]):
        self._open_fixes, self._open_store = open_fixes, open_store
        self._records: list[Record] = []
        self._clicks: list[_Click] = []

    def set_records(self, records: list[Record]) -> None:
        self._records = records

    @property
    def can_undo(self) -> bool:
        return bool(self._clicks)

    def right(self, records: list[Record]) -> list[str]:
        """The files are filed correctly. Remembered, so no later sort changes them."""
        return self._apply(records, {r.key: list(r.names) for r in records}, move=False)

    def fix(self, records: list[Record], names: list[str]) -> list[str]:
        """Refile under names, the first one being the folder. Returns anything the user should know."""
        for alone in SET_ASIDE.values():
            if alone in names:
                names = [alone]
        names = list({n.lower(): n for n in reversed(names)}.values())[::-1]
        return self._apply(records, {r.key: list(names) for r in records}, move=True) if names else []

    def _apply(self, clicked: list[Record], after: dict[str, list[str]], move: bool) -> list[str]:
        # Identical files share an answer. Copies the user did not point at move only if the app put them there.
        chosen = {id(r) for r in clicked}
        touched = clicked + [r for r in self._records if r.key in after and id(r) not in chosen]
        try:
            fixes = self._open_fixes()
        except FixesUnreadable as e:
            return [str(e)]
        store = self._open_store()
        try:
            click = _Click({k: fixes.get(k) for k in after}, after, [(r, r.names) for r in touched], [],
                           [m for m in fixes.waiting() if m.key in after], {p for r in touched for p in r.paths})
            taken: set[str] = set()
            for r in touched:
                names = after[r.key]
                for path in r.paths:
                    rel = path.relative_to(r.root).as_posix()
                    placement = store.placement(r.root, rel)
                    if placement is None and id(r) not in chosen:
                        continue
                    if not move or r.is_original or right_place(r.root, path, names, r.subfolders):
                        continue
                    dst = free_path(r.root, r.when, names, path.suffix, r.subfolders, taken)
                    click.moved.append(_Moved(
                        Move(str(r.root), rel, dst.relative_to(r.root).as_posix(), r.key, tuple(names)),
                        r.names, placement, store.from_burst(r.root, rel)))
            try:
                fixes.save(after, [m.move for m in click.moved])
            except (sqlite3.Error, OSError, FixesUnreadable) as e:
                return [f"The fix could not be saved, so nothing was moved ({e})."]
            self._clicks.append(click)
            problems = []
            for m in click.moved:
                m.now, problem = carry_out(m.move, fixes, store)
                if problem:
                    problems.append(problem)
                else:
                    self._relocate(touched, Path(m.move.root) / m.move.path, m.now)
            for r in touched:
                r.fixed = True
                if not r.paths or right_place(r.root, r.paths[0], after[r.key], r.subfolders):
                    r.names = after[r.key]
            return problems
        finally:
            store.close()
            fixes.close()

    @staticmethod
    def _relocate(records: list[Record], old: Path, new: Path) -> None:
        for r in records:
            r.paths = [new if p == old else p for p in r.paths]

    def undo(self) -> list[str]:
        """Reverse the last Right or Fix, and put its files back where they were."""
        if not self._clicks:
            return []
        click = self._clicks[-1]
        try:
            fixes = self._open_fixes()
        except FixesUnreadable as e:
            return [str(e)]
        store = self._open_store()
        try:
            keys = {k for k, names in click.after.items() if fixes.get(k) == names}
            if not keys:
                self._clicks.pop()
                return ["That file was answered again in another window, so it was left as it is."]
            try:
                back = self._moves_back(click, keys, store)
                fixes.save({k: click.before[k] for k in keys}, [m.move for m in back])
            except (sqlite3.Error, OSError, FixesUnreadable) as e:
                return [f"The undo did not work, so nothing was moved ({e}). Try it again."]
            self._clicks.pop()

            now = [r for r in self._records if r.key in keys]
            everyone = now + [r for r, _ in click.looked if r.key in keys and not any(r is n for n in now)]
            earlier = {id(r): names for r, names in click.looked}
            for r in everyone:
                r.fixed = click.before[r.key] is not None
                if not r.paths:
                    r.names = earlier.get(id(r)) or click.before[r.key] or r.suggested
            problems = []
            for m in back:
                here, problem = carry_out(m.move, fixes, store)
                if problem:
                    problems.append(problem)
                    continue
                root, rel = Path(m.move.root), here.relative_to(m.move.root).as_posix()
                if m.placement is None:
                    store.forget_place(root, rel)  # sorted before 1.5, so there was no record
                elif m.by_burst:
                    store.plan_place(root, rel, m.placement, True)
                self._relocate(everyone, root / m.move.path, here)
                for r in everyone:
                    if r.paths and r.paths[0] == here:
                        r.names = list(m.names)
            return problems
        finally:
            store.close()
            fixes.close()

    def _moves_back(self, click: _Click, keys: set[str], store: Store) -> list[_Moved]:
        """What has to move to reverse a click, going by where the files are now."""
        back, handled = [], set(click.stood)
        replaced = {(m.root, m.path): m for m in click.replaced if m.key in keys}
        for m in click.moved:
            root = Path(m.move.root)
            now = m.now or root / m.move.target
            if m.move.key not in keys:
                continue
            if root.is_dir():
                if not now.exists() or content_key(now) != m.move.key:
                    continue  # never moved, or moved on since; the records below say where it is
            elif m.now is None:
                continue
            handled.add(now)
            first = replaced.pop((m.move.root, m.move.path), None)
            if first:  # the answer before this one never got its move, so go straight there
                back.append(_Moved(replace(first, path=now.relative_to(root).as_posix()), list(first.names),
                                   list(first.names), False))
                continue
            back.append(_Moved(Move(m.move.root, now.relative_to(root).as_posix(), m.move.path, m.move.key,
                                    tuple(m.placement or m.names)), m.names, m.placement, m.by_burst))
        for m in replaced.values():
            if (Path(m.root) / m.path).exists() or not Path(m.root).is_dir():
                back.append(_Moved(m, list(m.names), list(m.names), False))
        # Files a later sort put under the undone names, in this output or with other settings.
        taken: set[str] = set()
        for r in self._records:
            if r.key not in keys or r.is_original:
                continue
            names = click.before[r.key] or r.suggested
            for path in r.paths:
                rel = path.relative_to(r.root).as_posix()
                if path in handled or store.placement(r.root, rel) != click.after[r.key] or \
                        right_place(r.root, path, names, r.subfolders):
                    continue
                dst = free_path(r.root, r.when, names, path.suffix, r.subfolders, taken)
                back.append(_Moved(Move(str(r.root), rel, dst.relative_to(r.root).as_posix(), r.key, tuple(names)),
                                   names, names, False))
        return back
