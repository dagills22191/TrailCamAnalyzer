"""A stump is scenery, a perch and a bedded deer are not."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_scenery as s
from tc_labels import Reading

SPOT = [0.40, 0.50, 0.10, 0.10]
AWAY = [0.05, 0.05, 0.10, 0.10]
START = datetime(2026, 1, 1, 12)


def seen(n, box=SPOT, *, still=True, doubts="same", status="review", when="day", folder="Cam1", key=None):
    """One file with one box. Numbered files are a day apart."""
    return s.Seen(folder, key or str(n), START + timedelta(days=n) if when == "day" else when,
                  Reading([], status, doubts=[box] if doubts == "same" else doubts, sights=[(box, still)]))


def scenery(files):
    return {i for i, verdict in s.find(files).items() if verdict > 0}


def test_a_stump_is_scenery_in_every_photo():
    assert scenery([seen(n) for n in range(6)]) == set(range(6))


def test_five_other_files_are_needed():
    assert scenery([seen(n) for n in range(5)]) == set()


def test_copies_of_one_photo_count_once():
    assert scenery([seen(0)] + [seen(n, key="copy") for n in range(1, 8)]) == set()


def test_the_other_files_must_span_a_day():
    hours = [seen(n, when=START + timedelta(hours=4 * n)) for n in range(6)]
    assert scenery(hours) == set()
    # The seventh sees only the 20 hours of the first six.
    assert scenery(hours + [seen(9, when=START + timedelta(hours=30))]) == set(range(6))


def test_times_that_cannot_be_trusted_do_not_count_toward_the_day():
    assert scenery([seen(n, when=None) for n in range(8)]) == set()
    assert 0 in scenery([seen(0, when=None)] + [seen(n) for n in range(1, 7)])


def test_a_perch_is_not_scenery():
    named = [seen(100 + n, still=False, status="ok", doubts=[]) for n in range(3)]
    stumps = [seen(n) for n in range(11)]
    assert scenery(stumps + named) == set()        # 10 of 13 in that place are blank
    assert scenery(stumps + named[:1]) == set(range(11))  # 10 of 11


def test_the_verdict_says_how_much_was_seen():
    stumps, named = [seen(n) for n in range(8)], [seen(100 + n, still=False, status="ok", doubts=[]) for n in range(3)]
    assert s.find(stumps)[0] == 7 and s.find(stumps + named)[0] == -10 and s.find(stumps[:5]) == {}


def test_a_camera_clock_reset_to_1970():
    assert 0 in scenery([seen(0, when=datetime(1970, 1, 1))] + [seen(n) for n in range(1, 7)])


def test_it_can_be_stopped():
    def stop():
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        s.find([seen(n) for n in range(6)], stop)


def test_something_elsewhere_in_the_picture_keeps_it_in_review():
    files = [seen(n) for n in range(8)]
    files[0].reading.doubts.append(AWAY)
    files[1].reading.doubts.append(None)
    assert scenery(files) == set(range(2, 8))


def test_other_folders_and_other_places_are_no_evidence():
    assert scenery([seen(n, folder=f"Cam{n % 2}") for n in range(10)]) == set()
    assert scenery([seen(0)] + [seen(n, box=AWAY) for n in range(1, 6)]) == set()


def test_only_files_in_review_are_cleared_but_all_are_evidence():
    assert scenery([seen(0)] + [seen(n, status="blank", doubts=[]) for n in range(1, 7)]) == {0}


@pytest.mark.parametrize("doubts,status,answer", [
    ([SPOT], "review", True), ([SPOT, None], "review", False), ([], "review", False), ([SPOT], "ok", False)])
def test_could_be(doubts, status, answer):
    assert s.could_be(Reading([], status, doubts=doubts)) is answer
