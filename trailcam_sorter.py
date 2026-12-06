"""
Trail Cam Sorter - Identify species with Google SpeciesNet and sort files.

Requirements
------------
    pip install speciesnet customtkinter

Hardware: runs on CPU by default. If an NVIDIA GPU is detected, the app offers
to use it (CUDA) for much faster identification, with automatic CPU fallback if
the GPU can't be initialized. Device choice: GUI 'Processing' dropdown or the
CLI --device flag.

Usage
-----
    python trailcam_sorter.py                        # GUI
    python trailcam_sorter.py "D:\\TrailCam\\June2026"
    python trailcam_sorter.py "D:\\TrailCam\\June2026" --country USA --dry-run
    python trailcam_sorter.py "D:\\TrailCam\\June2026" --use-exif-timestamps
    python trailcam_sorter.py "D:\\TrailCam\\June2026" --confidence 0.5 --move
"""

from __future__ import annotations

import warnings
warnings.filterwarnings("ignore", message="pkg_resources is deprecated")

import argparse
import logging
import sys
import types
from pathlib import Path

from trailcam import (
    config as _config,
    grouping as _grouping,
    gui as _gui,
    inference as _inference,
    pipeline as _pipeline,
    sorting as _sorting,
)
from trailcam.config import *  # noqa: F401,F403
from trailcam.config import (
    __version__,
    _NON_SPECIES_LABELS,
    _PREVIEW_EXTRA_EXCLUDED,
    _as_bool,
    _resolve_mode_color,
)
from trailcam.grouping import *  # noqa: F401,F403
from trailcam.inference import *  # noqa: F401,F403
from trailcam.inference import (
    _resolve_pinned_model,
    _self_invoke_cmd,
)
from trailcam.sorting import *  # noqa: F401,F403
from trailcam.pipeline import *  # noqa: F401,F403
from trailcam.gui import *  # noqa: F401,F403
from trailcam.gui import (
    _QueueHandler,
    _Tooltip,
)

_SUBMODULES = (
    _config,
    _grouping,
    _inference,
    _sorting,
    _pipeline,
    _gui,
)


class _FacadeModule(types.ModuleType):
    """Forward monkeypatches on trailcam_sorter to the owning trailcam.* module."""

    def __setattr__(self, name: str, value) -> None:
        super().__setattr__(name, value)
        for mod in _SUBMODULES:
            if hasattr(mod, name):
                setattr(mod, name, value)


def main():
    # Hidden entry point used by the GUI's safe (subprocess) GPU probe. Kept
    # before argparse so it works identically as a script or a frozen exe.
    if len(sys.argv) == 2 and sys.argv[1] == "--cuda-probe":
        try:
            import torch
            ok = bool(torch.cuda.is_available())
        except Exception:
            ok = False
        sys.exit(0 if ok else 1)

    # No arguments → launch GUI
    if len(sys.argv) == 1:
        TrailCamGUI().run()
        return

    parser = argparse.ArgumentParser(
        description="Sort trail-cam photos & videos into species subfolders "
                    "using Google SpeciesNet.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("source", help="Folder containing trail-cam images/videos.")
    parser.add_argument("-o", "--output", default=str(Path.home() / "TrailCamAnimals"),
                        help="Destination root.  Default: ~/TrailCamAnimals")
    parser.add_argument("-c", "--confidence", type=float, default=None,
                        help="Minimum confidence threshold (0-1). Overrides --confidence-profile.")
    parser.add_argument(
        "--confidence-profile",
        choices=tuple(CONFIDENCE_PROFILES.keys()),
        default="balanced",
        help="Confidence preset: conservative=0.60, balanced=0.40 (default), recall=0.25",
    )
    parser.add_argument("--country", default=None,
                        help="ISO 3166-1 alpha-3 country code (e.g. USA)")
    parser.add_argument("--region", default=None,
                        help="US state abbreviation (e.g. VA) — only applies when country=USA")
    parser.add_argument("--move", action="store_true",
                        help="Move files instead of copying.")
    parser.add_argument("--no-subfolders", action="store_true",
                        help="Put all files flat in the output folder instead of species subfolders.")
    parser.add_argument("--no-recursive", action="store_true",
                        help="Scan only the top-level source folder; ignore subfolders.")
    parser.add_argument("--sharpest", action="store_true",
                        help="Score burst images for sharpness and copy only the sharpest frame. "
                             "Videos are always included. Default: off.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview without touching files.")
    parser.add_argument("--video-match-mode", choices=VIDEO_MATCH_MODES, default="nearest",
                        help="Video-only matching strategy: nearest (default) or minute (legacy behavior).")
    parser.add_argument("--classifier-backend", choices=CLASSIFIER_BACKENDS, default="speciesnet",
                        help="Classifier backend implementation (default: speciesnet).")
    parser.add_argument("--use-exif-timestamps", action="store_true", dest="use_exif_timestamps",
                        help="Use EXIF/modified-time fallback for non-standard filenames (recommended, default: on).")
    parser.add_argument("--no-exif-timestamps", action="store_false", dest="use_exif_timestamps",
                        help="Advanced: disable fallback and require strict timestamp-style filenames only.")
    parser.add_argument("--report-csv", default=None,
                        help="Optional path to write species/category counts CSV.")
    parser.add_argument("--dedupe-exact", action="store_true",
                        help="Skip exact duplicate files based on content hash.")
    parser.add_argument("--event-window-seconds", type=int, default=0,
                        help="Merge adjacent timestamp events within this gap in seconds (default: 0, disabled).")
    parser.add_argument("--device", choices=DEVICE_CHOICES, default="auto",
                        help="Processing device: auto (GPU if usable, else CPU; default), "
                             "cpu, or gpu (NVIDIA/CUDA).")
    parser.add_argument("--checkpoint-file", default=None,
                        help="Optional checkpoint JSON path for completed event keys.")
    parser.add_argument("--resume-from-checkpoint", action="store_true",
                        help="Skip events already listed in --checkpoint-file.")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    parser.set_defaults(use_exif_timestamps=True)
    args = parser.parse_args()

    if args.country:
        args.country = args.country.strip().upper()

    if args.region and (args.country or "") != "USA":
        parser.error("--region requires --country USA")

    if args.confidence is not None and not (0.0 <= args.confidence <= 1.0):
        parser.error("--confidence must be between 0 and 1")
    if args.event_window_seconds < 0:
        parser.error("--event-window-seconds must be >= 0")

    confidence_threshold = resolve_confidence_threshold(
        confidence=args.confidence,
        profile=args.confidence_profile,
    )

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(format=LOG_FMT, level=level, stream=sys.stdout)
    log = logging.getLogger("trailcam_sorter")
    if args.confidence is None:
        log.info(
            "Using confidence profile '%s' (threshold %.2f)",
            args.confidence_profile,
            confidence_threshold,
        )
    else:
        log.info("Using explicit confidence threshold %.2f", confidence_threshold)

    # COUNTRY_CODES is a convenience subset, not the full ISO 3166-1 set that
    # SpeciesNet accepts, so warn (don't fail) on unrecognized codes — this
    # catches typos like 'US' for 'USA' without rejecting valid unlisted codes.
    if args.country and args.country not in COUNTRY_CODES:
        log.warning(
            "Country '%s' is not a recognized ISO 3166-1 alpha-3 code; "
            "predictions may not be geofenced as expected.",
            args.country,
        )

    source = Path(args.source).resolve()
    if not source.is_dir():
        log.error("Source folder not found: %s", source)
        sys.exit(1)

    dest_root = Path(args.output).resolve()
    try:
        check_dest_not_a_file(dest_root)
        check_dest_not_in_source(source, dest_root)
    except ValueError as e:
        log.error("%s", e)
        sys.exit(1)

    run_sort(
        source=source,
        dest_root=dest_root,
        confidence=confidence_threshold,
        country=args.country,
        region=args.region,
        move=args.move,
        dry_run=args.dry_run,
        verbose=args.verbose,
        log=log,
        subfolders=not args.no_subfolders,
        sharpness=args.sharpest,
        classifier_backend=args.classifier_backend,
        dedupe_exact=args.dedupe_exact,
        video_match_mode=args.video_match_mode,
        use_exif_timestamps=args.use_exif_timestamps,
        recursive=not args.no_recursive,
        device=args.device,
        event_window_seconds=args.event_window_seconds,
        report_csv=Path(args.report_csv).resolve() if args.report_csv else None,
        checkpoint_path=Path(args.checkpoint_file).resolve() if args.checkpoint_file else None,
        resume_from_checkpoint=args.resume_from_checkpoint,
    )


if __name__ == "__main__":
    main()


if __name__ != "__main__":
    sys.modules[__name__].__class__ = _FacadeModule
