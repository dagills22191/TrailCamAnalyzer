"""Find boxes round things that never move, such as a stump. Pure: no models, no files."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Hashable, Optional

import numpy as np

from tc_labels import Reading

SAME_PLACE = 0.50   # boxes that overlap this much are in the same place
FILES = 5           # other files that must show it
HOURS = 24          # and the time they must cover, so an animal lying down is not enough
MOSTLY = 0.90       # share of the boxes there that hold nothing; at a perch, many are named birds


@dataclass
class Seen:
    folder: Hashable            # files from one folder share a camera
    key: str                    # content, so copies count once
    when: Optional[datetime]    # from the photo itself or its filename, never the file date
    reading: Reading


def could_be(reading: Reading) -> bool:
    """Whether every reason this file went to Review is a box that may be scenery."""
    return reading.status == "review" and bool(reading.doubts) and None not in reading.doubts


def _overlap(box: list, others: np.ndarray) -> np.ndarray:
    x, y, w, h = box
    wide = np.minimum(x + w, others[:, 0] + others[:, 2]) - np.maximum(x, others[:, 0])
    tall = np.minimum(y + h, others[:, 1] + others[:, 3]) - np.maximum(y, others[:, 1])
    both = np.clip(wide, 0, None) * np.clip(tall, 0, None)
    return both / np.maximum(w * h + others[:, 2] * others[:, 3] - both, 1e-12)


def find(files: list[Seen], step: Callable[[], None] = lambda: None) -> dict[int, int]:
    """A verdict on Review files, by position: how many boxes say it is scenery, or minus how many say a perch.

    Files without enough to go on are left out. The size lets a later sort of a few files give way to an
    earlier one that saw more. step() is called now and then and may raise to stop.
    """
    folders: dict[Hashable, list[int]] = defaultdict(list)
    for i, f in enumerate(files):
        folders[f.folder].append(i)
    found: dict[int, int] = {}
    for members in folders.values():
        doubtful = [i for i in members if could_be(files[i].reading)]
        sights = [(files[i], box, empty) for i in members for box, empty in files[i].reading.sights]
        if not doubtful or not sights:
            continue
        ids: dict[str, int] = {}
        owner = np.array([ids.setdefault(f.key, len(ids)) for f, _, _ in sights])
        boxes = np.array([box for _, box, _ in sights], float)
        empty = np.array([e for _, _, e in sights], bool)
        # Not timestamp(), which fails on Windows when a camera's clock was reset to 1970.
        times = np.array([(f.when - datetime(2000, 1, 1)).total_seconds() if f.when else np.nan for f, _, _ in sights])

        def verdict(box: list, me: int) -> int:
            there = (_overlap(box, boxes) >= SAME_PLACE) & (owner != me)
            still = there & empty
            if len(np.unique(owner[still])) < FILES:
                return 0
            if still.sum() < MOSTLY * there.sum():
                return -int(there.sum())
            known = times[still][~np.isnan(times[still])]
            return int(there.sum()) if known.size and known.max() - known.min() >= HOURS * 3600 else 0
        for i in doubtful:
            step()
            answer = min(verdict(box, ids.get(files[i].key, -1)) for box in files[i].reading.doubts)
            if answer:
                found[i] = answer
    return found
