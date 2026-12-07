"""Event grouping, EXIF capture timestamps, sharpness, and prediction routing."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

from trailcam.config import (
    ALL_EXTS,
    EVENT_KEY_SOURCE_EXIF,
    EVENT_KEY_SOURCE_FILENAME,
    EVENT_KEY_SOURCE_MTIME,
    EVENT_PATTERN,
    EXIF_DATETIME_TAGS,
    IMAGE_EXTS,
    _NON_SPECIES_LABELS,
    _PREVIEW_EXTRA_EXCLUDED,
)

def sanitize_label(label: str) -> str:
    """Turn a SpeciesNet label into a valid folder/file name.

    Labels look like:  "mammalia;cervidae;odocoileus virginianus"
    We take the most-specific (rightmost) part and title-case it.
    """
    parts = label.split(";")
    name = parts[-1].strip()
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    return name.strip().title() if name else "Unknown"


def read_exif_datetime(path: Path) -> Optional[datetime]:
    """Read image capture time from EXIF metadata, if present."""
    try:
        from PIL import Image
        from PIL.ExifTags import TAGS

        with Image.open(path) as img:
            exif = img.getexif()
            if not exif:
                return None

            for tag_id, value in exif.items():
                tag_name = TAGS.get(tag_id, str(tag_id))
                if tag_name in EXIF_DATETIME_TAGS and isinstance(value, str):
                    text = value.strip()
                    try:
                        return datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
                    except ValueError:
                        continue
    except Exception:
        return None
    return None


def event_key_and_source_for_file(
    path: Path,
    use_exif_timestamps: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    """Resolve a file to an event key and source type.

    Returns (event_key, source) where source is one of: filename, exif, mtime.
    """
    m = EVENT_PATTERN.match(path.name)
    if m and path.suffix.lower() in ALL_EXTS:
        return m.group(1), EVENT_KEY_SOURCE_FILENAME

    if use_exif_timestamps and path.suffix.lower() in ALL_EXTS:
        ts = None
        source = EVENT_KEY_SOURCE_MTIME
        if path.suffix.lower() in IMAGE_EXTS:
            ts = read_exif_datetime(path)
            if ts is not None:
                source = EVENT_KEY_SOURCE_EXIF

        # If EXIF is missing/unreadable (or for videos), fall back to file modified time.
        if ts is None:
            try:
                ts = datetime.fromtimestamp(path.stat().st_mtime)
            except Exception:
                ts = None

        if ts:
            return ts.strftime("%Y%m%d_%H%M%S"), source

    return None, None


def event_key_for_file(path: Path, use_exif_timestamps: bool = False) -> Optional[str]:
    """Resolve a file to an event key (YYYYMMDD_HHMMSS)."""
    event_key, _ = event_key_and_source_for_file(path, use_exif_timestamps=use_exif_timestamps)
    return event_key


def group_events(
    folder: Path,
    recursive: bool = True,
    use_exif_timestamps: bool = False,
    event_source_map: Optional[dict[str, set[str]]] = None,
    log: Optional[logging.Logger] = None,
) -> dict[str, list[Path]]:
    """Group files by their base timestamp (the 'event key').

    Returns {event_key: [file1, file2, ...]} where event_key = "20240615_083012".
    If use_exif_timestamps=True, non-matching files use EXIF capture time when
    available (images), otherwise file modified time.

    Files that raise OSError while being inspected (e.g. a corrupt entry on an
    SD card — Windows error 1392) are skipped with a warning so one bad file
    cannot abort the entire scan.
    """
    events: dict[str, list[Path]] = defaultdict(list)
    scan = folder.rglob("*") if recursive else folder.glob("*")
    for f in sorted(scan):
        try:
            if not f.is_file():
                continue
            event_key, source = event_key_and_source_for_file(f, use_exif_timestamps=use_exif_timestamps)
        except OSError as e:
            if log:
                log.warning("Skipping unreadable file (%s): %s", e.__class__.__name__, f)
            continue
        if event_key:
            events[event_key].append(f)
            if event_source_map is not None and source:
                event_source_map.setdefault(event_key, set()).add(source)
    return dict(events)


def merge_events_within_window(
    events: dict[str, list[Path]],
    event_source_map: Optional[dict[str, set[str]]] = None,
    event_window_seconds: int = 0,
) -> tuple[dict[str, list[Path]], Optional[dict[str, set[str]]]]:
    """Merge adjacent events when timestamp gaps are within a configured window.

    The merged event key remains the earliest key in the cluster.
    """
    if event_window_seconds <= 0 or len(events) <= 1:
        return events, event_source_map

    # The real pipeline only ever produces parseable YYYYMMDD_HHMMSS keys, so
    # passthrough is normally empty. It guards direct/test callers (or any future
    # key format) against silently dropping events whose key cannot be parsed
    # into a timestamp — such events skip merging but are still carried through.
    keyed: list[tuple[str, datetime]] = []
    passthrough: dict[str, list[Path]] = {}
    for key, files in events.items():
        ts = parse_event_key_timestamp(key)
        if ts is None:
            passthrough[key] = files
        else:
            keyed.append((key, ts))

    if not keyed:
        return events, event_source_map

    keyed.sort(key=lambda item: item[1])
    merged_events: dict[str, list[Path]] = {}
    merged_sources: Optional[dict[str, set[str]]] = {} if event_source_map is not None else None

    current_key, last_ts = keyed[0]
    current_files = list(events[current_key])
    current_sources = set(event_source_map.get(current_key, set())) if event_source_map is not None else set()

    for key, ts in keyed[1:]:
        gap = (ts - last_ts).total_seconds()
        if gap <= event_window_seconds:
            current_files.extend(events[key])
            if event_source_map is not None:
                current_sources.update(event_source_map.get(key, set()))
            last_ts = ts
            continue

        merged_events[current_key] = current_files
        if merged_sources is not None:
            merged_sources[current_key] = set(current_sources)

        current_key, last_ts = key, ts
        current_files = list(events[key])
        current_sources = set(event_source_map.get(key, set())) if event_source_map is not None else set()

    merged_events[current_key] = current_files
    if merged_sources is not None:
        merged_sources[current_key] = set(current_sources)

    for key, files in passthrough.items():
        merged_events[key] = files
        if merged_sources is not None and event_source_map is not None:
            merged_sources[key] = set(event_source_map.get(key, set()))

    return merged_events, merged_sources


def pick_representative(files: list[Path], use_sharpness: bool = False) -> Optional[Path]:
    """Choose the single image to classify for this event group.

    With use_sharpness=False (default): base image (no variant suffix) > lowest variant number.
    With use_sharpness=True: returns the image with the highest Laplacian variance score.
    Returns None for video-only groups.
    """
    images = [f for f in files if f.suffix.lower() in IMAGE_EXTS]
    if not images:
        return None

    if use_sharpness and len(images) > 1 and is_cv2_available():
        scored = [(score_sharpness(f), f) for f in images]
        return max(scored, key=lambda x: x[0])[1]

    def sort_key(p: Path):
        m = EVENT_PATTERN.match(p.name)
        variant = int(m.group(2)) if m and m.group(2) else -1
        return variant

    images.sort(key=sort_key)
    return images[0]


def score_sharpness(path: Path) -> float:
    """Return the Laplacian variance of an image as a sharpness score.

    Higher = sharper. Returns 0.0 on any read error or if cv2 is unavailable.
    """
    try:
        import cv2
        img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if img is None:
            return 0.0
        return float(cv2.Laplacian(img, cv2.CV_64F).var())
    except Exception:
        return 0.0


def is_cv2_available() -> bool:
    """Return True when OpenCV is importable in this environment."""
    try:
        import cv2  # noqa: F401
        return True
    except Exception:
        return False


def check_dest_not_in_source(source: Path, dest_root: Path) -> None:
    """Raise ValueError if ``dest_root`` is the same as or nested inside ``source``.

    Writing the sorted output into the folder being scanned risks copying files
    into themselves and re-scanning freshly copied files on recursive runs.
    Both paths should already be resolved by the caller.
    """
    if dest_root == source or dest_root.is_relative_to(source):
        raise ValueError(
            f"Output folder ({dest_root}) is inside the source folder ({source}). "
            "Choose an output location outside the source folder."
        )


def check_dest_not_a_file(dest_root: Path) -> None:
    """Raise ValueError if ``dest_root`` already exists as a file (not a directory).

    The output root must be a directory; pointing it at an existing file would
    fail later when creating species subfolders. The path should already be
    resolved by the caller.
    """
    if dest_root.exists() and not dest_root.is_dir():
        raise ValueError(
            f"Output folder ({dest_root}) is an existing file, not a directory. "
            "Choose a different output location."
        )


def parse_event_key_timestamp(event_key: str) -> Optional[datetime]:
    """Parse event key like 20240615_083012 into a datetime."""
    try:
        return datetime.strptime(event_key, "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def is_confident_species(
    label: str,
    score: float,
    min_confidence: float,
    *,
    preview: bool = False,
) -> bool:
    """Return True when a prediction is a confident, identified wild-species ID.

    Single source of truth shared by the live preview, file sorting (Review
    routing), and video matching so the three stay in lockstep. A label is a
    confident species when it is non-empty, scores >= min_confidence, does not
    contain 'unknown', and its most-specific part is not a generic/non-species
    label (blank, animal, no cv result). With preview=True, people and vehicles
    are also excluded.
    """
    if not label or score < min_confidence:
        return False
    if "unknown" in label.lower():
        return False
    name = sanitize_label(label).lower()
    if not name or name in _NON_SPECIES_LABELS:
        return False
    if preview and name in _PREVIEW_EXTRA_EXCLUDED:
        return False
    return True


def select_preview_candidate(predictions: list[dict], min_confidence: float) -> Optional[dict]:
    """Return the highest-confidence wildlife prediction in a batch for the live
    preview, or None if the batch has no confident animal.

    Uses is_confident_species (with preview=True, so human/vehicle are also
    skipped). Ties resolve to the first seen.
    """
    best = None
    best_score = -1.0
    for pred in predictions:
        label = pred.get("prediction", "") or ""
        score = pred.get("prediction_score", 0.0) or 0.0
        if not is_confident_species(label, score, min_confidence, preview=True):
            continue
        if score > best_score:
            best = pred
            best_score = score
    return best
