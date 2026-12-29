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


PHOTO, ROOM = (4000, 3000), (900, 600)


def under(view, at):
    part, drawn = view.layout(PHOTO, ROOM)
    return tuple(part[i] + (at[i] - drawn[i]) / drawn[i + 2] * (part[i + 2] - part[i]) for i in (0, 1))


def test_a_photo_opens_whole_and_in_the_middle():
    assert c.View((0.9, 0.1)).layout(PHOTO, ROOM) == ((0, 0, 1, 1), (50, 0, 800, 600))


@pytest.mark.parametrize("at", [(450, 300), (700, 420), (300, 200)])
def test_zooming_keeps_what_is_under_the_pointer(at):
    view = c.View()
    view.zoom_by(3, PHOTO, ROOM, at)
    before = under(view, at)
    view.zoom_by(1.25, PHOTO, ROOM, at)
    assert under(view, at) == pytest.approx(before, abs=0.002)


def test_the_plus_button_heads_for_the_animal():
    view = c.View((0.7, 0.4))
    view.zoom_by(4, PHOTO, ROOM)
    left, top, right, bottom = view.layout(PHOTO, ROOM)[0]
    assert ((left + right) / 2, (top + bottom) / 2) == pytest.approx((0.7, 0.4))


def test_zoom_and_drag_stop_at_the_edges():
    view = c.View()
    view.move((500, 500), PHOTO, ROOM)
    assert view.layout(PHOTO, ROOM)[0] == (0, 0, 1, 1)
    view.zoom_by(1000, PHOTO, ROOM, (0, 0))
    assert view.zoom == c.MOST_ZOOM
    for by in ((99999, 99999), (-99999, -99999)):
        view.move(by, PHOTO, ROOM)
        part = view.layout(PHOTO, ROOM)[0]
        assert min(part) >= 0 and max(part) <= 1.000001
    view.move((90, 0), PHOTO, ROOM)  # and it comes straight back, with no slack to drag through
    assert view.layout(PHOTO, ROOM)[0][2] < 1
    view.zoom_by(0.0001, PHOTO, ROOM, (10, 10))
    assert view.layout(PHOTO, ROOM)[0] == (0, 0, 1, 1)


def test_an_empty_list_says_whether_the_user_already_did_it():
    done, other = rec("Bobcat", fixed=True), rec("Deer")
    assert c.nothing_left([other]).startswith("Nothing needs a look.")
    assert "already checked 1 of these files" in c.nothing_left([done, other])
    assert "already checked 2 of these files" in c.nothing_left([done, done, other])


def test_kept_pictures_stay_within_the_memory_limit():
    from collections import OrderedDict
    from PIL import Image
    cache = OrderedDict((n, Image.new("RGB", (100, 100))) for n in range(5))  # 30,000 bytes each
    c.trim(cache, 90_000)
    assert list(cache) == [2, 3, 4]
    c.trim(cache, 10)
    assert list(cache) == [4]  # the newest always stays


def test_rejects_are_never_listed_or_offered():
    assert c.needs_a_look([rec("Reject", status="reject", score=0.0)]) == []
    assert c.suggestions("", ["Reject", "Red Fox"], []) == ["Red Fox"]


def shot(seconds, *names, camera="cam", **kw):
    from datetime import datetime, timedelta
    return rec(*names, camera=(camera,), taken=datetime(2026, 1, 1) + timedelta(seconds=seconds), **kw)


def test_neighbours_are_the_nearest_photos_of_the_same_camera():
    me = shot(100, "Review")
    far, before, after = shot(39, "Human"), shot(40, "Human"), shot(103, "Red Fox")
    others = [shot(99, "Bobcat", camera="other"), shot(200, "Bobcat"), rec("Bobcat"), far, after, before, me]
    assert c.neighbours(others, c.Tile([me], "")) == (before, after)
    assert c.neighbours([me, far], c.Tile([me], "")) == (None, None)
    assert c.neighbours([rec("Review"), before], c.Tile([rec("Review")], "")) == (None, None)
    assert (c.how_far(before, me), c.how_far(after, me)) == ("60 seconds before", "3 seconds later")


def test_neighbours_leave_out_the_tile_and_copies_of_it():
    a, b, end = shot(1, "Human"), shot(2, "Human"), shot(4, "Red Fox")
    copy = shot(3, "Human")
    copy.key = b.key
    tile = c.Tile([a, b], "")
    assert c.neighbours([a, b, copy, end], tile, 0) == (None, end) == c.neighbours([a, b, copy, end], tile, 1)


def test_neighbours_in_the_same_second_go_by_name():
    first, me, last = shot(5, "Human"), shot(5, "Review"), shot(5, "Red Fox")
    assert c.neighbours([last, me, first], c.Tile([me], "")) == (first, last)
    assert c.how_far(first, me) == "The same second"
