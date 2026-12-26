"""Turn raw model output into names. Pure functions: no models, no files."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

SPECIES, GROUP, DOMESTIC, HUMAN, VEHICLE = range(5)  # filing order, most interesting first
BIRD, SQUIRREL, MAMMAL, OTHER = "Bird", "Squirrel", "Mammal", "Other Animal"
REVIEW, BLANK, UNMATCHED = "Review", "Blank", "Unmatched Videos"
BIRD_NAME_MIN = 0.70  # BioCLIP 2 must be at least this sure to name a bird
FEATURE_MIN = 0.10    # keep image features from here up, the lowest the slider goes

_POULTRY = {"domestic chicken", "domestic goose", "indian peafowl", "helmeted guineafowl"}
_PETS = {"domestic dog", "domestic cat"}
_NOT_AN_ANSWER = {"", "animal", "unknown", "no cv result"}
# Where a vague result can only be one animal. Checked by hand: working it out from
# SpeciesNet's regional data gives nonsense (every Virginia bat became a Eurasian one).
_WHITETAIL_ONLY = set("AL AR CT DC DE FL GA IA IL IN KY LA MA MD ME MI MN MO MS NC NH NJ NY OH PA RI SC TN VA VT "
                      "WI WV".split())
_VAGUE = {BIRD.lower(), SQUIRREL.lower(), MAMMAL.lower(), OTHER.lower(), REVIEW.lower(), BLANK.lower(),
          UNMATCHED.lower(), "animal", "unknown", "carnivorous mammal", "amphibian",
          "arachnids", "bandicoot", "bat", "butterflies and moths", "caiman", "falcon", "frogs", "gastropods", "insect",
          "lizards and snakes", "malacostracan", "millipede", "owl", "primate", "reptile", "rodent", "small mammal",
          "spider", "treeshrew", "true frogs"}


@dataclass(frozen=True)
class Animal:
    name: str
    score: float
    level: int
    cls: str = ""
    family: str = ""


def tidy(name: str) -> str:
    """A safe folder name in title case, without "Cooper'S"."""
    name = re.sub(r'[<>:"/\\|?*]', "_", name).strip()
    return re.sub(r"(['’])S\b", r"\1s", name.title())


def is_vague(name: str) -> bool:
    """True for folders that are not a real answer: plain groups, Review, and old Latin groups."""
    n = name.strip().lower()
    return n in _VAGUE or n.endswith((" species", " genus", " family", " order", " class", " suborder", " subfamily"))


def animal_from_label(label: str, score: float, country: Optional[str], region: Optional[str],
                      bird_names: dict[str, str]) -> Optional[Animal]:
    """SpeciesNet label -> Animal, or None when it does not say what the animal is."""
    parts = (label.split(";") + [""] * 7)[:7] if ";" in label else [""] * 6 + [label]
    cls, family, genus, species, common = parts[1], parts[3], parts[4], parts[5], parts[6].strip().lower()
    if common in _NOT_AN_ANSWER or common == "blank":
        return None
    if common in ("human", "person"):
        return Animal("Human", score, HUMAN, cls, family)
    if common == "vehicle":
        return Animal("Vehicle", score, VEHICLE)
    latin = f"{genus} {species}".strip().lower()
    if species and common != latin:
        pet = common.startswith("domestic ") or common in _PETS or common in _POULTRY
        name = tidy(common) if pet else bird_names.get(latin) or tidy(common)
        return Animal(name, score, DOMESTIC if pet else SPECIES, cls, family)
    if genus == "odocoileus" and country == "USA" and region in _WHITETAIL_ONLY:
        return Animal("White-Tailed Deer", score, SPECIES, cls, family)
    if cls == "aves":
        return Animal(BIRD, score, GROUP, cls)
    if family == "sciuridae":
        return Animal(SQUIRREL, score, GROUP, cls, family)
    if cls == "mammalia" or not cls and common.endswith("mammal"):
        return Animal(MAMMAL, score, GROUP, "mammalia")
    return Animal(OTHER, score, GROUP, cls)


def bird_score(crop: dict) -> float:
    return sum(s for c, s in zip(crop["classes"], crop["scores"]) if c.split(";")[1:2] == ["aves"])


def wants_bird_name(crop: dict, minimum: float) -> bool:
    """Is this crop a wild bird, going by SpeciesNet? Only these may reach BioCLIP 2."""
    if not crop["classes"]:
        return False
    birds = bird_score(crop)
    others = max((s for c, s in zip(crop["classes"], crop["scores"]) if c.split(";")[1:2] != ["aves"]), default=0.0)
    det = crop["dets"][0] if crop["dets"] else None
    person_or_vehicle = det and det["label"] != "animal" and det["conf"] > 0.7
    poultry = crop["classes"][0].split(";")[-1] in _POULTRY
    return birds >= minimum and birds > others and not poultry and not person_or_vehicle


def missing_features(raw: dict) -> list[tuple[int, int]]:
    """(frame, crop) positions of likely birds the bird model has not seen yet."""
    return [(f, c) for f, frame in enumerate(raw["frames"]) for c, crop in enumerate(frame["crops"])
            if crop.get("feat") is None and wants_bird_name(crop, FEATURE_MIN)]


def interpret(raw: dict, combine: Callable, *, confidence: float, country: Optional[str], region: Optional[str],
              match_bird: Optional[Callable] = None,
              bird_names: Optional[dict[str, str]] = None) -> tuple[list[Animal], str]:
    """Raw output for one file -> (animals, "ok" | "blank" | "review").

    combine(classes, scores, dets) applies SpeciesNet's own rules and returns (label, score).
    match_bird(feature) returns (name, score); None turns bird naming off.
    """
    best: dict[str, Animal] = {}
    unsure = bool(raw.get("error"))
    for frame in raw["frames"]:
        for n, crop in enumerate(frame["crops"]):
            if not crop["classes"]:
                unsure = True
                continue
            label, score = combine(crop["classes"], crop["scores"], crop["dets"])
            animal = animal_from_label(label, score, country, region, bird_names or {})
            if wants_bird_name(crop, confidence):
                named = match_bird(crop["feat"]) if match_bird and crop.get("feat") else ("", 0.0)
                if named[1] >= BIRD_NAME_MIN:
                    animal = Animal(named[0], named[1], SPECIES, "aves")
                elif not (animal and animal.cls == "aves" and animal.level == SPECIES and score >= confidence):
                    animal = Animal(BIRD, bird_score(crop), GROUP, "aves")
            if animal and animal.score >= confidence:
                if animal.name not in best or best[animal.name].score < animal.score:
                    best[animal.name] = animal
            elif label.split(";")[-1] != "blank":
                # Weak extra boxes are usually leaves; only a file's main box or a solid one counts.
                unsure |= n == 0 or bool(crop["dets"]) and crop["dets"][0]["conf"] >= 0.5
    if best:
        return list(best.values()), "ok"
    return [], "review" if unsure else "blank"


def names_in(animals: list[Animal]) -> list[Animal]:
    """Drop a plain group when a real animal it covers is there too."""
    def covered(a: Animal) -> bool:
        if a.level != GROUP:
            return False
        real = [b for b in animals if b.level in (SPECIES, DOMESTIC)]
        if a.name == SQUIRREL:
            return any(b.family == "sciuridae" for b in real)
        if a.name == MAMMAL:
            return any(b.cls == "mammalia" for b in animals if b is not a and b.level != HUMAN)
        return any(b.cls == a.cls for b in real)
    return [a for a in animals if not covered(a)]


def order_names(animals: list[Animal], counts: dict[str, int], previous: Optional[list[str]] = None) -> list[str]:
    """Names with the one to file under first: wildlife before pets before people, then the rarest."""
    names = [a.name for a in sorted(animals, key=lambda a: (a.level, counts.get(a.name, 0), -a.score, a.name))]
    return list(previous) if previous and set(previous) == set(names) else names


def file_label(names: list[str]) -> str:
    return " + ".join(names[:3])
