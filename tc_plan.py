"""Decide what happens to each file, then do it.

Rules that must hold: never overwrite, never delete, never move a file the user
placed, never touch the source unless Move is on.
"""
from __future__ import annotations

import errno
import logging
import os
import re
import shutil
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from tc_labels import BLANK, REVIEW, Animal, file_label, is_vague, order_names
from tc_store import Store

COPY, MOVE, RELABEL, SKIP, DUPLICATE = "copy", "move", "relabel", "skip", "duplicate"
# 2026-12-07_12-29-56_Blue Jay + House Finch_2.jpg
_OUR_NAME = re.compile(r"^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_(.+?)(?:_\d+)?$")


PART = ".part"  # a copy still being written
_NOT_OUTPUT = {"$recycle.bin", "system volume information"}  # present when the output is a whole drive


@dataclass
class Job:
    src: Path
    when: str                       # YYYYMMDD_HHMMSS
    animals: list[Animal] = field(default_factory=list)
    status: str = "ok"              # ok | blank | review


@dataclass
class Action:
    kind: str
    src: Path
    names: list[str]
    dst: Optional[Path] = None      # where the file ends up; for skip, where it already is
    old: Optional[Path] = None      # relabel only: the earlier copy to move
    extra: list[Path] = field(default_factory=list)  # other earlier copies, left alone
    error: Optional[str] = None     # set when the file could not be copied or moved
    original_left: bool = False     # Move copied the file but could not remove the original

    @property
    def folder(self) -> str:
        return self.names[0]


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _index_by_size(root: Path) -> dict[int, list[Path]]:
    index: dict[int, list[Path]] = defaultdict(list)
    for folder, inner, names in os.walk(root):
        inner[:] = [d for d in inner if d.lower() not in _NOT_OUTPUT]
        for name in sorted(names):
            if name.startswith("_sort_report") or name.endswith(PART):
                continue
            path = Path(folder) / name
            try:
                index[path.stat().st_size].append(path)
            except OSError:
                continue
    return index


def make_plan(jobs: list[Job], dest_root: Path, source: Path, store: Store, *,
              same_content: Callable[[Path, Path], bool], move: bool = False, subfolders: bool = True,
              full_hash: Optional[Callable[[Path], Optional[str]]] = None,
              step: Optional[Callable[[int], None]] = None) -> list[Action]:
    """One action per job, in order. Touches nothing. full_hash turns exact-duplicate skipping on.

    step(i) is called before each job and may raise to stop.
    """
    counts: dict[str, int] = defaultdict(int)
    for job in jobs:
        for a in job.animals:
            counts[a.name] += 1

    index = _index_by_size(dest_root) if dest_root.is_dir() else {}
    claimed: set[Path] = set()   # earlier copies already matched to a source file
    reserved: set[str] = set()   # destinations handed out in this plan
    seen: set[str] = set()
    plan: list[Action] = []

    def label_of(path: Path) -> Optional[str]:
        """The label in one of our filenames, if the file sits where that label belongs."""
        m = _OUR_NAME.match(path.stem)
        if not m:
            return None
        if path.parent == dest_root:
            return m[1]
        first = m[1].split(" + ")[0]
        return m[1] if path.parent.parent == dest_root and path.parent.name.lower() == first.lower() else None

    def filed_as(path: Path) -> Optional[list[str]]:
        """Names on an earlier copy the app may move, or None when it must be left alone."""
        if _inside(path, source):
            return None
        names = store.placement(dest_root, path.relative_to(dest_root).as_posix())
        if names:
            return names
        old = label_of(path)
        return [old] if old and is_vague(old) else None

    for i, job in enumerate(jobs):
        if step:
            step(i)
        if full_hash is not None:
            digest = full_hash(job.src)
            if digest and digest in seen:
                plan.append(Action(DUPLICATE, job.src, ["Duplicate"]))
                continue
            if digest:
                seen.add(digest)

        base = {"blank": [BLANK], "review": [REVIEW]}.get(job.status) or order_names(job.animals, counts)
        try:
            size = job.src.stat().st_size
        except OSError:
            size = -1
        stamp = f"{job.when[:4]}-{job.when[4:6]}-{job.when[6:8]}_{job.when[9:11]}-{job.when[11:13]}-{job.when[13:15]}"

        def right_place(path: Path, names: list[str]) -> bool:
            label = label_of(path)
            home = dest_root / names[0] if subfolders or names[0] == BLANK else dest_root
            return label is not None and label.lower() == file_label(names).lower() and path.parent == home

        def already_sorted(path: Path) -> bool:
            """A file in the source folder only counts when it already sits where it belongs.

            The source can be inside the output, and then every file would match itself.
            """
            if not _inside(path, source):
                return True
            previous = store.placement(dest_root, path.relative_to(dest_root).as_posix())
            return right_place(path, order_names(job.animals, counts, previous) if job.status == "ok" else base)

        found = [p for p in index.get(size, [])
                 if p not in claimed and already_sorted(p) and same_content(job.src, p)]
        chosen, names, old_names = None, base, None
        if found:
            def options():
                for p in found:
                    old = filed_as(p)
                    new = order_names(job.animals, counts, old) if job.status == "ok" else base
                    rank = 0 if right_place(p, new) else 1 if old else 2
                    yield rank, not p.name.startswith(stamp), str(p), p, new, old
            _, _, _, chosen, names, old_names = min(options(), key=lambda o: o[:3])
            claimed.add(chosen)
        extra = [p for p in found if p != chosen and p != job.src and not _inside(p, source)]

        if chosen is not None:
            if right_place(chosen, names) or old_names is None or not _improves(old_names, names):
                plan.append(Action(SKIP, job.src, names, chosen, extra=extra))
                continue

        folder = dest_root / names[0] if subfolders or names[0] == BLANK else dest_root
        ext = job.src.suffix.lower()
        n = 1
        while True:
            dst = folder / f"{stamp}_{file_label(names)}{'' if n == 1 else f'_{n}'}{ext}"
            if str(dst).lower() not in reserved and not dst.exists():
                break
            n += 1
        reserved.add(str(dst).lower())
        kind = RELABEL if chosen is not None else MOVE if move else COPY
        plan.append(Action(kind, job.src, names, dst, chosen, extra))
    _free_twins(plan)
    return plan


def _improves(old: list[str], new: list[str]) -> bool:
    """Whether new names are worth moving a file for. Changing a setting must never undo a name."""
    before, after = {n.lower() for n in old}, {n.lower() for n in new}
    if before == after:
        return False
    lost = {n for n in before - after if not is_vague(n)}
    gained = {n for n in after - before if not is_vague(n)}
    return bool(gained) or not lost


def _free_twins(plan: list[Action]) -> None:
    """Identical source files each claim one copy, so a copy claimed later is not an extra."""
    used = {a.dst for a in plan if a.kind == SKIP} | {a.old for a in plan if a.kind == RELABEL}
    for action in plan:
        action.extra = [p for p in action.extra if p not in used]


def _remove(path: Path) -> None:
    """Delete a file even if it is marked read-only."""
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        path.unlink(missing_ok=True)


def _transfer(src: Path, dst: Path, keep: bool) -> bool:
    """Copy or move without ever leaving a half-written file under its final name.

    Returns False when a move copied the file but could not remove the original.
    """
    if not keep and src.stat().st_dev == dst.parent.stat().st_dev:
        os.rename(src, dst)
        return True
    part = dst.with_name(f"{dst.name}.{os.getpid()}{PART}")  # two windows may share an output
    try:
        shutil.copy2(src, part)
        os.rename(part, dst)
    except BaseException:
        try:
            _remove(part)  # only ever our own unfinished copy
        except OSError:
            pass
        raise
    if not keep:
        try:
            _remove(src)
        except OSError:
            return False
    return True


def execute(plan: list[Action], dest_root: Path, store: Store, log: logging.Logger, *, dry_run: bool = False,
            step: Optional[Callable[[int], None]] = None) -> None:
    """Carry out a plan. step(i) is called before each action and may raise to stop."""
    prefix = "[DRY RUN] " if dry_run else ""
    for i, action in enumerate(plan):
        if step:
            step(i)
        for path in action.extra:
            log.info("%sAnother copy of %s was left at %s", prefix, action.src.name, path.relative_to(dest_root))
        if action.kind in (SKIP, DUPLICATE):
            log.debug("%s%s %s", prefix, action.kind.upper(), action.src.name)
            continue
        rel = action.dst.relative_to(dest_root).as_posix()
        came = action.old.relative_to(dest_root).as_posix() if action.old else action.src.name
        log.log(logging.INFO if action.kind == RELABEL and dry_run else logging.DEBUG,
                "%s%s %s -> %s", prefix, action.kind.upper(), came, rel)
        if dry_run:
            continue
        try:
            action.dst.parent.mkdir(parents=True, exist_ok=True)
            if action.dst.exists():
                raise FileExistsError(errno.EEXIST, "a file with this name already exists", str(action.dst))
            # Recorded first, so a crash in between is recognised next time.
            store.plan_place(dest_root, rel, action.names)
            store.flush()
            if action.kind == RELABEL:
                os.rename(action.old, action.dst)
            else:
                action.original_left = not _transfer(action.src, action.dst, keep=action.kind == COPY)
                if action.original_left:
                    log.warning("Copied %s, but the original could not be removed.", action.src.name)
        except OSError as e:
            if e.errno == errno.ENOSPC or getattr(e, "winerror", None) == 112:
                raise  # the disk is full, so every other file would fail too
            action.error = str(e)
            log.warning("Could not %s %s: %s", action.kind, action.src.name, e)
            continue
        if action.kind == RELABEL:
            store.forget_place(dest_root, came)
            store.flush()
            folder = action.old.parent
            if folder != dest_root:
                try:
                    folder.rmdir()  # only succeeds when it is completely empty
                except OSError:
                    pass
    store.flush()
