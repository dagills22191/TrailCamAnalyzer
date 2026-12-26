"""Every scanned file must be sorted or counted, and re-runs must not duplicate."""
import logging
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import trailcam_sorter as ts
from trailcam_sorter import format_run_summary, group_events, pick_representative, run_sort, sort_files

LOG = logging.getLogger("test")
BIRD = "id;aves;;;;;bird"
BLANK = "id;;;;;;blank"


def _sort(src, dst, label=BIRD, **kw):
    events = group_events(src)
    reps = {k: r for k, v in events.items() if (r := pick_representative(v))}
    preds = {str(r): {"prediction": label, "prediction_score": 0.9} for r in reps.values()}
    dedupe = {}
    stats = sort_files(events, preds, reps, dst, 0.4, kw.pop("move", False),
                       kw.pop("dry_run", False), LOG, dedupe_stats=dedupe, **kw)
    return stats, dedupe["already_sorted_skipped"]


def _files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


@pytest.fixture
def src(tmp_path):
    d = tmp_path / "src"
    d.mkdir()
    return d


@pytest.mark.parametrize("subfolders", [True, False])
def test_blank_photos_are_kept_in_their_own_folder(src, tmp_path, subfolders):
    (src / "20260101_080000.jpg").write_bytes(b"a")
    stats, _ = _sort(src, tmp_path / "out", BLANK, subfolders=subfolders)
    assert stats == {"Blank": 1}
    assert _files(tmp_path / "out") == ["Blank/2026-01-01_08-00-00_Blank.jpg"]


def test_second_run_copies_nothing(src, tmp_path):
    (src / "20260101_080000.jpg").write_bytes(b"a")
    (src / "20260101_080000_1.jpg").write_bytes(b"b")
    (src / "20260101_080000_2.jpg").write_bytes(b"b")  # identical burst frames
    out = tmp_path / "out"
    assert _sort(src, out) == ({"Bird": 3}, 0)
    before = _files(out)
    assert _sort(src, out) == ({}, 3)
    assert _files(out) == before


def test_rerun_detected_when_modified_time_changed(src, tmp_path):
    f = src / "20260101_080000.jpg"
    f.write_bytes(b"a")
    _sort(src, tmp_path / "out")
    os.utime(f, (1, 1))
    assert _sort(src, tmp_path / "out") == ({}, 1)


def test_different_photo_with_same_timestamp_is_still_copied(src, tmp_path):
    f = src / "20260101_080000.jpg"
    f.write_bytes(b"a")
    _sort(src, tmp_path / "out")
    stat = f.stat()
    f.write_bytes(b"z")  # same size and time, different content
    os.utime(f, (stat.st_atime, stat.st_mtime))
    assert _sort(src, tmp_path / "out") == ({"Bird": 1}, 0)
    assert len(_files(tmp_path / "out")) == 2


def test_move_never_deletes_an_original_already_in_output(src, tmp_path):
    f = src / "20260101_080000.jpg"
    f.write_bytes(b"a")
    _sort(src, tmp_path / "out")
    assert _sort(src, tmp_path / "out", move=True) == ({}, 1)
    assert f.exists()


def test_video_only_folder_is_sorted_without_loading_the_model(src, tmp_path, monkeypatch):
    (src / "20260101_080000.mp4").write_bytes(b"v")
    monkeypatch.setattr(ts, "load_classifier_backend", lambda *a, **k: pytest.fail("model loaded"))
    out = tmp_path / "out"
    out.mkdir()
    result = run_sort(src, out, 0.4, None, None, False, False, False, LOG)
    assert result.species_counts == {"Unmatched Videos": 1}
    assert result.total_files_sorted == result.total_files_scanned == 1
    assert "1 unmatched video" in format_run_summary(result)["notes"][0]


def test_run_sort_fresh_output_folder_video_only(src, tmp_path):
    (src / "20260101_080000.mp4").write_bytes(b"v")
    run_sort(src, tmp_path / "new", 0.4, None, None, False, False, False, LOG)
    result = run_sort(src, tmp_path / "new", 0.4, None, None, False, False, False, LOG)
    assert result.already_sorted_skipped == 1
    assert "already in output, not copied again: 1" in format_run_summary(result)["notes"]
