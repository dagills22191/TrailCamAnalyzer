"""Whole runs with stand-in models: every file is sorted or counted, and repeats cost nothing."""
import json
import logging
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import tc_birds
import tc_identify
import trailcam_sorter as ts
from trailcam_sorter import format_run_summary, run_sort

LOG = logging.getLogger("test")
BIRD, BLANK = "u;aves;;;;;bird", "u;;;;;;blank"


class World:
    """Stand-ins for the models. A file's first letter decides what is in it."""
    models = rules = encoders = 0
    encoder_works = True

    def raw(self, path, encoder):
        kind = path.read_bytes()[:1]
        if kind == b"X":
            return {"v": 1, "error": "bad", "frames": []}
        label = BIRD if kind == b"B" else BLANK
        feat = "jay" if encoder and kind == b"B" else None
        return {"v": 1, "error": None, "frames": [{"at": 0.1, "crops": [
            {"dets": [{"label": "animal", "conf": 0.9, "bbox": [0, 0, 1, 1]}], "whole": False,
             "classes": [label], "scores": [0.9], "feat": feat}]}]}


@pytest.fixture
def world(monkeypatch):
    w = World()

    class FakeIdentifier:
        def __init__(self, detector, classifier, encoder, log, has_animal):
            self.encoder = encoder

        def photos(self, paths):
            return ((p, w.raw(p, self.encoder)) for p in paths)
        videos = photos

        def finish(self, path, raw, is_video):
            raw["frames"][0]["crops"][0]["feat"] = "jay"
            return True

        def close(self):
            pass

    class Model:
        detector = classifier = ensemble = None

    def load_model(log, use_gpu=False):
        w.models += 1
        return Model()

    def load_encoder(log, use_gpu=False):
        if not w.encoder_works:
            raise OSError("no internet")
        w.encoders += 1
        return object()
    monkeypatch.setattr(tc_identify, "Identifier", FakeIdentifier)
    monkeypatch.setattr(tc_birds.BirdMatcher, "match", lambda self, feat: ("Blue Jay", 0.95))
    monkeypatch.setattr(ts, "load_model", load_model)
    monkeypatch.setattr(ts, "load_bird_encoder", load_encoder)
    monkeypatch.setattr(ts, "load_rules", lambda log: None)
    monkeypatch.setattr(ts, "make_combiner", lambda *a: lambda classes, scores, dets: (classes[0], scores[0]))
    return w


@pytest.fixture
def card(tmp_path):
    d = tmp_path / "card"
    d.mkdir()
    for name, data in {"20260101_080000.jpg": b"B1", "20260101_080000_1.jpg": b"-2", "20260101_080001.mp4": b"B3",
                       "20260101_080002.jpg": b"X4"}.items():
        (d / name).write_bytes(data)
    return d


def sort(card, tmp_path, **kw):
    args = dict(country="USA", region="VA", move=False, dry_run=False, results_path=tmp_path / "r.db")
    args.update(kw)
    return run_sort(card, tmp_path / "out", 0.4, log=LOG, **args)


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p.name[0] != "_")


def test_every_file_is_sorted_by_itself(world, card, tmp_path):
    r = sort(card, tmp_path)
    assert files(tmp_path / "out") == [
        "Blank/2026-01-01_08-00-00_Blank.jpg", "Blue Jay/2026-01-01_08-00-00_Blue Jay.jpg",
        "Blue Jay/2026-01-01_08-00-01_Blue Jay.mp4", "Review/2026-01-01_08-00-02_Review.jpg"]
    assert r.damaged == 1 and any("1 in Review" in n for n in format_run_summary(r)["notes"])
    assert r.total_files_sorted == r.total_files_scanned == 4 and r.birds_named == 2 and (r.photos, r.videos) == (3, 1)
    report = json.loads((tmp_path / "out/_sort_report.json").read_text(encoding="utf-8"))
    assert [f["file"] for f in report["files"]] == sorted(p.name for p in card.iterdir())
    assert report["files"][0]["animals"] == [{"name": "Blue Jay", "confidence": 0.95}]


def test_second_run_loads_nothing_and_copies_nothing(world, card, tmp_path):
    (card / "20260101_080002.jpg").unlink()  # a failed read is retried, so leave it out here
    sort(card, tmp_path)
    before = files(tmp_path / "out")
    r = sort(card, tmp_path)
    assert (world.models, world.encoders) == (1, 1)
    assert r.total_files_sorted == 0 and r.already_sorted_skipped == 3 and r.results_reused == 3
    assert files(tmp_path / "out") == before
    assert any("not copied again: 3" in n for n in format_run_summary(r)["notes"])


def test_unreadable_file_is_tried_again(world, card, tmp_path):
    sort(card, tmp_path)
    (card / "20260101_080002.jpg").write_bytes(b"B4")
    assert sort(card, tmp_path).species_counts == {"Blue Jay": 1}


def test_broken_file_does_not_reload_the_models(world, card, tmp_path, monkeypatch):
    sort(card, tmp_path)
    r = sort(card, tmp_path)
    assert world.models == 1 and r.results_reused == 4
    monkeypatch.setattr(tc_identify, "readable", lambda path, is_video: True)  # the card is back in
    sort(card, tmp_path)
    assert world.models == 2


def test_dry_run_saves_results_but_no_files(world, card, tmp_path):
    (card / "20260101_080002.jpg").unlink()
    r = sort(card, tmp_path, dry_run=True)
    assert r.total_files_sorted == 3 and not (tmp_path / "out").exists()
    sort(card, tmp_path)
    assert world.models == 1


def test_bird_model_missing_then_available(world, card, tmp_path):
    (card / "20260101_080002.jpg").unlink()
    world.encoder_works = False
    r = sort(card, tmp_path)
    assert r.species_counts == {"Bird": 2, "Blank": 1} and "birds not named" in r.notices[0]
    world.encoder_works = True
    r = sort(card, tmp_path)
    assert world.models == 1 and r.relabeled == 2 and r.species_counts == {"Blue Jay": 2}
    assert not (tmp_path / "out/Bird").exists()


def test_turning_bird_naming_off_does_not_undo_names(world, card, tmp_path):
    sort(card, tmp_path)
    before = files(tmp_path / "out")
    r = sort(card, tmp_path, name_birds=False)
    assert files(tmp_path / "out") == before and r.relabeled == 0


def test_without_a_country_birds_stay_bird(world, card, tmp_path):
    r = sort(card, tmp_path, country=None, region=None)
    assert r.species_counts["Bird"] == 2 and world.encoders == 0


def test_cancel_keeps_finished_work(world, card, tmp_path):
    stop = threading.Event()
    with pytest.raises(ts.Cancelled):
        sort(card, tmp_path, cancel_event=stop,
             status_callback=lambda s: stop.set() if s.startswith("Identifying photos: 1") else None)
    assert not (tmp_path / "out").exists()
    assert sort(card, tmp_path).results_reused == 1


def test_broken_results_file_does_not_stop_a_sort(world, card, tmp_path):
    (tmp_path / "r.db").write_bytes(b"garbage" * 500)
    assert sort(card, tmp_path).total_files_sorted == 4


def test_empty_folder(world, tmp_path):
    (tmp_path / "card").mkdir()
    r = sort(tmp_path / "card", tmp_path)
    assert r.total_files_scanned == 0 and world.models == 0


def test_move_empties_the_card_once(world, card, tmp_path):
    r = sort(card, tmp_path, move=True)
    assert r.total_files_sorted == 4 and files(card) == []


def test_unwritable_report_does_not_look_like_a_failed_sort(world, card, tmp_path):
    (tmp_path / "locked.csv").mkdir()
    r = sort(card, tmp_path, report_csv=tmp_path / "locked.csv")
    assert r.total_files_sorted == 4 and any("report" in n for n in r.notices)


@pytest.fixture
def stump(world, tmp_path, monkeypatch):
    """Seven days of the same stump, called an animal by the detector and blank by the classifier."""
    monkeypatch.setattr(ts, "make_combiner", lambda *a: lambda classes, scores, dets: ("u;;;;;;animal", scores[0]))
    d = tmp_path / "card"
    d.mkdir()
    for n in range(1, 8):
        (d / f"2026010{n}_080000.jpg").write_bytes(b"-%d" % n)
    return d


def test_a_stump_goes_to_blank_and_part_of_the_card_changes_nothing(stump, tmp_path):
    assert sort(stump, tmp_path).species_counts == {"Blank": 7}
    before = files(tmp_path / "out")
    for n in range(3, 8):
        (stump / f"2026010{n}_080000.jpg").unlink()
    r = sort(stump, tmp_path, dry_run=False)
    assert r.total_files_sorted == 0 and files(tmp_path / "out") == before


def test_too_few_photos_of_a_stump_stay_in_review(stump, tmp_path):
    for n in range(6, 8):
        (stump / f"2026010{n}_080000.jpg").unlink()
    assert sort(stump, tmp_path).species_counts == {"Review": 5}


@pytest.fixture
def blurry(stump, monkeypatch):
    for n in range(3, 8):
        (stump / f"2026010{n}_080000.jpg").unlink()
    measured = []

    def measure(path):
        measured.append(path.name)
        return (0.5, 0.0) if path.name.startswith("20260101") else (9.0, 0.0)
    monkeypatch.setattr(ts.tc_blur, "measure", measure)
    return stump, measured


def test_a_blurry_photo_is_rejected_and_measured_once(blurry, tmp_path):
    card, measured = blurry
    r = sort(card, tmp_path)
    assert files(tmp_path / "out") == ["Reject/2026-01-01_08-00-00_Reject.jpg", "Review/2026-01-02_08-00-00_Review.jpg"]
    assert any("1 in Reject" in n for n in format_run_summary(r)["notes"])
    assert sort(card, tmp_path).total_files_sorted == 0 and len(measured) == 2


def test_turning_reject_off_and_on_moves_the_file(blurry, tmp_path):
    card, _ = blurry
    sort(card, tmp_path, reject_blurry=False)
    assert all(f.startswith("Review/") for f in files(tmp_path / "out"))
    sort(card, tmp_path)
    assert "Reject/2026-01-01_08-00-00_Reject.jpg" in files(tmp_path / "out")
    sort(card, tmp_path, reject_blurry=False)
    assert len(files(tmp_path / "out")) == 2 and all(f.startswith("Review/") for f in files(tmp_path / "out"))


def test_reject_is_a_folder_even_without_species_folders(blurry, tmp_path):
    sort(blurry[0], tmp_path, subfolders=False)
    assert files(tmp_path / "out") == ["2026-01-02_08-00-00_Review.jpg", "Reject/2026-01-01_08-00-00_Reject.jpg"]


def test_a_named_photo_is_never_measured(world, card, tmp_path, monkeypatch):
    monkeypatch.setattr(ts.tc_blur, "measure", lambda path: (0.0, 0.0))
    (card / "20260101_080002.jpg").unlink()
    assert "Reject" not in sort(card, tmp_path).species_counts


@pytest.fixture
def perch(world, stump):
    """The stump's place, but birds sit there too, so an empty photo of it is worth a look."""
    for n in range(1, 7):
        (stump / f"2026020{n}_080000.jpg").write_bytes(b"B%d" % n)
    return stump


@pytest.mark.parametrize("part_first", [False, True])
def test_part_of_a_card_never_turns_a_perch_into_scenery(perch, tmp_path, monkeypatch, part_first):
    monkeypatch.setattr(ts, "make_combiner", lambda *a: lambda classes, scores, dets: (
        "u;;;;;;animal" if classes[0] == BLANK else classes[0], scores[0]))
    birds = {p: p.read_bytes() for p in perch.glob("202602*")}

    def hide(yes):
        for p, data in birds.items():
            p.unlink() if yes else p.write_bytes(data)
    if part_first:
        hide(True)
        sort(perch, tmp_path)
        hide(False)
    sort(perch, tmp_path)
    empty = [f for f in files(tmp_path / "out") if "2026-01-" in f]
    assert len(empty) == 7 and all(f.startswith("Review/") for f in empty)
    hide(True)
    sort(perch, tmp_path)
    assert [f for f in files(tmp_path / "out") if "2026-01-" in f] == empty


def test_another_window_can_save_while_this_one_measures(blurry, tmp_path, monkeypatch):
    import sqlite3
    real = ts.tc_plan.make_plan

    def make_plan(*a, **kw):
        other = sqlite3.connect(tmp_path / "r.db", timeout=0.1)
        other.execute("INSERT OR REPLACE INTO facts VALUES('k','m','n',1)")
        other.commit()
        other.close()
        return real(*a, **kw)
    monkeypatch.setattr(ts.tc_plan, "make_plan", make_plan)
    assert sort(blurry[0], tmp_path).species_counts == {"Reject": 1, "Review": 1}


def test_a_blurry_photo_with_something_in_it_stays_in_review(blurry, tmp_path, monkeypatch):
    real = ts.tc_labels.read
    monkeypatch.setattr(ts.tc_labels, "read", lambda *a, **kw: ts.replace(real(*a, **kw), subject=True))
    assert sort(blurry[0], tmp_path).species_counts == {"Review": 2} and blurry[1] == []
