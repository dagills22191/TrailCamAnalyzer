"""Turn raw model output into names. Pure functions: no models, no files."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

SPECIES, GROUP, DOMESTIC, HUMAN, VEHICLE = range(5)  # filing order, most interesting first
BIRD, SQUIRREL, MAMMAL, OTHER = "Bird", "Squirrel", "Mammal", "Other Animal"
REVIEW, BLANK, REJECT, UNMATCHED = "Review", "Blank", "Reject", "Unmatched Videos"
SET_ASIDE = {"blank": BLANK, "review": REVIEW, "reject": REJECT}  # folders for files without a name
BIRD_NAME_MIN = 0.70  # BioCLIP 2 must be at least this sure to name a bird
FAINT_BIRD = 0.60     # when SpeciesNet is less sure than this that there is a bird at all,
FAINT_BIRD_NAME_MIN = 0.85  # the name must be surer, because BioCLIP 2 calls anything a bird
TURKEY = "Wild Turkey"
TURKEY_MIN = 0.60     # SpeciesNet this sure of a turkey beats the bird model
SURE_BIRD = 0.90      # a bird this sure is filed as itself beside a turkey or a person
SURE_PERSON = 0.80    # from here the photo is about the person and their dog
SOLID_BOX = 0.50      # a detector box this sure is worth a look
SEEN_BOX = 0.20       # fainter boxes say nothing about a place
SMALL_BOX = 0.05      # of the picture: it points at something, where a smear fills the frame
NOTHING = 0.50        # the classifier is this sure a box holds nothing
FEATURE_MIN = 0.10    # keep image features from here up, the lowest the slider goes

_POULTRY = {"domestic chicken", "domestic goose", "indian peafowl", "helmeted guineafowl"}
_PETS = {"domestic dog", "domestic cat"}
_NOT_AN_ANSWER = {"", "animal", "unknown", "no cv result"}
# Where a vague result can only be one animal. Checked by hand: working it out from
# SpeciesNet's regional data gives nonsense (every Virginia bat became a Eurasian one).
_WHITETAIL_ONLY = set("AL AR CT DC DE FL GA IA IL IN KY LA MA MD ME MI MN MO MS NC NH NJ NY OH PA RI SC TN VA VT "
                      "WI WV".split())
_VAGUE = {BIRD.lower(), SQUIRREL.lower(), MAMMAL.lower(), OTHER.lower(), REVIEW.lower(), BLANK.lower(),
          REJECT.lower(),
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


@dataclass
class Reading:
    """What one file shows, before bursts and fixes."""
    animals: list[Animal]
    status: str                                 # ok | blank | review
    boxes: dict[str, tuple[int, list]] = field(default_factory=dict)  # name -> (frame, box)
    best: Optional[tuple[int, list]] = None     # the most solid box, named or not
    animal_box: bool = False                    # a solid animal box that nobody could name
    # Every reason for Review: the box, if it is an animal box that holds nothing, or None.
    doubts: list[Optional[list]] = field(default_factory=list)
    sights: list[tuple[list, bool]] = field(default_factory=list)  # each box, and whether it is such a box
    subject: bool = False                       # may hold something worth a look, however blurred


def _is_turkey(crop: dict, minimum: float, combine: Callable) -> bool:
    top = crop["classes"][0]
    if top.split(";")[-1] != TURKEY.lower() or crop["scores"][0] < max(TURKEY_MIN, minimum):
        return False
    # Asked as if certain, SpeciesNet still says no where turkeys do not live.
    return combine([top], [1.0], crop["dets"])[0].split(";")[-1] == TURKEY.lower()


def _holds_nothing(crop: dict) -> bool:
    """An animal box that the classifier calls blank."""
    return bool(crop["dets"]) and crop["dets"][0]["label"] == "animal" and \
        crop["classes"][0].split(";")[-1] == "blank"


def _is_empty(crop: dict) -> bool:
    """A box round a parked truck, a shelter or a stump, in a scene the classifier calls blank."""
    if crop["classes"][0].split(";")[-1] != "blank" or not crop["dets"]:
        return False
    det, blank = crop["dets"][0], crop["scores"][0]
    return det["label"] == "vehicle" and blank >= 0.50 or \
        det["label"] == "human" and det["conf"] < SOLID_BOX and blank >= 0.90


def read(raw: dict, combine: Callable, *, confidence: float, country: Optional[str], region: Optional[str],
         match_bird: Optional[Callable] = None, bird_names: Optional[dict[str, str]] = None) -> Reading:
    """Raw output for one file -> what it shows.

    combine(classes, scores, dets) applies SpeciesNet's own rules and returns (label, score).
    match_bird(feature) returns (name, score); None turns bird naming off.
    """
    best: dict[str, Animal] = {}
    boxes: dict[str, tuple[int, list]] = {}
    solid, solid_conf, animal_box = None, 0.0, False
    maybe_animal = False  # a box the classifier gave an animal's name, however faint
    pointed = False       # a small box: the scene can be made out, and something stands in it
    doubts: list[Optional[list]] = [None] if raw.get("error") else []
    sights: list[tuple[list, bool]] = []
    for f, frame in enumerate(raw["frames"]):
        main = True  # until a box that is not empty has been seen
        for crop in frame["crops"]:
            if not crop["classes"]:
                doubts.append(None)
                main = False
                continue
            det = crop["dets"][0] if crop["dets"] else None
            box = det.get("bbox") if det else None
            if box and det["conf"] > solid_conf:
                solid, solid_conf = (f, box), det["conf"]
            if box and det["conf"] >= SEEN_BOX:
                sights.append((box, _holds_nothing(crop)))
                pointed |= box[2] * box[3] < SMALL_BOX
            maybe_animal |= crop["classes"][0].split(";")[-1] not in ("blank", "human", "vehicle")
            label, score = combine(crop["classes"], crop["scores"], crop["dets"])
            animal = animal_from_label(label, score, country, region, bird_names or {})
            if wants_bird_name(crop, confidence):
                if _is_turkey(crop, confidence, combine):
                    animal = Animal(TURKEY, crop["scores"][0], SPECIES, "aves", "phasianidae")
                else:
                    named = match_bird(crop["feat"]) if match_bird and crop.get("feat") else ("", 0.0)
                    if named[1] >= (BIRD_NAME_MIN if bird_score(crop) >= FAINT_BIRD else FAINT_BIRD_NAME_MIN):
                        animal = Animal(named[0], named[1], SPECIES, "aves")
                    elif not (animal and animal.cls == "aves" and animal.level == SPECIES and score >= confidence):
                        animal = Animal(BIRD, bird_score(crop), GROUP, "aves")
            if animal and animal.score >= confidence:
                if animal.name not in best or best[animal.name].score < animal.score:
                    best[animal.name] = animal
                    if box:
                        boxes[animal.name] = (f, box)
            elif _is_empty(crop):
                continue
            elif label.split(";")[-1] != "blank":
                # Weak extra boxes are usually leaves; only a frame's main box or a solid one counts.
                firm = det is not None and det["conf"] >= SOLID_BOX
                if main or firm:
                    doubts.append(box if box and _holds_nothing(crop) and crop["scores"][0] >= NOTHING else None)
                animal_box |= firm and det["label"] == "animal" and crop["classes"][0].split(";")[-1] != "blank"
            main = False
    if TURKEY in best:  # a flock is one kind of bird; the odd one out is a turkey seen badly
        best = {n: a for n, a in best.items() if n == TURKEY or a.cls != "aves" or a.score >= SURE_BIRD}
    if best:
        return Reading(list(best.values()), "ok", boxes, solid, animal_box, sights=sights)
    if doubts and maybe_animal and None not in doubts:
        doubts.append(None)
    return Reading([], "review" if doubts else "blank", boxes, solid, animal_box, doubts, sights,
                   subject=maybe_animal or pointed)


def interpret(raw: dict, combine: Callable, **settings) -> tuple[list[Animal], str]:
    """The animals in one file, and "ok", "blank" or "review"."""
    reading = read(raw, combine, **settings)
    return reading.animals, reading.status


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


def _with_person(a: Animal) -> int:
    """Filing order in a photo of a person: a "wild animal" beside someone is nearly always their dog."""
    if a.cls == "aves" and a.level == SPECIES and a.score >= SURE_BIRD:
        return 0
    if a.name == "Domestic Dog":
        return 1
    return {HUMAN: 2, SPECIES: 3, DOMESTIC: 3, GROUP: 4, VEHICLE: 5}[a.level]


def order_names(animals: list[Animal], counts: dict[str, int], previous: Optional[list[str]] = None) -> list[str]:
    """Names with the one to file under first: wildlife before pets before people, then the rarest.

    With a clearly visible person, only a sure bird comes before the dog and the person.
    """
    person = any(a.level == HUMAN and a.score >= SURE_PERSON for a in animals)
    names = [a.name for a in sorted(animals, key=lambda a: (_with_person(a) if person else a.level,
                                                            counts.get(a.name, 0), -a.score, a.name))]
    return list(previous) if previous and set(previous) == set(names) else names


def file_label(names: list[str]) -> str:
    return " + ".join(names[:3])
