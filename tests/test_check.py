"""What the Check tab lists, and in what order. No window needed."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_check as c
from tc_fixes import Record

N = iter(range(10_000))


def rec(*names, score=0.9, status="ok", **kw):
    n = next(N)
    suggested = kw.pop("suggested", list(names))
    return Record(key=str(n), source=Path(f"{n:05}.jpg"), when=f"20260101_{n // 3600:02}{n // 60 % 60:02}{n % 60:02}",
                  root=Path("out"), subfolders=True, names=list(names), suggested=suggested, status=status,
                  score=score, **kw)


def test_order_and_limits():
    deer = [rec("White-Tailed Deer") for _ in range(6)]
    unsure = rec("White-Tailed Deer", score=0.59)
    review, blank = rec("Review", score=0.0), rec("Blank", score=0.0)
    foxes = [rec("Red Fox") for _ in range(5)]
    owl, renamed = rec("Barred Owl"), rec("White-Tailed Deer", renamed=True)
    got = c.needs_a_look([review, blank, unsure, *foxes, owl, *deer, renamed, rec("White-Tailed Deer", score=0.60)])
    assert [r for r, _ in got] == [renamed, owl, *foxes, unsure, review]
    assert got[1][1] == "only 1 file" and got[2][1] == "only 5 files"


def test_answered_files_are_gone_but_still_count():
    foxes = [rec("Red Fox", fixed=n == 0) for n in range(6)]
    assert c.needs_a_look(foxes) == []
    assert len(c.needs_a_look(foxes[:5])) == 4


def test_a_file_left_in_the_users_own_folder_is_not_called_unsure():
    mine = [rec("Favourites", suggested=["Red Fox"], score=0.0) for _ in range(6)]
    assert c.needs_a_look(mine) == []


def test_a_burst_is_one_tile_unless_its_name_came_from_the_burst():
    a, b = rec("Red Fox", burst=1), rec("Red Fox", burst=1)
    other, single = rec("Red Fox", burst=2), rec("Red Fox")
    renamed = [rec("Red Fox", burst=1, renamed=True), rec("Red Fox", burst=1, renamed=True)]
    tiles = c.fold((r, "") for r in (a, other, b, single, *renamed))
    assert [t.records for t in tiles] == [[a, b], [other], [single], [renamed[0]], [renamed[1]]]
    assert len(c.fold((r, "") for r in (rec("Red Fox", burst=1), rec("Red Fox", "Human", burst=1)))) == 2


def test_showing_one_folder():
    late, early = rec("Blank"), rec("Blank", fixed=True)
    late.when, early.when = "20260102_000000", "20260101_000000"
    assert [t.first for t in c.tiles_for([late, early, rec("Red Fox")], "Blank")] == [early, late]


def test_caption_shows_where_the_file_is_and_what_the_rules_say():
    r = rec("Ring-Necked Pheasant", "Wild Turkey", suggested=["Wild Turkey"], score=0.7)
    assert c.caption(c.Tile([r], "only 1 file")) == ("Ring-Necked Pheasant + Wild Turkey  70%",
                                                    "now looks like Wild Turkey")
    assert c.caption(c.Tile([rec("Review"), rec("Review")], "not sure")) == ("Review", "2 photos · not sure")


def test_suggestions():
    used, known = ["Blue Jay", "Neighbor's Cat"], ["Blue Grosbeak", "Eastern Bluebird", "Blue Jay", "Blank", "Red Fox",
                                                    "White-Tailed Deer"]
    assert c.suggestions("", used, known) == used
    assert c.suggestions("blue", used, known) == ["Blue Jay", "Blue Grosbeak", "Eastern Bluebird"]
    assert c.suggestions("tailed d", used, known) == ["White-Tailed Deer"]
    assert c.suggestions("cat", ["Domestic Cattle"], ["Gray Catbird", "Domestic Cat", "Bobcat"]) == \
        ["Domestic Cat", "Domestic Cattle", "Gray Catbird", "Bobcat"]
    assert c.suggestions("cat", used, known) == ["Neighbor's Cat"] and c.suggestions("blank", used, known) == []


@pytest.mark.parametrize("box", [None, [0, 0, 0.01, 0.01], [0.9, 0.9, 0.1, 0.1], [0, 0, 1, 1], [0.4, 0, 0.05, 1]])
def test_the_picture_stays_inside_the_photo_and_holds_the_animal(box):
    left, top, right, bottom = c.crop_area(1920, 1080, box, 1.5)
    assert 0 <= left < right <= 1920 and 0 <= top < bottom <= 1080
    if box:
        assert left <= box[0] * 1920 + 1 and right >= (box[0] + box[2]) * 1920 - 1
