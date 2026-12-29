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

from tc_labels import BLANK, REJECT, SET_ASIDE, Animal, file_label, is_vague, order_names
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
    status: str = "ok"              # ok, or a key of SET_ASIDE
    by_burst: bool = False          # the name came from the photos around this one
    fixed: Optional[list[str]] = None  # the user's own answer; beats everything else


@dataclass
class Action:
    kind: str
    src: Path
    names: list[str]
    dst: Optional[Path] = None      # where the file ends up; for skip, where it already is
    old: Optional[Path] = None      # relabel only: the earlier copy to move
    extra: list[Path] = field(default_factory=list)  # other earlier copies, left alone
    error: Optional[str] = None     # set when the file could not be copied or moved
    automatic: list[str] = field(default_factory=list)  # names without the user's fix
    actual: list[str] = field(default_factory=list)  # names the file really has afterwards
    by_burst: bool = False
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


def home_of(root: Path, names: list[str], subfolders: bool) -> Path:
    return root / names[0] if subfolders or names[0] in (BLANK, REJECT) else root


def label_of(root: Path, path: Path) -> Optional[str]:
    """The label in one of our filenames, if the file sits where that label belongs."""
    m = _OUR_NAME.match(path.stem)
    if not m:
        return None
    if path.parent == root:
        return m[1]
    first = m[1].split(" + ")[0]
    return m[1] if path.parent.parent == root and path.parent.name.lower() == first.lower() else None


def right_place(root: Path, path: Path, names: list[str], subfolders: bool) -> bool:
    label = label_of(root, path)
    return (label is not None and label.lower() == file_label(names).lower()
            and path.parent == home_of(root, names, subfolders))


def free_path(root: Path, when: str, names: list[str], ext: str, subfolders: bool, taken: set[str]) -> Path:
    """An unused destination, added to taken."""
    stamp = f"{_stamp(when)}_{file_label(names)}"
    n = 1
    while True:
        dst = home_of(root, names, subfolders) / f"{stamp}{'' if n == 1 else f'_{n}'}{ext.lower()}"
        if str(dst).lower() not in taken and not dst.exists():
            taken.add(str(dst).lower())
            return dst
        n += 1


def _stamp(when: str) -> str:
    return f"{when[:4]}-{when[4:6]}-{when[6:8]}_{when[9:11]}-{when[11:13]}-{when[13:15]}"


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

    def unfixed(job: Job, previous: Optional[list[str]] = None) -> list[str]:
        return [SET_ASIDE[job.status]] if job.status in SET_ASIDE else order_names(job.animals, counts, previous)

    index = _index_by_size(dest_root) if dest_root.is_dir() else {}
    claimed: set[Path] = set()   # earlier copies already matched to a source file
    reserved: set[str] = set()   # destinations handed out in this plan
    seen: set[str] = set()
    plan: list[Action] = []

    def placed(path: Path) -> Optional[list[str]]:
        return store.placement(dest_root, path.relative_to(dest_root).as_posix())

    def filed_as(path: Path) -> Optional[list[str]]:
        """Names on an earlier copy the app may move, or None when it must be left alone."""
        if _inside(path, source):
            return None
        names = placed(path)
        if names:
            return names
        old = label_of(dest_root, path)
        return [old] if old and is_vague(old) else None

    def really(path: Path, names: list[str]) -> list[str]:
        """The names a file that stays put is really filed under."""
        if right_place(dest_root, path, names, subfolders):
            return names
        label = label_of(dest_root, path)
        if path.parent == dest_root and label is None:
            return names
        return placed(path) or (label.split(" + ") if label else [path.parent.name])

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

        def wanted(previous: Optional[list[str]] = None) -> list[str]:
            return job.fixed or unfixed(job, previous)

        try:
            size = job.src.stat().st_size
        except OSError:
            size = -1
        stamp = _stamp(job.when)

        def already_sorted(path: Path) -> bool:
            """A file in the source folder only counts when it already sits where it belongs.

            The source can be inside the output, and then every file would match itself.
            """
            if not _inside(path, source):
                return True
            if job.fixed and path == job.src and not move and label_of(dest_root, path):
                return True  # the user's own file, already sorted: a fix gives it a name, not a second copy
            return right_place(dest_root, path, wanted(placed(path)), subfolders)

        found = [p for p in index.get(size, [])
                 if p not in claimed and already_sorted(p) and same_content(job.src, p)]
        chosen, names, old_names = None, wanted(), None
        if found:
            def options():
                for p in found:
                    old = filed_as(p)
                    new = wanted(old)
                    rank = 0 if right_place(dest_root, p, new, subfolders) else 1 if old else 2
                    yield rank, not p.name.startswith(stamp), str(p), p, new, old
            _, _, _, chosen, names, old_names = min(options(), key=lambda o: o[:3])
            claimed.add(chosen)
        extra = [p for p in found if p != chosen and p != job.src and not _inside(p, source)]

        if chosen is not None:
            stays = right_place(dest_root, chosen, names, subfolders) or old_names is None
            if not stays and not job.fixed:
                # This sort may see only part of the burst that settled the name.
                settled = store.from_burst(dest_root, chosen.relative_to(dest_root).as_posix())
                stays = settled and not set(old_names) <= set(names) or not _improves(old_names, names)
            if stays:
                plan.append(Action(SKIP, job.src, names, chosen, extra=extra, actual=really(chosen, names),
                                   by_burst=job.by_burst))
                continue

        dst = free_path(dest_root, job.when, names, job.src.suffix, subfolders, reserved)
        kind = RELABEL if chosen is not None else MOVE if move else COPY
        plan.append(Action(kind, job.src, names, dst, chosen, extra, actual=names,
                           by_burst=job.by_burst and not job.fixed))
    for action, job in zip(plan, jobs):
        action.automatic = action.names if not job.fixed else \
            unfixed(job)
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


def refile(root: Path, old: Path, dst: Path, names: list[str], store: Store, by_burst: bool = False) -> None:
    """Move one of the app's own copies inside the output folder. Never overwrites."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(errno.EEXIST, "a file with this name already exists", str(dst))
    # Recorded first, so a crash in between is recognised next time.
    store.plan_place(root, dst.relative_to(root).as_posix(), names, by_burst)
    store.flush()
    os.rename(old, dst)
    store.forget_place(root, old.relative_to(root).as_posix())
    store.flush()
    if old.parent != root:
        try:
            old.parent.rmdir()  # only succeeds when it is completely empty
        except OSError:
            pass


def execute(plan: list[Action], dest_root: Path, store: Store, log: logging.Logger, *, dry_run: bool = False,
            step: Optional[Callable[[int], None]] = None, answered: Optional[Callable[[int], bool]] = None) -> None:
    """Carry out a plan. step(i) is called before each action and may raise to stop.

    answered(i) says whether the user has fixed that file since the plan was made; it is then left alone.
    """
    prefix = "[DRY RUN] " if dry_run else ""
    for i, action in enumerate(plan):
        if step:
            step(i)
        for path in action.extra:
            log.info("%sAnother copy of %s was left at %s", prefix, action.src.name, path.relative_to(dest_root))
        if action.kind == RELABEL and not dry_run and answered and answered(i):
            action.kind, action.dst = SKIP, action.old
            action.actual = store.placement(dest_root, action.old.relative_to(dest_root).as_posix()) or action.actual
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
            if action.kind == RELABEL:
                refile(dest_root, action.old, action.dst, action.names, store, action.by_burst)
                continue
            action.dst.parent.mkdir(parents=True, exist_ok=True)
            if action.dst.exists():
                raise FileExistsError(errno.EEXIST, "a file with this name already exists", str(action.dst))
            store.plan_place(dest_root, rel, action.names, action.by_burst)  # recorded first, as in refile
            store.flush()
            action.original_left = not _transfer(action.src, action.dst, keep=action.kind == COPY)
            if action.original_left:
                log.warning("Copied %s, but the original could not be removed.", action.src.name)
        except OSError as e:
            if e.errno == errno.ENOSPC or getattr(e, "winerror", None) == 112:
                raise  # the disk is full, so every other file would fail too
            action.error = str(e)
            log.warning("Could not %s %s: %s", action.kind, action.src.name, e)
    store.flush()
