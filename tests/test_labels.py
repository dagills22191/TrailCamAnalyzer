import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_labels as t

BIRDS = {"cyanocitta cristata": "Blue Jay", "corvus corax": "Common Raven"}
JAY = "u;aves;passeriformes;corvidae;cyanocitta;cristata;blue jay"
AVES = "u;aves;;;;;bird"
GRAY = "u;mammalia;rodentia;sciuridae;sciurus;carolinensis;eastern gray squirrel"
BLANK = "u;;;;;;blank"


def name(label, country="USA", region="VA"):
    a = t.animal_from_label(label, 0.9, country, region, BIRDS)
    return a and a.name


@pytest.mark.parametrize("label,expected", [
    ("u;mammalia;artiodactyla;cervidae;odocoileus;;odocoileus species", "White-Tailed Deer"),
    ("u;mammalia;artiodactyla;cervidae;;;cervidae family", "Mammal"),
    ("u;mammalia;rodentia;sciuridae;sciurus;;sciurus species", "Squirrel"),
    ("u;mammalia;rodentia;sciuridae;;;sciuridae family", "Squirrel"),
    ("u;mammalia;chiroptera;vespertilionidae;;;vespertilionidae family", "Mammal"),
    ("u;aves;passeriformes;corvidae;corvus;;corvus species", "Bird"),
    ("u;reptilia;;;;;reptile", "Other Animal"),
    ("u;aves;passeriformes;corvidae;corvus;corax;northern raven", "Common Raven"),
    ("u;mammalia;carnivora;canidae;canis;familiaris;domestic dog", "Domestic Dog"),
    ("u;aves;accipitriformes;accipitridae;x;y;cooper's hawk", "Cooper's Hawk"),
    ("u;;;;;;animal", None), ("u;;;;;;blank", None), ("unknown", None),
])
def test_label_to_name(label, expected):
    assert name(label) == expected


def test_deer_is_only_narrowed_where_whitetails_are_the_only_kind():
    deer = "u;mammalia;artiodactyla;cervidae;odocoileus;;odocoileus species"
    assert name(deer, region="CO") == "Mammal"
    assert name(deer, region=None) == "Mammal"
    assert name(deer, country="CAN", region=None) == "Mammal"


def test_old_latin_folders_are_vague_and_species_are_not():
    for old in ("Odocoileus Species", "Sciuridae Family", "Carnivorous Mammal", "Bird", "Review", "Unmatched Videos"):
        assert t.is_vague(old)
    for real in ("Blue Jay", "Domestic Dog", "Human", "Vehicle", "White-Tailed Deer"):
        assert not t.is_vague(real)


def crop(*pairs, det="animal", conf=0.9, feat=None):
    return {"classes": [c for c, _ in pairs], "scores": [s for _, s in pairs],
            "dets": [{"label": det, "conf": conf}] if det else [], "feat": feat}


def run(*crops, match=None, confidence=0.4, error=None):
    raw = {"v": 1, "error": error, "frames": [{"crops": list(crops)}]}
    animals, status = t.interpret(raw, lambda classes, scores, dets: (classes[0], scores[0]), confidence=confidence,
                                  country="USA", region="VA", match_bird=match, bird_names=BIRDS)
    return {a.name: round(a.score, 2) for a in animals}, status


def test_sure_bird_is_named_and_unsure_bird_stays_bird():
    c = crop((AVES, 0.6), feat="x")
    assert run(c, match=lambda f: ("Tufted Titmouse", 0.70)) == ({"Tufted Titmouse": 0.70}, "ok")
    assert run(c, match=lambda f: ("Tufted Titmouse", 0.69)) == ({"Bird": 0.6}, "ok")
    assert run(c, match=None) == ({"Bird": 0.6}, "ok")


def test_speciesnet_species_kept_when_bird_model_is_unsure():
    assert run(crop((JAY, 0.8), feat="x"), match=lambda f: ("Pine Siskin", 0.3))[0] == {"Blue Jay": 0.8}


def test_bird_model_is_never_asked_about_anything_else():
    def never(_):
        raise AssertionError("asked")
    run(crop((GRAY, 0.9), (AVES, 0.05), feat="x"), match=never)
    run(crop((BLANK, 0.9), feat="x"), match=never)
    run(crop(("u;;;;;;human", 0.5), (AVES, 0.4), feat="x"), match=never)
    run(crop(("u;aves;galliformes;phasianidae;gallus;gallus domesticus;domestic chicken", 0.9), feat="x"), match=never)


def test_every_animal_in_a_photo_is_reported():
    names, status = run(crop((GRAY, 0.9)), crop((AVES, 0.9), feat="x"), match=lambda f: ("Blue Jay", 0.99))
    assert set(names) == {"Eastern Gray Squirrel", "Blue Jay"} and status == "ok"


def test_blank_and_review():
    assert run(crop((BLANK, 0.9), det=None)) == ({}, "blank")
    assert run(crop((GRAY, 0.2))) == ({}, "review")
    assert run(crop(("u;;;;;;animal", 0.9))) == ({}, "review")
    assert run(error="cannot open") == ({}, "review")
    # a faint extra box does not turn a blank into a review
    assert run(crop((BLANK, 0.9), conf=0.3), crop((GRAY, 0.1), conf=0.25)) == ({}, "blank")


def A(name, level=t.SPECIES, score=0.9, cls="", family=""):
    return t.Animal(name, score, level, cls, family)


def test_group_is_dropped_beside_a_species_it_covers():
    jay, bird = A("Blue Jay", cls="aves"), A("Bird", t.GROUP, cls="aves")
    gray = A("Eastern Gray Squirrel", cls="mammalia", family="sciuridae")
    squirrel = A("Squirrel", t.GROUP, cls="mammalia", family="sciuridae")
    mammal, human = A("Mammal", t.GROUP, cls="mammalia"), A("Human", t.HUMAN, cls="mammalia")
    assert t.names_in([jay, bird]) == [jay]
    assert t.names_in([gray, squirrel, mammal]) == [gray]
    assert t.names_in([squirrel, mammal]) == [squirrel]
    assert t.names_in([bird, gray]) == [bird, gray]
    assert t.names_in([human, mammal]) == [human, mammal]


def test_order_rare_first_then_surer_then_wildlife_before_people():
    jay, finch = A("Blue Jay"), A("House Finch", score=0.99)
    assert t.order_names([finch, jay], {"House Finch": 50, "Blue Jay": 2}) == ["Blue Jay", "House Finch"]
    assert t.order_names([jay, finch], {"House Finch": 2, "Blue Jay": 2}) == ["House Finch", "Blue Jay"]
    crowd = [A("Vehicle", t.VEHICLE), A("Human", t.HUMAN, 0.7), A("Domestic Dog", t.DOMESTIC), A("Bird", t.GROUP), jay]
    assert t.order_names(crowd, {"Blue Jay": 99}) == ["Blue Jay", "Bird", "Domestic Dog", "Human", "Vehicle"]


def test_order_is_kept_once_filed():
    animals, counts = [A("House Finch"), A("Blue Jay")], {"House Finch": 1, "Blue Jay": 9}
    assert t.order_names(animals, counts, ["Blue Jay", "House Finch"]) == ["Blue Jay", "House Finch"]
    assert t.order_names(animals, counts, ["Blue Jay"]) == ["House Finch", "Blue Jay"]


def test_filename_lists_three_at_most():
    assert t.file_label(["A", "B", "C", "D"]) == "A + B + C"


TURKEY = "u;aves;galliformes;phasianidae;meleagris;gallopavo;wild turkey"


def test_a_sure_turkey_beats_the_bird_model():
    owl = lambda f: ("Barred Owl", 0.95)
    assert run(crop((TURKEY, 0.60), feat="x"), match=owl)[0] == {"Wild Turkey": 0.60}
    assert run(crop((TURKEY, 0.59), feat="x"), match=owl)[0] == {"Barred Owl": 0.95}
    assert run(crop((TURKEY, 0.65), feat="x"), match=owl, confidence=0.7)[0] == {}


def test_no_turkeys_where_they_do_not_live():
    raw = {"error": None, "frames": [{"crops": [crop((TURKEY, 0.9), feat="x")]}]}
    animals, _ = t.interpret(raw, lambda c, s, d: (AVES, s[0]), confidence=0.4, country="GBR", region=None,
                             match_bird=lambda f: ("Common Pheasant", 0.9), bird_names=BIRDS)
    assert [a.name for a in animals] == ["Common Pheasant"]


def test_a_doubtful_second_bird_beside_a_turkey_is_dropped():
    for score, names in ((0.89, {"Wild Turkey"}), (0.90, {"Wild Turkey", "Barred Owl"})):
        got = run(crop((TURKEY, 0.9), feat="x"), crop((AVES, 0.9), feat="y"), crop((GRAY, 0.9)),
                  match=lambda f: ("Barred Owl", score))[0]
        assert set(got) == names | {"Eastern Gray Squirrel"}


VEHICLE = "u;;;;;;vehicle"


def scene(*crops):
    """Status when SpeciesNet goes by the detector: a box nobody named, in a scene called blank."""
    raw = {"error": None, "frames": [{"crops": list(crops)}]}
    return t.interpret(raw, lambda c, s, d: ("u;;;;;;" + d[0]["label"], 0.1), confidence=0.4,
                       country="USA", region="VA")[1]


@pytest.mark.parametrize("det,conf,blank,status", [
    ("vehicle", 0.3, 0.50, "blank"), ("vehicle", 0.9, 0.50, "blank"), ("vehicle", 0.3, 0.49, "review"),
    ("human", 0.49, 0.90, "blank"), ("human", 0.49, 0.89, "review"), ("human", 0.50, 0.99, "review"),
    ("animal", 0.3, 0.99, "review"),
])
def test_empty_scenes(det, conf, blank, status):
    assert scene(crop((BLANK, blank), det=det, conf=conf)) == status


def test_the_box_after_an_empty_one_is_the_main_box():
    empty, faint = crop((BLANK, 0.9), det="vehicle"), crop((GRAY, 0.2), conf=0.3)
    assert scene(empty, faint) == "review"
    assert scene(empty, empty) == "blank"


def test_with_a_person_the_dog_or_the_person_is_filed_first():
    person, dog = A("Human", t.HUMAN, 0.80), A("Domestic Dog", t.DOMESTIC, 0.5)
    boar, cow = A("Wild Boar", score=0.95), A("Domestic Cattle", t.DOMESTIC, 0.95)
    group, truck = A("Mammal", t.GROUP), A("Vehicle", t.VEHICLE)
    assert t.order_names([boar, truck, group, person, dog], {}) == \
        ["Domestic Dog", "Human", "Wild Boar", "Mammal", "Vehicle"]
    assert t.order_names([cow, person], {}) == ["Human", "Domestic Cattle"]
    assert t.order_names([boar, A("Human", t.HUMAN, 0.79)], {}) == ["Wild Boar", "Human"]


def test_a_sure_bird_keeps_its_folder_beside_a_person():
    person = A("Human", t.HUMAN)
    assert t.order_names([person, A("Blue Jay", score=0.90, cls="aves")], {}) == ["Blue Jay", "Human"]
    assert t.order_names([person, A("Blue Jay", score=0.89, cls="aves")], {}) == ["Human", "Blue Jay"]


def test_a_reading_says_where_each_animal_is():
    c = crop((GRAY, 0.9))
    c["dets"][0]["bbox"] = [0.1, 0.2, 0.3, 0.4]
    raw = {"error": None, "frames": [{"crops": []}, {"crops": [c]}]}
    r = t.read(raw, lambda c, s, d: (c[0], s[0]), confidence=0.4, country="USA", region="VA")
    assert r.boxes == {"Eastern Gray Squirrel": (1, [0.1, 0.2, 0.3, 0.4])} and r.best == (1, [0.1, 0.2, 0.3, 0.4])


@pytest.mark.parametrize("birds,named,expected", [
    (0.60, 0.70, "Blue Jay"), (0.59, 0.70, "Bird"), (0.59, 0.84, "Bird"), (0.59, 0.85, "Blue Jay"), (0.60, 0.69, "Bird")])
def test_a_faint_bird_needs_a_surer_name(birds, named, expected):
    assert list(run(crop((AVES, birds), feat="x"), match=lambda f: ("Blue Jay", named))[0]) == [expected]


def reading(*crops, error=None):
    def combine(classes, scores, dets):  # like the real one, which does not call a boxed animal blank
        return ("u;;;;;;animal", scores[0]) if dets and classes[0] == BLANK else (classes[0], scores[0])
    return t.read({"error": error, "frames": [{"crops": list(crops)}]}, combine, confidence=0.4, country="USA",
                  region="VA", bird_names=BIRDS)


def boxed(c, box):
    c["dets"][0]["bbox"] = box
    return c


def test_review_keeps_every_reason():
    here, there = [0.1, 0.1, 0.2, 0.2], [0.6, 0.6, 0.2, 0.2]
    r = reading(boxed(crop((BLANK, 0.9)), here), boxed(crop((BLANK, 0.8), conf=0.6), there))
    assert r.status == "review" and r.doubts == [here, there] and r.sights == [(here, True), (there, True)]
    assert reading(boxed(crop((BLANK, 0.49)), here)).doubts == [None]           # not sure it is empty
    assert reading(boxed(crop((GRAY, 0.3)), here)).doubts == [None]             # may be an animal
    assert reading(boxed(crop((BLANK, 0.9), det="human"), here)).doubts == [None]
    assert reading(boxed(crop((BLANK, 0.9)), here), error="bad").doubts == [None, here]
    assert reading(boxed(crop((GRAY, 0.9)), here)).doubts == []
    faint = reading(boxed(crop((BLANK, 0.9), conf=0.19), here))
    assert faint.doubts == [here] and faint.sights == []


def test_a_faint_box_that_may_be_an_animal_keeps_the_photo_from_being_scenery():
    stump = boxed(crop((BLANK, 0.9)), [0.1, 0.1, 0.2, 0.2])
    assert reading(stump, boxed(crop((GRAY, 0.38), conf=0.3), [0.6, 0.6, 0.2, 0.2])).doubts[-1] is None
    assert reading(crop((BLANK, 0.9), det=None), boxed(crop((GRAY, 0.38), conf=0.3), [0, 0, 1, 1])).status == "blank"


def test_a_blurred_photo_may_still_have_a_subject():
    whole, small = [0, 0, 1, 0.9], [0.37, 0.42, 0.05, 0.07]
    assert not reading(boxed(crop((BLANK, 0.6), conf=0.3), whole)).subject
    assert reading(boxed(crop((BLANK, 0.6), conf=0.3), small)).subject          # a deer in the fog
    assert reading(boxed(crop((GRAY, 0.25), conf=0.9), whole)).subject          # fur against the lens
    assert not reading(boxed(crop((BLANK, 0.6), conf=0.3), whole), boxed(crop((BLANK, 0.6), conf=0.19), small)).subject


def test_reject_is_not_a_species():
    assert t.is_vague("Reject") and t.SET_ASIDE["reject"] == t.REJECT
