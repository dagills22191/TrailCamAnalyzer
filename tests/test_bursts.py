import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_labels as t
from tc_bursts import ANOTHER, FILLED, Shot, agree, group

T0 = datetime(2026, 6, 1, 8)
FAMILY = {"Bobcat": "felidae", "Domestic Cat": "felidae", "Domestic Dog": "canidae", "Red Fox": "canidae",
          "Wild Boar": "suidae", "Domestic Cattle": "bovidae", "White-Tailed Deer": "cervidae",
          "Eastern Gray Squirrel": "sciuridae", "Squirrel": "sciuridae"}


def animal(name, score=0.9):
    level = t.GROUP if name in ("Mammal", "Squirrel", "Bird") else t.HUMAN if name == "Human" else \
        t.DOMESTIC if name.startswith("Domestic") else t.SPECIES
    cls = "aves" if name in ("Bird", "Blue Jay", "House Finch") else "mammalia"
    return t.Animal(name, score, level, cls, FAMILY.get(name, ""))


def shot(at, *animals, status=None, box=False, camera="A"):
    animals = [animal(a) if isinstance(a, str) else animal(*a) for a in animals]
    when = None if at is None else T0 + timedelta(seconds=at)
    return Shot(camera, when, t.Reading(animals, status or ("ok" if animals else "review"), animal_box=box))


def names(*shots):
    return [([a.name for a in r.animals] or r.status, how) for r, how in agree(list(shots))]


def test_gaps_and_the_longest_burst():
    def at(*seconds):
        return group([shot(s, "Bobcat") for s in seconds])
    assert at(0, 5, 10) == [[0, 1, 2]]
    assert at(0, 6) == []
    assert at(0, 5, 10, 15, 20) == [[0, 1, 2, 3]]
    assert at(10, 0, 5) == [[1, 2, 0]]


def test_cameras_and_untimed_photos_are_kept_apart():
    assert group([shot(0, "Bobcat"), shot(1, "Bobcat", camera="B"), shot(None, "Bobcat"), shot(None, "Bobcat")]) == []


def test_lookalikes_take_the_higher_total():
    got = names(shot(0, ("Bobcat", 0.6)), shot(1, ("Domestic Cat", 0.9)), shot(2, ("Bobcat", 0.6)))
    assert got == [(["Bobcat"], ""), (["Bobcat"], ANOTHER), (["Bobcat"], "")]


def test_the_dog_wins_when_a_person_is_there():
    got = names(shot(0, ("Wild Boar", 0.99)), shot(1, ("Domestic Dog", 0.5), ("Human", 0.80)))
    assert got[0] == (["Domestic Dog"], ANOTHER)
    got = names(shot(0, ("Wild Boar", 0.99)), shot(1, ("Domestic Dog", 0.5), ("Human", 0.79)))
    assert got[0] == (["Wild Boar"], "")


@pytest.mark.parametrize("a,b", [("Red Fox", "White-Tailed Deer"), ("Eastern Gray Squirrel", "Red Fox")])
def test_animals_that_do_not_look_alike_never_rename_each_other(a, b):
    assert names(shot(0, (a, 0.5)), shot(1, b), shot(2, b)) == [([a], ""), ([b], ""), ([b], "")]


def test_two_mammals_in_one_photo_are_really_two():
    got = names(shot(0, "Red Fox", "Domestic Dog"), shot(1, "Red Fox"))
    assert got == [(["Red Fox", "Domestic Dog"], ""), (["Red Fox"], "")]


def test_birds_and_people_are_never_changed():
    for pair in (("Blue Jay", "House Finch"), ("Blue Jay", "Bird"), ("Human", "Red Fox")):
        assert names(*(shot(i, n) for i, n in enumerate(pair))) == [([n], "") for n in pair]


def test_a_vague_photo_takes_the_only_name():
    assert names(shot(0, "Mammal", "Human"), shot(1, "Red Fox"))[0] == (["Human", "Red Fox"], FILLED)
    assert names(shot(0, "Squirrel"), shot(1, "Eastern Gray Squirrel"))[0] == (["Eastern Gray Squirrel"], FILLED)
    assert names(shot(0, "Squirrel"), shot(1, "Red Fox"))[0] == (["Squirrel"], "")
    assert names(shot(0, "Mammal"), shot(1, "Red Fox"), shot(2, "White-Tailed Deer"))[0] == (["Mammal"], "")
    assert names(shot(0, "Mammal"), shot(1, "Mammal"))[0] == (["Mammal"], "")


def test_review_needs_an_animal_box_and_blank_stays():
    fox = shot(1, "Red Fox")
    assert names(shot(0, box=True), fox)[0] == (["Red Fox"], FILLED)
    assert names(shot(0, box=False), fox)[0] == ("review", "")
    assert names(shot(0, status="blank", box=True), fox)[0] == ("blank", "")


def test_the_renamed_animal_keeps_its_box():
    a, b = shot(0, ("Domestic Cat", 0.5)), shot(1, "Bobcat")
    a.reading.boxes["Domestic Cat"] = (0, [1, 2, 3, 4])
    renamed = agree([a, b])[0][0]
    assert renamed.boxes["Bobcat"] == (0, [1, 2, 3, 4]) and a.reading.animals[0].name == "Domestic Cat"
