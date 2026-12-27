"""Make mammal photos taken seconds apart agree with each other. Pure: no models, no files."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Hashable, Optional

from tc_labels import (DOMESTIC, GROUP, HUMAN, MAMMAL, SPECIES, SQUIRREL, SURE_PERSON, Animal, Reading, names_in)

GAP = 5     # seconds between one photo and the next
LONGEST = 15  # seconds from the first photo to the last
ANOTHER, FILLED = "species", "filled"

# Animals the model mixes up in the same moment. A deer is not one of them.
_ALIKE = {"felidae", "canidae", "ursidae", "mustelidae", "mephitidae", "procyonidae"}
_ALSO_ALIKE = {"Wild Boar", "Domestic Cattle"}


@dataclass
class Shot:
    camera: Hashable
    when: Optional[datetime]  # from the photo itself, never the file date; None for videos
    reading: Reading


def group(shots: list[Shot]) -> list[list[int]]:
    """Positions of the photos in each burst, in time order. Photos on their own are left out."""
    cameras: dict[Hashable, list[tuple[datetime, int]]] = defaultdict(list)
    for i, shot in enumerate(shots):
        if shot.when is not None:
            cameras[shot.camera].append((shot.when, i))
    bursts = []
    for photos in cameras.values():
        photos.sort()
        current = [photos[0]]
        for when, i in photos[1:]:
            if (when - current[-1][0]).total_seconds() > GAP or (when - current[0][0]).total_seconds() > LONGEST:
                bursts.append(current)
                current = []
            current.append((when, i))
        bursts.append(current)
    return [[i for _, i in b] for b in bursts if len(b) > 1]


def _named_mammal(a: Animal) -> bool:
    return a.level in (SPECIES, DOMESTIC) and a.cls == "mammalia"


def _fits(vague: Animal, named: Animal) -> bool:
    return vague.name == MAMMAL or vague.name == SQUIRREL and named.family == "sciuridae"


def agree(shots: list[Shot], bursts: Optional[list[list[int]]] = None) -> list[tuple[Reading, str]]:
    """Each photo's reading once its burst has been heard, and how the burst changed it.

    The second value is "" (not changed), ANOTHER (given another species) or FILLED (a vague
    or unsure photo took the burst's name).
    """
    out = [(shot.reading, "") for shot in shots]
    for burst in group(shots) if bursts is None else bursts:
        readings = [shots[i].reading for i in burst]
        named = [{a.name for a in r.animals if _named_mammal(a)} for r in readings]
        totals: Counter = Counter()
        surest: dict[str, Animal] = {}
        for r in readings:
            for a in filter(_named_mammal, r.animals):
                totals[a.name] += a.score
                if a.name not in surest or surest[a.name].score < a.score:
                    surest[a.name] = a
        if not totals:
            continue

        names = set(totals)
        alike = all(a.family in _ALIKE or a.name in _ALSO_ALIKE for a in surest.values())
        if len(names) > 1 and alike and all(len(n) <= 1 for n in named):
            person = any(a.level == HUMAN and a.score >= SURE_PERSON for r in readings for a in r.animals)
            winner = "Domestic Dog" if person and "Domestic Dog" in names else \
                min(totals, key=lambda n: (-totals[n], n))
            for i, r, had in zip(burst, readings, named):
                if had and had != {winner}:
                    others = [a for a in r.animals if a.name not in names]
                    out[i] = _renamed(r, names_in(others + [surest[winner]]), winner, had), ANOTHER
            names = {winner}

        if len(names) != 1:
            continue
        animal = surest[next(iter(names))]
        for i, r, had in zip(burst, readings, named):
            if had:
                continue
            vague = [a for a in r.animals if a.level == GROUP and a.name in (MAMMAL, SQUIRREL)]
            if vague and all(_fits(a, animal) for a in vague):
                rest = [a for a in r.animals if a not in vague]
                out[i] = _renamed(r, rest + [animal], animal.name, {a.name for a in vague}), FILLED
            elif r.status == "review" and r.animal_box:
                out[i] = _renamed(r, [animal], animal.name, set()), FILLED
    return out


def _renamed(reading: Reading, animals: list[Animal], name: str, instead_of: set[str]) -> Reading:
    box = next((reading.boxes[n] for n in sorted(instead_of) if n in reading.boxes), reading.best)
    return replace(reading, animals=animals, status="ok", boxes={**reading.boxes, **({name: box} if box else {})})
