"""End-to-end trail-camera sorting pipeline shared by GUI and CLI."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Literal, Optional

from trailcam.config import (
    Cancelled,
    EVENT_KEY_SOURCE_EXIF,
    EVENT_KEY_SOURCE_FILENAME,
    EVENT_KEY_SOURCE_MTIME,
    RunResult,
    VIDEO_EXTS,
    load_checkpoint,
    save_checkpoint,
)
from trailcam.grouping import (
    group_events,
    is_confident_species,
    is_cv2_available,
    merge_events_within_window,
    pick_representative,
    sanitize_label,
)
from trailcam.inference import (
    classify_with_backend,
    load_classifier_backend,
    resolve_use_gpu,
)
from trailcam.sorting import (
    sort_files,
    write_report,
    write_species_csv,
)

def run_sort(
    source: Path,
    dest_root: Path,
    confidence: float,
    country: Optional[str],
    region: Optional[str],
    move: bool,
    dry_run: bool,
    verbose: bool,
    log: logging.Logger,
    subfolders: bool = True,
    sharpness: bool = False,
    classifier_backend: str = "speciesnet",
    dedupe_exact: bool = False,
    video_match_mode: Literal["nearest", "minute"] = "nearest",
    use_exif_timestamps: bool = True,
    recursive: bool = True,
    event_window_seconds: int = 0,
    device: str = "cpu",
    report_csv: Optional[Path] = None,
    checkpoint_path: Optional[Path] = None,
    resume_from_checkpoint: bool = False,
    progress_callback: Optional[Callable[[float], None]] = None,
    preview_callback: Optional[Callable[[dict], None]] = None,
    status_callback: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
)-> RunResult:
    """Run the full sort pipeline. Raises Cancelled if cancel_event is set."""
    def check():
        if cancel_event and cancel_event.is_set():
            raise Cancelled()

    def status(msg: str):
        if status_callback:
            status_callback(msg)

    if progress_callback:
        progress_callback(0.0)

    run_start = time.perf_counter()
    phase_timings: dict[str, float] = {}

    log.info("Source : %s", source)
    log.info("Output : %s", dest_root)
    log.info("Mode   : %s", "MOVE" if move else "COPY")
    log.info("Classifier backend: %s", classifier_backend)
    log.info("Exact dedupe: %s", "enabled" if dedupe_exact else "disabled")
    log.info("Video match mode: %s", video_match_mode)
    if use_exif_timestamps:
        log.info("EXIF fallback: enabled (for images without timestamp-style filenames)")
    else:
        log.warning(
            "EXIF fallback: disabled (strict timestamp-style filenames only). "
            "Non-matching files may be skipped."
        )
    if dry_run:
        log.info("*** DRY RUN -- no files will be touched ***")
    if checkpoint_path:
        log.info("Checkpoint file: %s", checkpoint_path)
        if resume_from_checkpoint:
            log.info("Resume mode: enabled")

    # 1. Group files by event
    check()
    status("Scanning files…")
    group_start = time.perf_counter()
    event_source_map: dict[str, set[str]] = {}
    events = group_events(
        source,
        recursive=recursive,
        use_exif_timestamps=use_exif_timestamps,
        event_source_map=event_source_map,
        log=log,
    )
    events, merged_sources = merge_events_within_window(
        events,
        event_source_map=event_source_map,
        event_window_seconds=event_window_seconds,
    )
    if merged_sources is not None:
        event_source_map = merged_sources

    completed_before: set[str] = set()
    if checkpoint_path and resume_from_checkpoint:
        completed_before = load_checkpoint(checkpoint_path)
        if completed_before:
            events = {k: v for k, v in events.items() if k not in completed_before}
            event_source_map = {k: v for k, v in event_source_map.items() if k in events}
            log.info("Resume filter: skipped %d previously completed events", len(completed_before))

    phase_timings["group_events"] = time.perf_counter() - group_start
    total_files = sum(len(v) for v in events.values())
    if not events:
        log.warning("No matching files found in %s", source)
        return RunResult(
            source=source,
            output=dest_root,
            dry_run=dry_run,
            total_files_scanned=0,
            total_events=0,
            classified_image_events=0,
            video_only_events=0,
            total_files_sorted=0,
            species_counts={},
            review_files=0,
            phase_timings=phase_timings,
            video_matching={
                "video_only_events": 0,
                "video_matched_nearest": 0,
                "video_matched_minute": 0,
                "video_unmatched": 0,
            },
            event_key_sources={
                "filename_events": 0,
                "exif_derived_events": 0,
                "mtime_derived_events": 0,
            },
            checkpoint_path=checkpoint_path,
        )

    filename_events = sum(
        1 for srcs in event_source_map.values() if EVENT_KEY_SOURCE_FILENAME in srcs
    )
    exif_derived_events = sum(
        1
        for srcs in event_source_map.values()
        if EVENT_KEY_SOURCE_FILENAME not in srcs and EVENT_KEY_SOURCE_EXIF in srcs
    )
    mtime_derived_events = sum(
        1
        for srcs in event_source_map.values()
        if EVENT_KEY_SOURCE_FILENAME not in srcs and EVENT_KEY_SOURCE_EXIF not in srcs and EVENT_KEY_SOURCE_MTIME in srcs
    )
    grouping_source_stats = {
        "filename_events": filename_events,
        "exif_derived_events": exif_derived_events,
        "mtime_derived_events": mtime_derived_events,
    }

    log.info("Found %d events encompassing %d files", len(events), total_files)
    if event_window_seconds > 0:
        log.info("Event merge window: %d second(s)", event_window_seconds)
    if exif_derived_events or mtime_derived_events:
        log.info(
            "Event key sources: filename=%d, exif-derived=%d, mtime-derived=%d",
            filename_events,
            exif_derived_events,
            mtime_derived_events,
        )
    if progress_callback:
        progress_callback(0.05)

    # 2. Pick representative images
    check()
    rep_map: dict[str, Path] = {}
    images_to_classify: list[Path] = []
    for event_key, files in events.items():
        rep = pick_representative(files, use_sharpness=sharpness)
        if rep:
            rep_map[event_key] = rep
            images_to_classify.append(rep)

    video_only = len(events) - len(rep_map)
    log.info("Will classify %d representative images (%d video-only events)",
             len(images_to_classify), video_only)

    if not images_to_classify:
        log.warning("No images to classify -- nothing to do.")
        return RunResult(
            source=source,
            output=dest_root,
            dry_run=dry_run,
            total_files_scanned=total_files,
            total_events=len(events),
            classified_image_events=0,
            video_only_events=len(events),
            total_files_sorted=0,
            species_counts={},
            review_files=0,
            phase_timings=phase_timings,
            video_matching={
                "video_only_events": len(events),
                "video_matched_nearest": 0,
                "video_matched_minute": 0,
                "video_unmatched": len(events),
            },
            event_key_sources=grouping_source_stats,
        )

    if sharpness and not is_cv2_available():
        log.warning("--sharpest enabled but OpenCV (cv2) is not available; "
                    "falling back to default representative selection.")

    if progress_callback:
        progress_callback(0.10)

    # 3. Load model & run inference (cannot be interrupted mid-inference)
    status("Loading model…")
    load_start = time.perf_counter()
    use_gpu = resolve_use_gpu(device, log)
    model = load_classifier_backend(classifier_backend, log, use_gpu=use_gpu)
    phase_timings["load_model"] = time.perf_counter() - load_start
    if progress_callback:
        progress_callback(0.20)

    status(f"Running inference on {len(images_to_classify)} images…")
    inference_start = time.perf_counter()
    _outer_progress = progress_callback

    def _inference_progress(frac: float):
        if _outer_progress:
            _outer_progress(0.20 + 0.65 * frac)

    predictions = classify_with_backend(
        classifier_backend,
        model,
        images_to_classify,
        country,
        region,
        log,
        cancel_event=cancel_event,
        progress_callback=_inference_progress,
        min_confidence=confidence,
        preview_callback=preview_callback,
    )
    phase_timings["inference"] = time.perf_counter() - inference_start
    if progress_callback:
        progress_callback(0.85)

    check()  # honour cancel after inference completes

    species_seen: dict[str, int] = defaultdict(int)
    for pred in predictions.values():
        lbl = pred.get("prediction", "unknown")
        species_seen[sanitize_label(lbl)] += 1
    log.info("Species detected: %s",
             ", ".join(f"{k} ({v})" for k, v in
                       sorted(species_seen.items(), key=lambda x: -x[1])))

    # 4. Sort files
    status("Copying files…" if not dry_run else "Previewing (dry run)…")
    sort_start = time.perf_counter()
    video_match_stats: dict[str, int] = {}
    dedupe_stats: dict[str, int] = {}
    stats = sort_files(
        events, predictions, rep_map,
        dest_root, confidence, move, dry_run, log,
        subfolders=subfolders,
        sharpness=sharpness,
        dedupe_exact=dedupe_exact,
        video_match_mode=video_match_mode,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
        video_match_stats=video_match_stats,
        dedupe_stats=dedupe_stats,
    )
    phase_timings["sort_files"] = time.perf_counter() - sort_start
    phase_timings["total_pipeline"] = time.perf_counter() - run_start
    log.info(
        "Video matching: video-only=%d, matched-nearest=%d, matched-minute=%d, unmatched=%d",
        video_match_stats.get("video_only_events", 0),
        video_match_stats.get("video_matched_nearest", 0),
        video_match_stats.get("video_matched_minute", 0),
        video_match_stats.get("video_unmatched", 0),
    )

    report_path: Optional[Path] = None
    csv_report_path: Optional[Path] = None

    # 5. Write report
    if not dry_run:
        report_path = write_report(
            dest_root,
            events,
            predictions,
            rep_map,
            stats,
            log,
            phase_timings=phase_timings,
            video_match_stats=video_match_stats,
            grouping_source_stats=grouping_source_stats,
            dedupe_stats=dedupe_stats,
        )
        if report_csv is not None:
            csv_report_path = write_species_csv(
                dest_root=dest_root,
                stats=stats,
                log=log,
                csv_path=report_csv,
            )
        if checkpoint_path:
            completed_now = set(events.keys())
            save_checkpoint(checkpoint_path, completed_before.union(completed_now))
            log.info("Checkpoint updated with %d completed events", len(completed_before.union(completed_now)))
    elif checkpoint_path:
        log.info("Checkpoint not updated during dry run")

    # Summary
    total_sorted = sum(stats.values())
    log.info("")
    log.info("=== SORTING COMPLETE ===")
    log.info("%-36s  %5s", "Species / Category", "Files")
    log.info("%-36s  %5s", "-" * 36, "-----")
    for species, count in sorted(stats.items(), key=lambda x: -x[1]):
        log.info("%-36s  %5d", species, count)
    log.info("%-36s  %5d", "TOTAL", total_sorted)
    log.info("")
    log.info(
        "RUN SUMMARY | files=%d events=%d reps=%d video_only=%d sorted=%d review=%d exif_events=%d mtime_events=%d unmatched_video_only=%d",
        total_files,
        len(events),
        len(rep_map),
        max(len(events) - len(rep_map), 0),
        total_sorted,
        stats.get("Review", 0),
        grouping_source_stats.get("exif_derived_events", 0),
        grouping_source_stats.get("mtime_derived_events", 0),
        video_match_stats.get("video_unmatched", 0),
    )
    log.info("Duplicates skipped (exact hash): %d", dedupe_stats.get("exact_duplicates_skipped", 0))
    log.info(
        "TIMINGS (s) | group=%.2f load=%.2f inference=%.2f sort=%.2f total=%.2f",
        phase_timings.get("group_events", 0.0),
        phase_timings.get("load_model", 0.0),
        phase_timings.get("inference", 0.0),
        phase_timings.get("sort_files", 0.0),
        phase_timings.get("total_pipeline", 0.0),
    )
    log.info("Output: %s", dest_root)

    status(f"Complete — {total_sorted} file{'s' if total_sorted != 1 else ''} sorted")
    if progress_callback:
        progress_callback(1.0)

    return RunResult(
        source=source,
        output=dest_root,
        dry_run=dry_run,
        total_files_scanned=total_files,
        total_events=len(events),
        classified_image_events=len(rep_map),
        video_only_events=max(len(events) - len(rep_map), 0),
        total_files_sorted=total_sorted,
        species_counts=dict(sorted(stats.items(), key=lambda x: -x[1])),
        review_files=stats.get("Review", 0),
        phase_timings=phase_timings,
        video_matching=video_match_stats,
        event_key_sources=grouping_source_stats,
        exact_duplicates_skipped=dedupe_stats.get("exact_duplicates_skipped", 0),
        report_path=report_path,
        csv_report_path=csv_report_path,
        checkpoint_path=checkpoint_path,
    )
