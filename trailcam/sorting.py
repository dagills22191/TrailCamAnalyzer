"""File sorting, duplicate hashing, Recycle Bin handling, and JSON/CSV reports."""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal, Optional

from trailcam.config import (
    Cancelled,
    IMAGE_EXTS,
    VIDEO_EXTS,
    VIDEO_MATCH_MAX_GAP_SECONDS,
)
from trailcam.grouping import (
    is_confident_species,
    parse_event_key_timestamp,
    sanitize_label,
)

def build_video_match_candidates(
    rep_map: dict[str, Path],
    predictions: dict[str, dict],
    min_confidence: float,
) -> tuple[dict[str, str], list[tuple[datetime, str, float]]]:
    """Build matching candidates from confidently classified image events.

    Returns (minute_species, nearest_candidates):
    - minute_species: {minute_prefix: species} for legacy minute-bucket matching
    - nearest_candidates: [(timestamp, species, score), ...] for nearest matching
    """
    minute_species: dict[str, str] = {}
    candidates: list[tuple[datetime, str, float]] = []
    for ek, rep in rep_map.items():
        pred = predictions.get(str(rep), {})
        lbl = pred.get("prediction", "")
        sc = pred.get("prediction_score", 0.0) or 0.0
        ts = parse_event_key_timestamp(ek)
        if ts and is_confident_species(lbl, sc, min_confidence):
            sp = sanitize_label(lbl)
            minute_species[ek[:13]] = sp
            candidates.append((ts, sp, float(sc)))
    return minute_species, candidates


def match_video_event(
    event_key: str,
    mode: str,
    minute_species: dict[str, str],
    candidates: list[tuple[datetime, str, float]],
) -> tuple[Optional[str], Optional[float]]:
    """Match a video-only event to a species using the selected strategy.

    Returns (species, gap_seconds). gap_seconds is only set for nearest matches.
    """
    if mode == "minute":
        return minute_species.get(event_key[:13]), None

    event_ts = parse_event_key_timestamp(event_key)
    if event_ts and candidates:
        ranked = sorted(
            candidates,
            key=lambda c: (abs((c[0] - event_ts).total_seconds()), -c[2]),
        )
        best_ts, best_species, _ = ranked[0]
        gap_s = abs((best_ts - event_ts).total_seconds())
        if gap_s <= VIDEO_MATCH_MAX_GAP_SECONDS:
            return best_species, gap_s
    return None, None


def compute_file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> Optional[str]:
    """Compute SHA256 for exact duplicate detection; returns None on read failure."""
    try:
        digest = hashlib.sha256()
        with path.open("rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except Exception:
        return None


def sort_files(
    events: dict[str, list[Path]],
    predictions: dict[str, dict],
    rep_map: dict[str, Path],
    dest_root: Path,
    min_confidence: float,
    move: bool,
    dry_run: bool,
    log: logging.Logger,
    subfolders: bool = True,
    sharpness: bool = False,
    dedupe_exact: bool = False,
    video_match_mode: Literal["nearest", "minute"] = "nearest",
    progress_callback: Optional[Callable[[float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    video_match_stats: Optional[dict[str, int]] = None,
    dedupe_stats: Optional[dict[str, int]] = None,
) -> dict[str, int]:
    """Copy/move files into species subfolders, renamed to yyyy-mm-dd_HH-MM-SS_species.ext.

    Blank predictions are skipped. Low-confidence/unknown go to Review/.
    Video-only events are matched by the selected strategy:
    - nearest: nearest confidently classified image event within VIDEO_MATCH_MAX_GAP_SECONDS
    - minute: legacy minute-bucket matching
    Returns counter {species_folder: count}.
    """
    stats: dict[str, int] = defaultdict(int)
    local_video_match_stats: dict[str, int] = {
        "video_only_events": 0,
        "video_matched_nearest": 0,
        "video_matched_minute": 0,
        "video_unmatched": 0,
    }
    action = shutil.move if move else shutil.copy2
    verb = "MOVE" if move else "COPY"
    reserved_destinations: set[str] = set()
    seen_hashes: set[str] = set()
    duplicates_skipped = 0

    # Build candidates for video-only matching from confidently classified image events.
    minute_species, video_match_candidates = build_video_match_candidates(
        rep_map, predictions, min_confidence,
    )

    total_events = len(events)
    for i, (event_key, files) in enumerate(events.items()):
        if cancel_event and cancel_event.is_set():
            raise Cancelled()
        if progress_callback:
            progress_callback(0.85 + 0.15 * (i / max(total_events, 1)))

        rep = rep_map.get(event_key)
        if rep is None:
            local_video_match_stats["video_only_events"] += 1
            species_name, gap_s = match_video_event(
                event_key, video_match_mode, minute_species, video_match_candidates,
            )
            if species_name:
                if video_match_mode == "minute":
                    local_video_match_stats["video_matched_minute"] += 1
                    log.debug(
                        "Event %s: video matched to '%s' by legacy minute bucket",
                        event_key,
                        species_name,
                    )
                else:
                    local_video_match_stats["video_matched_nearest"] += 1
                    log.debug(
                        "Event %s: video matched to '%s' by nearest image event (%.0f sec gap)",
                        event_key,
                        species_name,
                        gap_s,
                    )

            if not species_name:
                local_video_match_stats["video_unmatched"] += 1
                if video_match_mode == "minute":
                    log.debug("Event %s: video-only, no image match within same minute, skipping", event_key)
                else:
                    log.debug(
                        "Event %s: video-only, no image match within %d seconds, skipping",
                        event_key,
                        VIDEO_MATCH_MAX_GAP_SECONDS,
                    )
                continue
        else:
            pred = predictions.get(str(rep), {})
            label = pred.get("prediction", "")
            score = pred.get("prediction_score", 0.0) or 0.0
            species_name = sanitize_label(label) if label else ""

            if species_name.lower() == "blank":
                log.debug("Event %s: blank prediction, skipping", event_key)
                continue

            if not is_confident_species(label, score, min_confidence):
                log.debug("Event %s: score %.3f label '%s' -> Review",
                          event_key, score, label)
                species_name = "Review"

        date_str = f"{event_key[:4]}-{event_key[4:6]}-{event_key[6:8]}"
        time_str = f"{event_key[9:11]}-{event_key[11:13]}-{event_key[13:15]}"
        target_dir = dest_root / species_name if subfolders else dest_root

        files_to_copy = (
            [rep_map[event_key]] + [f for f in files if f.suffix.lower() in VIDEO_EXTS]
            if sharpness and rep_map.get(event_key)
            else files
        )

        for f in files_to_copy:
            if dedupe_exact:
                digest = compute_file_sha256(f)
                if digest:
                    if digest in seen_hashes:
                        duplicates_skipped += 1
                        log.debug("Skipping exact duplicate: %s", f.name)
                        continue
                    seen_hashes.add(digest)

            ext = f.suffix.lower()
            stem = f"{date_str}_{time_str}_{species_name}"
            dst = target_dir / f"{stem}{ext}"
            i2 = 2
            while dst.exists() or str(dst) in reserved_destinations:
                dst = target_dir / f"{stem}_{i2}{ext}"
                i2 += 1
            reserved_destinations.add(str(dst))

            if dry_run:
                log.debug("[DRY RUN] %s  %s  ->  %s/%s", verb, f.name, species_name, dst.name)
            else:
                target_dir.mkdir(parents=True, exist_ok=True)
                action(str(f), str(dst))
                log.debug("%s  %s  ->  %s/%s", verb, f.name, species_name, dst.name)

            stats[species_name] += 1

    if video_match_stats is not None:
        video_match_stats.clear()
        video_match_stats.update(local_video_match_stats)
    if dedupe_stats is not None:
        dedupe_stats.clear()
        dedupe_stats.update({"exact_duplicates_skipped": duplicates_skipped})

    return dict(stats)


def write_report(
    dest_root: Path,
    events: dict[str, list[Path]],
    predictions: dict[str, dict],
    rep_map: dict[str, Path],
    stats: dict[str, int],
    log: logging.Logger,
    phase_timings: Optional[dict[str, float]] = None,
    video_match_stats: Optional[dict[str, int]] = None,
    grouping_source_stats: Optional[dict[str, int]] = None,
    dedupe_stats: Optional[dict[str, int]] = None,
):
    video_only_events = (
        video_match_stats.get("video_only_events", 0)
        if video_match_stats
        else max(len(events) - len(rep_map), 0)
    )
    exif_events = grouping_source_stats.get("exif_derived_events", 0) if grouping_source_stats else 0
    mtime_events = grouping_source_stats.get("mtime_derived_events", 0) if grouping_source_stats else 0

    report = {
        "generated": datetime.now().isoformat(),
        "total_events": len(events),
        "total_files_sorted": sum(stats.values()),
        "summary": {
            "classified_image_events": len(rep_map),
            "video_only_events": video_only_events,
            "exif_derived_events": exif_events,
            "mtime_derived_events": mtime_events,
            "exact_duplicates_skipped": dedupe_stats.get("exact_duplicates_skipped", 0) if dedupe_stats else 0,
        },
        "timings_seconds": phase_timings or {},
        "video_matching": video_match_stats or {
            "video_only_events": video_only_events,
            "video_matched_nearest": 0,
            "video_matched_minute": 0,
            "video_unmatched": 0,
        },
        "event_key_sources": grouping_source_stats or {
            "filename_events": len(events),
            "exif_derived_events": 0,
            "mtime_derived_events": 0,
        },
        "duplicate_handling": dedupe_stats or {"exact_duplicates_skipped": 0},
        "species_counts": dict(sorted(stats.items(), key=lambda x: -x[1])),
        "event_details": [],
    }
    for event_key, files in sorted(events.items()):
        rep = rep_map.get(event_key)
        pred = predictions.get(str(rep), {}) if rep else {}
        report["event_details"].append({
            "event": event_key,
            "representative_image": rep.name if rep else None,
            "prediction": pred.get("prediction", ""),
            "confidence": pred.get("prediction_score", 0.0),
            "files": [f.name for f in files],
        })
    report_path = dest_root / "_sort_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    log.info("Report saved to %s", report_path)
    return report_path


def write_species_csv(
    dest_root: Path,
    stats: dict[str, int],
    log: logging.Logger,
    csv_path: Optional[Path] = None,
) -> Path:
    """Write species/category counts to CSV for spreadsheet analysis."""
    output_path = csv_path if csv_path is not None else (dest_root / "_sort_report.csv")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    total = sum(stats.values())
    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["category", "count", "percent_of_sorted"])
        for category, count in sorted(stats.items(), key=lambda x: -x[1]):
            pct = (count / total * 100.0) if total else 0.0
            writer.writerow([category, count, f"{pct:.2f}"])

    log.info("CSV report saved to %s", output_path)
    return output_path
