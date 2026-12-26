"""Tests for sharpness-based frame selection."""
import json
import os
import sys
from datetime import datetime
from pathlib import Path
import numpy as np
import cv2
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))
from trailcam_sorter import (
    CONFIDENCE_PROFILES,
    group_events,
    keep_sharpest,
    resolve_confidence_threshold,
    score_sharpness,
    write_species_csv,
)


def make_image(path: Path, blur_radius: int = 0) -> Path:
    """Write a synthetic grayscale jpg. blur_radius=0 = sharp; >0 = blurry."""
    img = np.random.randint(0, 256, (480, 640), dtype=np.uint8)
    if blur_radius > 0:
        img = cv2.GaussianBlur(img, (blur_radius | 1, blur_radius | 1), 0)
    cv2.imwrite(str(path), img)
    return path


def make_image_with_exif(path: Path, exif_datetime: str) -> Path:
    """Write a jpg with EXIF DateTimeOriginal in YYYY:MM:DD HH:MM:SS format."""
    img = Image.fromarray(np.random.randint(0, 256, (240, 320), dtype=np.uint8))
    exif = Image.Exif()
    exif[36867] = exif_datetime  # DateTimeOriginal
    img.save(path, format="JPEG", exif=exif)
    return path


# --- score_sharpness ---

def test_score_sharpness_returns_float(tmp_path):
    p = make_image(tmp_path / "20240615_083012.jpg")
    result = score_sharpness(p)
    assert isinstance(result, float)


def test_score_sharpness_missing_file_returns_zero():
    result = score_sharpness(Path("/nonexistent/image.jpg"))
    assert result == 0.0


def test_score_sharpness_sharp_beats_blurry(tmp_path):
    sharp = make_image(tmp_path / "sharp.jpg", blur_radius=0)
    blurry = make_image(tmp_path / "blurry.jpg", blur_radius=51)
    assert score_sharpness(sharp) > score_sharpness(blurry)


# --- pick_representative with use_sharpness ---

# --- sort_files with sharpness=True ---

def test_group_events_uses_exif_timestamp_for_non_matching_names(tmp_path):
    exif_img = make_image_with_exif(tmp_path / "DSCF0001.JPG", "2024:06:15 08:30:12")

    events = group_events(tmp_path, recursive=True, use_exif_timestamps=True)

    assert "20240615_083012" in events
    assert exif_img in events["20240615_083012"]


def test_group_events_falls_back_to_mtime_when_exif_missing(tmp_path):
    img = make_image(tmp_path / "DSCF0002.JPG")
    dt = datetime(2024, 6, 15, 8, 30, 12)
    ts = dt.timestamp()
    os.utime(img, (ts, ts))

    events = group_events(tmp_path, recursive=True, use_exif_timestamps=True)

    assert "20240615_083012" in events
    assert img in events["20240615_083012"]


def test_write_species_csv_writes_sorted_counts_with_percentages(tmp_path):
    import logging

    dst = tmp_path / "dst"
    dst.mkdir()
    csv_path = dst / "summary.csv"
    stats = {
        "Review": 2,
        "Odocoileus Virginianus": 6,
        "Ursus Americanus": 2,
    }

    output = write_species_csv(dst, stats, logging.getLogger("test"), csv_path=csv_path)

    lines = output.read_text(encoding="utf-8").splitlines()
    assert output == csv_path
    assert lines[0] == "category,count,percent_of_sorted"
    assert lines[1].startswith("Odocoileus Virginianus,6,")
    assert lines[2].startswith("Review,2,")
    assert lines[3].startswith("Ursus Americanus,2,")
    assert lines[1].endswith("60.00")


def test_resolve_confidence_threshold_uses_profile_when_value_missing():
    assert resolve_confidence_threshold(None, "conservative") == CONFIDENCE_PROFILES["conservative"]
    assert resolve_confidence_threshold(None, "balanced") == CONFIDENCE_PROFILES["balanced"]
    assert resolve_confidence_threshold(None, "recall") == CONFIDENCE_PROFILES["recall"]


def test_resolve_confidence_threshold_explicit_value_wins():
    assert resolve_confidence_threshold(0.33, "conservative") == 0.33


def test_keep_sharpest_within_one_camera_and_keep_videos(tmp_path):
    import logging
    (tmp_path / "Cam1").mkdir()
    (tmp_path / "Cam2").mkdir()
    sharp = make_image(tmp_path / "Cam1" / "a.jpg")
    blurry = make_image(tmp_path / "Cam1" / "b.jpg", blur_radius=15)
    other = make_image(tmp_path / "Cam2" / "a.jpg", blur_radius=15)
    video = tmp_path / "Cam1" / "c.mp4"
    video.touch()
    kept, dropped = keep_sharpest([sharp, blurry, other, video], logging.getLogger("test"))
    assert kept == [sharp, other, video] and dropped == 1
