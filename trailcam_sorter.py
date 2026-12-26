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
import csv
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal, Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

__version__ = "1.4.3"

# Amber accent used to signal a pending cancel (progress bar + status text).
# Status accents, as (light, dark) so they re-theme with appearance mode.
WARN_AMBER = ("#b8791f", "#d4912f")
# Red accent used for the error banner on the summary card.
ERROR_RED = ("#b23b3b", "#c0392b")

# ---------------------------------------------------------------------------
# Theme — every color is a (light, dark) tuple. CustomTkinter resolves these
# against the active appearance mode and re-resolves all CTk widgets live when
# ctk.set_appearance_mode() is called, so the light/dark toggle needs no
# per-widget bookkeeping. Raw-tk widgets (the tooltip) use _resolve_mode_color.
# ---------------------------------------------------------------------------
THEME = {
    # role:          (light,      dark)
    "bg":           ("#f4f6f9",  "#0f1115"),
    "surface":      ("#fbfcfe",  "#15181f"),
    "input":        ("#ffffff",  "#1f232d"),
    "border":       ("#e2e6ee",  "#232733"),
    "accent":       ("#16a34a",  "#4ade80"),
    "accent_hi":    ("#15803d",  "#37c46f"),
    "text":         ("#1c2230",  "#e6e9ef"),
    "dim":          ("#5a6675",  "#8a93a3"),
    "muted":        ("#8a93a3",  "#5b6675"),
    "cancel":       ("#b23b3b",  "#7a2222"),
    "cancel_hi":    ("#922f2f",  "#5a1818"),
    "close_hi":     ("#e8ecf3",  "#2d3d50"),
    "header":       ("#ffffff",  "#0f1115"),
    "header_title": ("#15803d",  "#c8e8d0"),
    "header_sub":   ("#6b8a72",  "#3a6050"),
    "log_text":     ("#16a34a",  "#6aab85"),
    # Text that sits ON a filled accent surface (buttons): dark on the bright
    # dark-mode green, white on the deeper light-mode green.
    "on_accent":    ("#ffffff",  "#06210f"),
    # Selected tab fill — a shade that keeps the shared (silvery/dark) tab text
    # legible in each mode (bright green + dark text in light; forest green +
    # light text in dark).
    "tab_selected": ("#4ade80",  "#2d7d52"),
    "tab_sel_hover":("#37c46f",  "#37965f"),
    "warn":         WARN_AMBER,
    "error":        ERROR_RED,
}


def _resolve_mode_color(value, mode=None):
    """Pick the matching element of a (light, dark) tuple for raw-tk widgets.

    CTk widgets resolve tuples themselves; raw tkinter (the tooltip) cannot, so
    it calls this with the current ctk.get_appearance_mode(). Plain strings are
    mode-independent and returned unchanged.
    """
    if isinstance(value, (tuple, list)) and len(value) == 2:
        if mode is None:
            import customtkinter as ctk
            mode = ctk.get_appearance_mode()
        return value[0] if str(mode).lower() == "light" else value[1]
    return value


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}

COUNTRY_CODES = [
    "", "USA", "AUS", "BRA", "CAN", "CHN", "DEU", "FIN", "FRA",
    "GBR", "IND", "JPN", "KEN", "MEX", "NOR", "NZL", "SWE", "TZA", "ZAF",
]

US_STATES = [
    "", "AK", "AL", "AR", "AZ", "CA", "CO", "CT", "DC", "DE",
    "FL", "GA", "HI", "IA", "ID", "IL", "IN", "KS", "KY", "LA",
    "MA", "MD", "ME", "MI", "MN", "MO", "MS", "MT", "NC", "ND",
    "NE", "NH", "NJ", "NM", "NV", "NY", "OH", "OK", "OR", "PA",
    "RI", "SC", "SD", "TN", "TX", "UT", "VA", "VT", "WA", "WI",
    "WV", "WY",
]
VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv"}
ALL_EXTS = IMAGE_EXTS | VIDEO_EXTS
VIDEO_MATCH_MAX_GAP_SECONDS = 60
VIDEO_MATCH_MODES = ("nearest", "minute")
# Holding folders for files with no identified animal. Always real subfolders,
# even in flat-output mode, so they never mix with identified photos.
BLANK_FOLDER = "Blank"
UNMATCHED_VIDEO_FOLDER = "Unmatched Videos"
CLASSIFIER_BACKENDS = ("speciesnet",)
# Processing-device preference. 'auto' = use the GPU if usable, else CPU.
DEVICE_CHOICES = ("auto", "cpu", "gpu")
EXIF_DATETIME_TAGS = ("DateTimeOriginal", "DateTimeDigitized", "DateTime")
EVENT_KEY_SOURCE_FILENAME = "filename"
EVENT_KEY_SOURCE_EXIF = "exif"
EVENT_KEY_SOURCE_MTIME = "mtime"
CONFIDENCE_PROFILES = {
    "conservative": 0.60,
    "balanced": 0.40,
    "recall": 0.25,
}

# Matches: 20240615_083012.jpg, 20240615_083012_1.jpg, 20240615_083012_2.mp4
EVENT_PATTERN = re.compile(
    r"^(\d{8}_\d{6})"       # base timestamp  (group 1)
    r"(?:_(\d+))?"           # optional variant (group 2)
    r"(\.\w+)$",             # extension        (group 3)
    re.IGNORECASE,
)

LOG_FMT = "%(asctime)s  %(levelname)-8s  %(message)s"
LOG_FMT_SHORT = "%(asctime)s  %(message)s"

CONFIG_PATH = Path.home() / ".trailcam_sorter.json"
# Longest side (px) kept for live-preview images; the UI scales down to fit.
PREVIEW_MAX_SIDE = 1600
INFERENCE_BATCH_SIZE = 50


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(data: dict):
    try:
        existing = load_config()
        existing.update(data)
        CONFIG_PATH.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    except Exception:
        pass

def _as_bool(value, default: bool) -> bool:
    """Coerce a possibly hand-edited/legacy config value to bool."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def resolve_startup_settings(config: dict) -> dict:
    """Map a loaded config dict to concrete GUI field values.

    Applies defaults for missing keys, forces move/dry_run off, clamps
    confidence into the slider's 0.1-0.9 range, and clears region when
    country is not USA. Returns a dict keyed by the persisted config-key
    names, plus ``move`` and ``dry_run`` set to False so the GUI can
    initialize every var from one dict.
    """
    config = config if isinstance(config, dict) else {}

    try:
        confidence = float(config.get("confidence", 0.4))
        confidence = min(0.9, max(0.1, confidence))
    except (TypeError, ValueError):
        confidence = 0.4

    country = str(config.get("country", "") or "")
    region = str(config.get("region", "") or "")
    if country != "USA":
        region = ""

    theme = str(config.get("theme", "dark")).lower()
    if theme not in ("light", "dark"):
        theme = "dark"

    # "" means undecided — the GUI will detect hardware and prompt on first run.
    device = str(config.get("device", "") or "").lower()
    if device not in DEVICE_CHOICES:
        device = ""

    return {
        "last_source": str(config.get("last_source", "") or ""),
        "last_output": str(config.get("last_output")
                           or (Path.home() / "TrailCamAnimals")),
        "recursive": _as_bool(config.get("recursive"), True),
        "country": country,
        "region": region,
        "confidence": confidence,
        "theme": theme,
        "species_subfolders": _as_bool(config.get("species_subfolders"), True),
        "sharpness": _as_bool(config.get("sharpness"), False),
        "exif_fallback": _as_bool(config.get("exif_fallback"), True),
        "dedupe_exact": _as_bool(config.get("dedupe_exact"), False),
        "write_csv": _as_bool(config.get("write_csv"), False),
        "device": device,
        # Action toggles always start in the safe state, never persisted.
        "move": False,
        "dry_run": False,
    }


def display_path(p: str) -> str:
    """Normalize a path string to native separators for display in the GUI.

    The file dialog returns forward slashes on Windows while config-derived
    defaults use backslashes; normalizing keeps the Source/Output fields
    consistent. Empty strings pass through unchanged.
    """
    return os.path.normpath(p) if p else p


def fit_preview_size(img_w: int, img_h: int, box_w: int, box_h: int) -> tuple[int, int]:
    """Largest size that fits an img_w x img_h image inside box_w x box_h,
    keeping aspect ratio and never enlarging past the image's own size."""
    if img_w <= 0 or img_h <= 0 or box_w <= 0 or box_h <= 0:
        return max(1, img_w), max(1, img_h)
    scale = min(box_w / img_w, box_h / img_h, 1.0)
    return max(1, round(img_w * scale)), max(1, round(img_h * scale))


def load_checkpoint(checkpoint_path: Path) -> set[str]:
    """Load completed event keys from a checkpoint file."""
    if not checkpoint_path.is_file():
        return set()
    try:
        payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        keys = payload.get("completed_event_keys", []) if isinstance(payload, dict) else []
        return {str(k) for k in keys}
    except Exception:
        return set()


def save_checkpoint(checkpoint_path: Path, event_keys: set[str]):
    """Persist completed event keys to a checkpoint file."""
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated": datetime.now().isoformat(),
        "completed_event_keys": sorted(event_keys),
        "count": len(event_keys),
    }
    checkpoint_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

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


def format_run_summary(result: "RunResult") -> dict:
    """Convert a RunResult into a render-ready structure for the GUI summary card.

    Keeps the card a dumb renderer. Tolerates the empty / video-only early-return
    RunResults whose phase_timings lack 'inference'/'total_pipeline'.
    """
    rows = sorted(result.species_counts.items(), key=lambda kv: -kv[1])
    total_time = result.phase_timings.get("total_pipeline", 0.0)
    inference_time = result.phase_timings.get("inference", 0.0)
    timing = f"time: {round(total_time)}s (inference {round(inference_time)}s)"

    reports: list[str] = []
    if result.report_path:
        reports.append(Path(result.report_path).name)
    if result.csv_report_path:
        reports.append(Path(result.csv_report_path).name)

    notes: list[str] = []
    blanks = result.species_counts.get(BLANK_FOLDER, 0)
    unmatched = result.species_counts.get(UNMATCHED_VIDEO_FOLDER, 0)
    if blanks or unmatched:
        notes.append(
            f"no animal identified: {blanks} blank, {unmatched} unmatched video — worth a quick look"
        )
    if result.already_sorted_skipped:
        notes.append(f"already in output, not copied again: {result.already_sorted_skipped}")
    if result.exact_duplicates_skipped:
        notes.append(f"exact duplicates skipped: {result.exact_duplicates_skipped}")

    banner = ("dry_run", "DRY RUN — no files were moved.") if result.dry_run else None

    return {
        "rows": rows,
        "total": result.total_files_sorted,
        "timing": timing,
        "reports": reports,
        "notes": notes,
        "banner": banner,
        "output": str(result.output),
    }


def open_in_file_manager(path: Path) -> None:
    """Open a folder in the OS file manager.

    Raises ValueError if `path` is not an existing directory (the tested
    contract). A missing launcher or non-zero exit is logged and ignored so it
    never crashes the GUI.
    """
    if not path.is_dir():
        raise ValueError(f"Not a directory: {path}")
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]  # Windows only
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except (OSError, ValueError) as e:
        logging.getLogger("trailcam_sorter").warning(
            "Could not open folder %s: %s", path, e
        )


def parse_event_key_timestamp(event_key: str) -> Optional[datetime]:
    """Parse event key like 20240615_083012 into a datetime."""
    try:
        return datetime.strptime(event_key, "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def resolve_confidence_threshold(
    confidence: Optional[float],
    profile: str = "balanced",
) -> float:
    """Resolve confidence threshold from explicit value or named profile."""
    if confidence is not None:
        return confidence
    return CONFIDENCE_PROFILES.get(profile, CONFIDENCE_PROFILES["balanced"])


# ---------------------------------------------------------------------------
# SpeciesNet wrapper
# ---------------------------------------------------------------------------

def detect_nvidia_gpu(timeout: float = 3.0) -> Optional[str]:
    """Return a short 'name, VRAM' description of the first NVIDIA GPU, or None.

    Uses nvidia-smi only, which queries the driver without initializing the CUDA
    runtime — so unlike torch.cuda it cannot hang on a broken setup and is safe
    to call on the UI thread.
    """
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    lines = [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()]
    return lines[0] if lines else None


def _self_invoke_cmd(extra: list[str]) -> list[str]:
    """Command that re-invokes this program with extra args, working both as a
    PyInstaller-frozen exe and as a plain `python trailcam_sorter.py` run."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *extra]
    return [sys.executable, os.path.abspath(__file__), *extra]


def probe_cuda_usable(timeout: float = 180.0) -> bool:
    """Return True if torch can actually use a CUDA GPU.

    Runs the check in an isolated subprocess (via the hidden --cuda-probe entry
    point) so a hanging or crashing CUDA/driver init is killed by the timeout
    instead of freezing the caller — the failure mode that originally forced
    CPU-only. Safe to call from a background thread.

    The timeout is generous (180 s) because the very first launch of a freshly
    installed GPU build can be slow: Windows Defender scans the ~4 GB of bundled
    CUDA DLLs on first load, so `import torch` alone can take tens of seconds.
    A tight timeout here would wrongly fall back to CPU on first run.
    """
    try:
        r = subprocess.run(
            _self_invoke_cmd(["--cuda-probe"]),
            capture_output=True, timeout=timeout,
        )
        return r.returncode == 0
    except Exception:
        return False


def resolve_use_gpu(device: str, log: logging.Logger) -> bool:
    """Resolve a device preference ('auto' | 'gpu' | 'cpu') to a concrete yes/no.

    'cpu'/'gpu' are taken at face value (the GUI resolves 'auto' to a concrete
    choice up front via the safe subprocess probe). 'auto' here probes torch
    in-process, which is fine for the CLI — a hang is interruptible with Ctrl-C.
    """
    device = (device or "cpu").lower()
    if device == "cpu":
        return False
    if device == "gpu":
        return True
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


# SpeciesNet weights on the Addax HuggingFace mirror, pinned to an exact commit.
# To adopt a newer upstream model, update the revision (and verify info.json's
# "version") in a release — never track the moving "main" branch.
MODEL_HF_REPO = "Addax-Data-Science/SPECIESNET-v4-0-2-A"
MODEL_HF_REVISION = "49bfed106dee7995fb96d22ebbcfd5fd91edf036"  # v4.0.2a


def _resolve_pinned_model(log: logging.Logger) -> Path:
    """Return the local folder holding the pinned SpeciesNet files.

    Uses the local cache when the pinned snapshot is complete (no network
    call); otherwise downloads it, resuming any partial download.
    """
    from huggingface_hub import snapshot_download

    try:
        local = Path(snapshot_download(
            MODEL_HF_REPO, revision=MODEL_HF_REVISION, local_files_only=True,
        ))
        info = json.loads((local / "info.json").read_text(encoding="utf-8"))
        if (local / info["classifier"]).is_file():
            log.info("Using cached SpeciesNet %s", info.get("version", "?"))
            return local
    except Exception:
        pass  # not cached, or incomplete — fall through to download

    log.info("Downloading SpeciesNet v4.0.2a via HuggingFace (no account needed)")
    return Path(snapshot_download(MODEL_HF_REPO, revision=MODEL_HF_REVISION))


def load_model(log: logging.Logger, use_gpu: bool = False):
    log.info("Loading SpeciesNet model (first run downloads ~1 GB of weights)...")
    t0 = time.time()

    # Intercept tqdm progress bars so kagglehub/huggingface download speed and
    # progress are visible in the Log tab instead of silently hanging.
    # kagglehub imports `from tqdm import tqdm` at module load time, so patching
    # tqdm.tqdm and tqdm.auto.tqdm is not enough — we must also patch the class
    # itself in-place (replace __init__ and update on the real class) so that
    # already-bound references pick up the hook too.
    _real_tqdm_init = None
    _real_tqdm_update = None
    try:
        import tqdm as _tqdm_mod

        _real_tqdm = _tqdm_mod.tqdm
        _real_tqdm_init = _real_tqdm.__init__
        _real_tqdm_update = _real_tqdm.update
        _last_logged: list[float] = [0.0]  # mutable cell for closure

        def _patched_init(self, *args, **kwargs):
            import sys as _sys
            # PyInstaller GUI apps have sys.stderr=None; redirect tqdm to a
            # no-op stream so it doesn't crash on write.
            if kwargs.get("file") is None and not getattr(_sys, "stderr", None):
                kwargs["file"] = open(os.devnull, "w")  # noqa: WPS515
                kwargs.setdefault("disable", True)
            _real_tqdm_init(self, *args, **kwargs)
            total = getattr(self, "total", None) or 0
            if total >= 1_048_576:  # only log files >= 1 MB
                log.info(
                    "Downloading model file: %.0f MB total",
                    total / 1_048_576,
                )

        def _patched_update(self, n=1):
            try:
                _real_tqdm_update(self, n)
            except Exception:
                pass
            import time as _time
            now = _time.monotonic()
            if now - _last_logged[0] >= 5.0 and (getattr(self, "total", None) or 0) >= 1_048_576:
                pct = 100.0 * self.n / self.total
                mb_done = self.n / 1_048_576
                mb_total = self.total / 1_048_576
                rate_mb = (self.format_dict.get("rate") or 0) / 1_048_576
                log.info(
                    "  Download: %.0f / %.0f MB (%.0f%%) — %.2f MB/s",
                    mb_done, mb_total, pct, rate_mb,
                )
                _last_logged[0] = now

        _real_tqdm.__init__ = _patched_init
        _real_tqdm.update = _patched_update
        _tqdm_mod.auto.tqdm = _real_tqdm
    except Exception:
        pass  # tqdm not available; silent fallback

    # Also intercept plain requests.get so the detector weights download
    # (which speciesnet fetches via raw requests, not tqdm) shows progress.
    # NOTE: this is a process-wide monkeypatch of requests.get, restored in the
    # finally block below. It is safe only because load_model runs on the single
    # sort worker thread and nothing else issues HTTP during model load. If a
    # second concurrent thread ever needs requests during this window, scope the
    # patch (e.g. thread-local) rather than patching the module global.
    _real_requests_get = None
    try:
        import requests as _requests

        _real_requests_get = _requests.get

        def _progress_get(url, **kwargs):
            resp = _real_requests_get(url, **kwargs)
            if not kwargs.get("stream"):
                return resp
            total = int(resp.headers.get("content-length", 0))
            if total > 10_485_760:  # only log for files >10 MB
                log.info("Downloading %s (%.0f MB)...", url.split("/")[-1], total / 1_048_576)
            orig_iter = resp.iter_content

            def _logged_iter_content(chunk_size=1):
                import time as _time
                downloaded = 0
                last_logged = 0.0
                for chunk in orig_iter(chunk_size=chunk_size):
                    downloaded += len(chunk)
                    now = _time.monotonic()
                    if total and now - last_logged >= 5.0:
                        log.info(
                            "  Download: %.0f / %.0f MB (%.0f%%)",
                            downloaded / 1_048_576,
                            total / 1_048_576,
                            100.0 * downloaded / total,
                        )
                        last_logged = now
                    yield chunk

            resp.iter_content = _logged_iter_content
            return resp

        _requests.get = _progress_get
    except Exception:
        pass

    try:
        import os as _os
        # Select the processing device by gating GPU visibility. This must be set
        # before speciesnet/torch are imported below, since torch reads it once at
        # import. CPU mode (the default) also sidesteps GPU-probe hangs seen on
        # some driver setups — the original reason this was forced CPU-only.
        _os.environ["CUDA_VISIBLE_DEVICES"] = "0" if use_gpu else "-1"
        # Suppress HuggingFace Windows symlink warning (cosmetic only).
        _os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

        # Always download from the HuggingFace mirror. speciesnet's built-in
        # DEFAULT_MODEL points at Kaggle, which now requires an API key/account
        # to download — that is what caused the original first-run hang. The
        # Addax HuggingFace mirror needs no account.
        #
        # We resolve the files ourselves at a pinned commit and hand speciesnet
        # the local folder. Letting speciesnet resolve "hf:<repo>" tracks the
        # repo's latest commit, so any upstream push (even a README edit)
        # re-downloads ~500 MB into a new snapshot folder and could silently
        # swap the model under users. Pinning keeps every install on the same
        # files and lets cached runs skip the network entirely.
        from speciesnet import SpeciesNet
        model_dir = _resolve_pinned_model(log)
        model = SpeciesNet(str(model_dir))

        # Report the device actually in use so a silent CPU fallback is visible.
        try:
            import torch as _torch
            if use_gpu and _torch.cuda.is_available():
                log.info("Inference device: GPU — %s", _torch.cuda.get_device_name(0))
            else:
                if use_gpu:
                    log.warning("GPU requested but CUDA is unavailable; running on CPU.")
                log.info("Inference device: CPU")
        except Exception:
            log.info("Inference device: CPU")
    finally:
        # Restore real tqdm methods and requests.get so nothing else is affected
        try:
            if _real_tqdm_init is not None:
                _real_tqdm.__init__ = _real_tqdm_init
                _real_tqdm.update = _real_tqdm_update
        except Exception:
            pass
        try:
            if _real_requests_get is not None:
                import requests as _requests
                _requests.get = _real_requests_get
        except Exception:
            pass

    log.info("Model ready in %.1f s", time.time() - t0)
    return model


# Labels that never represent an identified wild species (matched against the
# sanitized, lower-cased most-specific label part).
_NON_SPECIES_LABELS = {"blank", "unknown", "animal", "no cv result"}
# Additionally suppressed from the live preview only: people and vehicles are
# valid sort categories with their own folders, but should not be shown as the
# preview's representative "confident wild animal".
_PREVIEW_EXTRA_EXCLUDED = {"human", "person", "vehicle"}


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


def classify_images(
    model,
    image_paths: list[Path],
    country: Optional[str],
    region: Optional[str],
    log: logging.Logger,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[float], None]] = None,
    min_confidence: float = 0.0,
    preview_callback: Optional[Callable[[dict], None]] = None,
) -> dict[str, dict]:
    """Run SpeciesNet on representative images in cancellable batches.

    Processes image_paths in chunks of INFERENCE_BATCH_SIZE. Between chunks it
    honours cancel_event (raising Cancelled) and reports the fraction of images
    classified so far via progress_callback. Returns {filepath_str: prediction}.
    """
    total = len(image_paths)
    log.info("Running SpeciesNet on %d images...", total)
    t0 = time.time()

    lookup: dict[str, dict] = {}
    done = 0
    for start in range(0, total, INFERENCE_BATCH_SIZE):
        if cancel_event and cancel_event.is_set():
            raise Cancelled()
        chunk = image_paths[start:start + INFERENCE_BATCH_SIZE]
        instances = [{"filepath": str(p)} for p in chunk]
        kwargs: dict = {"instances_dict": {"instances": instances}}
        if country:
            kwargs["country"] = country
        if region:
            kwargs["admin1_region"] = region
        results = model.predict(**kwargs)
        batch_preds = results.get("predictions", [])
        for pred in batch_preds:
            lookup[pred["filepath"]] = pred
        if preview_callback is not None:
            candidate = select_preview_candidate(batch_preds, min_confidence)
            if candidate is not None:
                preview_callback(candidate)
        done += len(chunk)
        if progress_callback:
            progress_callback(done / total if total else 1.0)

    elapsed = time.time() - t0
    log.info("Inference done in %.1f s  (%.2f s/image)",
             elapsed, elapsed / max(total, 1))
    return lookup


def load_classifier_backend(backend: str, log: logging.Logger, use_gpu: bool = False):
    """Load the configured classifier backend."""
    if backend == "speciesnet":
        return load_model(log, use_gpu=use_gpu)
    raise ValueError(f"Unsupported classifier backend: {backend}")


def classify_with_backend(
    backend: str,
    model,
    image_paths: list[Path],
    country: Optional[str],
    region: Optional[str],
    log: logging.Logger,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[float], None]] = None,
    min_confidence: float = 0.0,
    preview_callback: Optional[Callable[[dict], None]] = None,
) -> dict[str, dict]:
    """Dispatch classification to the configured backend implementation."""
    if backend == "speciesnet":
        return classify_images(
            model, image_paths, country, region, log,
            cancel_event=cancel_event,
            progress_callback=progress_callback,
            min_confidence=min_confidence,
            preview_callback=preview_callback,
        )
    raise ValueError(f"Unsupported classifier backend: {backend}")


# ---------------------------------------------------------------------------
# File mover / copier
# ---------------------------------------------------------------------------

class Cancelled(Exception):
    pass


@dataclass
class RunResult:
    source: Path
    output: Path
    dry_run: bool
    total_files_scanned: int
    total_events: int
    classified_image_events: int
    video_only_events: int
    total_files_sorted: int
    species_counts: dict[str, int]
    review_files: int
    phase_timings: dict[str, float]
    video_matching: dict[str, int]
    event_key_sources: dict[str, int]
    exact_duplicates_skipped: int = 0
    already_sorted_skipped: int = 0
    report_path: Optional[Path] = None
    csv_report_path: Optional[Path] = None
    checkpoint_path: Optional[Path] = None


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


def is_already_copied(src: Path, dst: Path, sample: int = 64 * 1024) -> bool:
    """Return True when ``dst`` already holds the same content as ``src``.

    Copies keep the original's modified time, so a match on size and time plus
    the first and last ``sample`` bytes is accepted without reading whole
    videos. Same size but a different time falls back to a full hash.
    """
    try:
        a, b = src.stat(), dst.stat()
        if a.st_size != b.st_size:
            return False
        if abs(a.st_mtime - b.st_mtime) <= 2:  # FAT/exFAT cards store 2 s steps
            with src.open("rb") as fa, dst.open("rb") as fb:
                if fa.read(sample) != fb.read(sample):
                    return False
                tail = max(0, a.st_size - sample)
                fa.seek(tail)
                fb.seek(tail)
                return fa.read(sample) == fb.read(sample)
    except OSError:
        return False
    digest = compute_file_sha256(src)
    return digest is not None and digest == compute_file_sha256(dst)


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

    Blank predictions go to Blank/. Low-confidence/unknown go to Review/.
    Files already present in the output from an earlier run are not copied again.
    Video-only events are matched by the selected strategy:
    - nearest: nearest confidently classified image event within VIDEO_MATCH_MAX_GAP_SECONDS
    - minute: legacy minute-bucket matching
    Videos with no match go to Unmatched Videos/.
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
    already_sorted = 0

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
                    log.debug("Event %s: video-only, no image match within same minute", event_key)
                else:
                    log.debug(
                        "Event %s: video-only, no image match within %d seconds",
                        event_key,
                        VIDEO_MATCH_MAX_GAP_SECONDS,
                    )
                species_name = UNMATCHED_VIDEO_FOLDER
        else:
            pred = predictions.get(str(rep), {})
            label = pred.get("prediction", "")
            score = pred.get("prediction_score", 0.0) or 0.0
            species_name = sanitize_label(label) if label else ""

            if species_name.lower() == "blank":
                log.debug("Event %s: blank prediction", event_key)
                species_name = BLANK_FOLDER
            elif not is_confident_species(label, score, min_confidence):
                log.debug("Event %s: score %.3f label '%s' -> Review",
                          event_key, score, label)
                species_name = "Review"

        date_str = f"{event_key[:4]}-{event_key[4:6]}-{event_key[6:8]}"
        time_str = f"{event_key[9:11]}-{event_key[11:13]}-{event_key[13:15]}"
        holding = species_name in (BLANK_FOLDER, UNMATCHED_VIDEO_FOLDER)
        target_dir = dest_root / species_name if subfolders or holding else dest_root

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
            in_output = False
            while True:
                if str(dst) not in reserved_destinations:
                    if not dst.exists():
                        break
                    if is_already_copied(f, dst):
                        in_output = True
                        break
                dst = target_dir / f"{stem}_{i2}{ext}"
                i2 += 1
            reserved_destinations.add(str(dst))
            if in_output:
                already_sorted += 1
                log.debug("Already in output: %s  ->  %s/%s", f.name, species_name, dst.name)
                continue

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
        dedupe_stats.update({
            "exact_duplicates_skipped": duplicates_skipped,
            "already_sorted_skipped": already_sorted,
        })

    return dict(stats)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Core processing (called by both GUI and CLI)
# ---------------------------------------------------------------------------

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

    if sharpness and not is_cv2_available():
        log.warning("--sharpest enabled but OpenCV (cv2) is not available; "
                    "falling back to default representative selection.")

    if progress_callback:
        progress_callback(0.10)

    # 3. Load model & run inference (cannot be interrupted mid-inference)
    predictions: dict[str, dict] = {}
    if images_to_classify:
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
    else:
        log.warning("No photos to identify; videos go to %s/", UNMATCHED_VIDEO_FOLDER)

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
    log.info("Already in output, not copied again: %d", dedupe_stats.get("already_sorted_skipped", 0))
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
        already_sorted_skipped=dedupe_stats.get("already_sorted_skipped", 0),
        report_path=report_path,
        csv_report_path=csv_report_path,
        checkpoint_path=checkpoint_path,
    )


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class _QueueHandler(logging.Handler):
    """Logging handler that pushes formatted records into a queue."""
    def __init__(self, q: queue.Queue):
        super().__init__()
        self.q = q

    def emit(self, record):
        self.q.put(("log", self.format(record)))


class _Tooltip:
    """Lightweight hover tooltip for a Tk/CTk widget — no external dependency.

    Shows a borderless popup after a short delay when the cursor enters the
    widget; hides it on leave or click. Colours mirror the _build_ui palette
    (INNER / TEXT / SEP).
    """

    def __init__(self, widget, text: str, *, delay: int = 400, wraplength: int = 260,
                 bg=THEME["input"], fg=THEME["text"], border=THEME["border"]):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.wraplength = wraplength
        self.bg = bg
        self.fg = fg
        self.border = border
        self._after_id = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self):
        if self._tip is not None or not self.text:
            return
        import tkinter as tk
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self._tip = tk.Toplevel(self.widget)
        self._tip.wm_overrideredirect(True)
        self._tip.wm_geometry(f"+{x}+{y}")
        tk.Label(
            self._tip, text=self.text, justify="left",
            bg=_resolve_mode_color(self.bg), fg=_resolve_mode_color(self.fg),
            wraplength=self.wraplength,
            font=("Segoe UI", 9), bd=0, relief="flat",
            highlightbackground=_resolve_mode_color(self.border),
            highlightthickness=1,
            padx=8, pady=5,
        ).pack()

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class TrailCamGUI:
    def __init__(self):
        import customtkinter as ctk
        self.ctk = ctk

        self._theme_mode = resolve_startup_settings(load_config())["theme"]
        ctk.set_appearance_mode(self._theme_mode)
        ctk.set_default_color_theme("blue")

        self.root = ctk.CTk()
        self.root.title(f"TrailCam Sorter v{__version__}")
        self.root.geometry("820x720")
        self.root.resizable(True, True)
        self.root.minsize(680, 500)
        self.root.configure(fg_color=THEME["bg"])

        self._q: queue.Queue = queue.Queue()
        self._running = False
        self._busy = False
        self._anim_tick = 0.0
        self._cancel_event = threading.Event()
        # Live-preview state (reset each run in _on_run).
        self._auto_switching = False
        self._preview_shown = False
        self._user_switched_tabs = False
        self._preview_ctkimage = None
        self._preview_resize_job = None
        # Last usable preview area (logical px); a fallback for when the
        # Preview tab isn't laid out yet (e.g. first image arrives off-tab).
        self._preview_box = (560, 320)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_ui()
        # After the window is up, offer GPU on first run if hardware is present.
        self.root.after(400, self._maybe_prompt_gpu)

    def _build_ui(self):
        ctk = self.ctk
        self._settings = resolve_startup_settings(load_config())

        BG       = THEME["bg"]
        CARD     = THEME["surface"]
        INNER    = THEME["input"]
        HDR      = THEME["header"]
        GREEN    = THEME["accent"]
        GREEN_H  = THEME["accent_hi"]
        CANCEL   = THEME["cancel"]
        CANCEL_H = THEME["cancel_hi"]
        CLOSE_H  = THEME["close_hi"]
        TEXT     = THEME["text"]
        DIM      = THEME["dim"]
        MUTED    = THEME["muted"]
        SEP      = THEME["border"]
        # Defaults reused outside _build_ui (e.g. resetting after a pending cancel).
        self._progress_color = GREEN
        self._status_color = DIM
        self._err_color = ERROR_RED
        self._pending_result = None
        self._pending_error = None

        def section_header(text: str, parent=None):
            # Explicit themed bg (not "transparent"): transparent children of a
            # CTkScrollableFrame don't re-resolve their inherited color on a live
            # set_appearance_mode, so they'd stay dark after a toggle. BG matches
            # the scrollable/tab background, so the row blends in either mode.
            row = ctk.CTkFrame(parent if parent is not None else self.root, fg_color=BG)
            row.pack(fill="x", padx=16, pady=(10, 0))
            ctk.CTkLabel(
                row, text=text,
                font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
                text_color=MUTED,
            ).pack(side="left")
            ctk.CTkFrame(row, height=1, fg_color=SEP).pack(
                side="left", fill="x", expand=True, padx=(8, 0)
            )
            return row

        # ── Header ───────────────────────────────────────────────────────
        hdr = ctk.CTkFrame(self.root, corner_radius=0, fg_color=HDR)
        hdr.pack(fill="x")
        hdr_inner = ctk.CTkFrame(hdr, fg_color="transparent")
        hdr_inner.pack(fill="x", padx=20, pady=(16, 14))
        ctk.CTkLabel(
            hdr_inner,
            text="TrailCam Sorter",
            font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            text_color=THEME["header_title"],
        ).pack(side="left")
        ctk.CTkLabel(
            hdr_inner,
            text="  ·  AI-powered species identification via Google SpeciesNet",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=THEME["header_sub"],
        ).pack(side="left", pady=(3, 0))

        # Sun/moon theme toggle — top-right of the header strip (CTk cannot put
        # widgets in the OS title bar). Glyph reflects the current mode.
        self.theme_btn = ctk.CTkButton(
            hdr_inner, text=("🌙" if self._theme_mode == "dark" else "☀"),
            width=36, height=28,
            fg_color=INNER, hover_color=CLOSE_H, text_color=TEXT,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=15),
            command=self._on_toggle_theme,
        )
        self.theme_btn.pack(side="right")

        # ── Tabbed body + persistent run bar ─────────────────────────────
        # The run bar is packed first against the bottom so it stays pinned;
        # the tabview then fills the remaining space above it.
        run_bar = ctk.CTkFrame(self.root, fg_color=BG)
        run_bar.pack(side="bottom", fill="x")

        self.tabs = ctk.CTkTabview(
            self.root, fg_color=BG,
            segmented_button_fg_color=CARD,
            segmented_button_selected_color=THEME["tab_selected"],
            segmented_button_selected_hover_color=THEME["tab_sel_hover"],
            segmented_button_unselected_color=CARD,
            segmented_button_unselected_hover_color=CLOSE_H,
            text_color=TEXT,
            command=self._on_tab_changed,
        )
        self.tabs.pack(side="top", fill="both", expand=True, padx=8, pady=(6, 0))
        self.tabs.add("Setup")
        self.tabs.add("Log")
        self.tabs.add("Preview")
        # Equal-width tabs: fix the segmented button's total width and turn off
        # dynamic resizing so its three weight-1 columns split evenly instead of
        # sizing to each label's length.
        self.tabs._segmented_button.configure(
            dynamic_resizing=False, width=330, height=32
        )
        # Setup content scrolls so advanced mode can never overflow its tab.
        setup_tab = ctk.CTkScrollableFrame(self.tabs.tab("Setup"), fg_color="transparent")
        setup_tab.pack(fill="both", expand=True)
        runlog_tab = self.tabs.tab("Log")

        # ── Folders ──────────────────────────────────────────────────────
        section_header("INPUT / OUTPUT", setup_tab)
        folders = ctk.CTkFrame(setup_tab, fg_color=CARD, corner_radius=8)
        folders.pack(fill="x", padx=16, pady=(6, 0))
        folders.columnconfigure(1, weight=1)

        ctk.CTkLabel(
            folders, text="Source",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=DIM, width=64, anchor="w",
        ).grid(row=0, column=0, padx=(16, 6), pady=(16, 6), sticky="w")
        self.src_var = ctk.StringVar(value=display_path(self._settings["last_source"]))
        ctk.CTkEntry(
            folders, textvariable=self.src_var,
            placeholder_text="Select the folder containing trail-cam files…",
            fg_color=INNER, border_color=SEP, border_width=1,
        ).grid(row=0, column=1, padx=4, pady=(16, 6), sticky="ew")
        ctk.CTkButton(
            folders, text="Browse", width=80,
            fg_color=INNER, hover_color=CLOSE_H,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=12), text_color=DIM,
            command=lambda: self._browse(self.src_var, "Select trail-cam folder"),
        ).grid(row=0, column=2, padx=(4, 16), pady=(16, 6))

        ctk.CTkLabel(
            folders, text="Output",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=DIM, width=64, anchor="w",
        ).grid(row=1, column=0, padx=(16, 6), pady=(6, 16), sticky="w")
        self.out_var = ctk.StringVar(value=display_path(self._settings["last_output"]))
        ctk.CTkEntry(
            folders, textvariable=self.out_var,
            fg_color=INNER, border_color=SEP, border_width=1,
        ).grid(row=1, column=1, padx=4, pady=(6, 16), sticky="ew")
        ctk.CTkButton(
            folders, text="Browse", width=80,
            fg_color=INNER, hover_color=CLOSE_H,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=12), text_color=DIM,
            command=lambda: self._browse(self.out_var, "Select output folder"),
        ).grid(row=1, column=2, padx=(4, 16), pady=(6, 16))

        # ── Options ──────────────────────────────────────────────────────
        section_header("OPTIONS", setup_tab)
        opts = ctk.CTkFrame(setup_tab, fg_color=CARD, corner_radius=8)
        opts.pack(fill="x", padx=16, pady=(6, 0))

        def tip(widget, text):
            # _Tooltip defaults to themed (light, dark) roles and resolves them
            # against the active mode each time it is shown.
            _Tooltip(widget, text)
            return widget

        basic_row = ctk.CTkFrame(opts, fg_color="transparent")
        basic_row.pack(fill="x", padx=16, pady=(12, 8))

        self.recursive_var = ctk.BooleanVar(value=self._settings["recursive"])
        tip(ctk.CTkCheckBox(
            basic_row, text="Scan subfolders", variable=self.recursive_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Also search inside subfolders of the source folder, not just the top level.").pack(side="left", padx=(0, 22))

        self.move_var = ctk.BooleanVar(value=self._settings["move"])
        tip(ctk.CTkCheckBox(
            basic_row, text="Move files", variable=self.move_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Move originals into the output folder instead of copying. Off = copies are made, originals left untouched.").pack(side="left", padx=(0, 22))

        self.dry_var = ctk.BooleanVar(value=self._settings["dry_run"])
        tip(ctk.CTkCheckBox(
            basic_row, text="Dry run", variable=self.dry_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Preview what would happen — no files are moved or copied.").pack(side="left", padx=(0, 22))

        # Output/event-handling toggles (previously behind 'Advanced mode').
        chk_row = ctk.CTkFrame(opts, fg_color="transparent")
        chk_row.pack(fill="x", padx=16, pady=(0, 8))

        self.subfolders_var = ctk.BooleanVar(value=self._settings["species_subfolders"])
        tip(ctk.CTkCheckBox(
            chk_row, text="Species subfolders", variable=self.subfolders_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Create one subfolder per species in the output folder. Off = all sorted files go in a single folder.").pack(side="left", padx=(0, 22))

        self.sharpness_var = ctk.BooleanVar(value=self._settings["sharpness"])
        tip(ctk.CTkCheckBox(
            chk_row, text="Pick sharpest frame", variable=self.sharpness_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "When an event has several frames, keep only the sharpest. Requires OpenCV.").pack(side="left", padx=(0, 22))

        self.exif_var = ctk.BooleanVar(value=self._settings["exif_fallback"])
        tip(ctk.CTkCheckBox(
            chk_row, text="EXIF/modified-time fallback", variable=self.exif_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "When a filename has no timestamp, use EXIF data or the file's modified time to group events. Recommended.").pack(side="left")

        chk_row2 = ctk.CTkFrame(opts, fg_color="transparent")
        chk_row2.pack(fill="x", padx=16, pady=(0, 8))

        self.dedupe_var = ctk.BooleanVar(value=self._settings["dedupe_exact"])
        tip(ctk.CTkCheckBox(
            chk_row2, text="Skip exact duplicates", variable=self.dedupe_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Skip files whose contents are byte-for-byte identical to one already sorted "
           "(compared by hash). With Move on, duplicate originals are left in the source folder.").pack(side="left", padx=(0, 22))

        self.csv_var = ctk.BooleanVar(value=self._settings["write_csv"])
        tip(ctk.CTkCheckBox(
            chk_row2, text="Write CSV report", variable=self.csv_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Also write a spreadsheet-friendly _sort_report.csv of species counts to the output folder.").pack(side="left")

        device_row = ctk.CTkFrame(opts, fg_color="transparent")
        device_row.pack(fill="x", padx=16, pady=(0, 8))
        ctk.CTkLabel(
            device_row, text="Processing",
            font=ctk.CTkFont(size=11), text_color=DIM,
        ).pack(side="left", padx=(0, 6))
        # Map persisted device value -> display label (undecided shows CPU until
        # the first-run GPU prompt resolves it).
        self.device_var = ctk.StringVar(
            value=self._device_display(self._settings["device"] or "cpu")
        )
        self.device_combo = ctk.CTkComboBox(
            device_row, variable=self.device_var, width=90,
            values=["Auto", "GPU", "CPU"], state="readonly",
            fg_color=INNER, border_color=SEP, button_color=SEP,
            button_hover_color=CLOSE_H, dropdown_fg_color=INNER,
            dropdown_hover_color=CLOSE_H, dropdown_text_color=TEXT,
            command=lambda _v: save_config({"device": self._device_value()}),
        )
        self.device_combo.pack(side="left", padx=(0, 10))
        tip(self.device_combo,
            "Where identification runs. CPU = always (safe default). GPU = use a "
            "detected NVIDIA GPU (much faster). Auto = GPU if usable, else CPU. "
            "Changes take effect on the next app launch.")
        self.device_hint = ctk.CTkLabel(
            device_row, text="", font=ctk.CTkFont(size=10), text_color=MUTED,
        )
        self.device_hint.pack(side="left")

        basic_geo_row = ctk.CTkFrame(opts, fg_color="transparent")
        basic_geo_row.pack(fill="x", padx=16, pady=(0, 6))

        ctk.CTkLabel(
            basic_geo_row,
            text="Country",
            font=ctk.CTkFont(size=11),
            text_color=DIM,
        ).pack(side="left", padx=(0, 6))
        self.country_var = ctk.StringVar(value=self._settings["country"])
        self.country_combo = ctk.CTkComboBox(
            basic_geo_row,
            variable=self.country_var,
            width=96,
            values=COUNTRY_CODES,
            fg_color=INNER,
            border_color=SEP,
            button_color=SEP,
            button_hover_color=CLOSE_H,
            dropdown_fg_color=INNER,
            dropdown_hover_color=CLOSE_H,
            dropdown_text_color=TEXT,
            command=self._on_country_change,
        )
        self.country_combo.pack(side="left", padx=(0, 20))
        tip(self.country_combo,
            "Restrict species predictions to those plausible for this location. Region applies to the USA only.")

        ctk.CTkLabel(
            basic_geo_row,
            text="Region (US)",
            font=ctk.CTkFont(size=11),
            text_color=DIM,
        ).pack(side="left", padx=(0, 6))
        self.region_var = ctk.StringVar(value=self._settings["region"])
        self.region_combo = ctk.CTkComboBox(
            basic_geo_row,
            variable=self.region_var,
            width=86,
            values=US_STATES,
            state="disabled",
            fg_color=INNER,
            border_color=SEP,
            button_color=SEP,
            button_hover_color=CLOSE_H,
            dropdown_fg_color=INNER,
            dropdown_hover_color=CLOSE_H,
            dropdown_text_color=TEXT,
        )
        self.region_combo.pack(side="left", padx=(0, 28))
        tip(self.region_combo,
            "US state to refine geofencing. Only used when Country is USA.")

        ctk.CTkLabel(
            basic_geo_row,
            text="Confidence",
            font=ctk.CTkFont(size=11),
            text_color=DIM,
        ).pack(side="left", padx=(0, 8))
        self.conf_var = ctk.DoubleVar(value=self._settings["confidence"])
        conf_slider = ctk.CTkSlider(
            basic_geo_row,
            from_=0.1,
            to=0.9,
            number_of_steps=16,
            variable=self.conf_var,
            width=140,
            button_color=GREEN,
            button_hover_color=GREEN_H,
            progress_color=GREEN,
            fg_color=INNER,
            command=lambda v: self.conf_label.configure(text=f"{float(v):.2f}"),
        )
        conf_slider.pack(side="left")
        tip(conf_slider,
            "Minimum certainty to file a detection under a species. "
            "Lower = more results but more mistakes; higher = fewer, surer results.")
        self.conf_label = ctk.CTkLabel(
            basic_geo_row,
            text=f"{self._settings['confidence']:.2f}",
            width=40,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT,
        )
        self.conf_label.pack(side="left", padx=(6, 18))

        ctk.CTkLabel(
            opts,
            text="Geofencing optional · Region applies to USA only · lower confidence = more results",
            font=ctk.CTkFont(size=10),
            text_color=MUTED,
            anchor="w",
        ).pack(fill="x", anchor="w", padx=16, pady=(0, 6))

        # Sync region combo enabled-state to the restored country.
        self._on_country_change(self._settings["country"])

        # ── Run controls (persistent bar, visible from both tabs) ────────
        run_card = ctk.CTkFrame(run_bar, fg_color=CARD, corner_radius=8)
        run_card.pack(fill="x", padx=16, pady=(8, 10))

        btn_row = ctk.CTkFrame(run_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(14, 8))
        btn_row.columnconfigure(0, weight=1)

        self.run_btn = ctk.CTkButton(
            btn_row, text="▶  Run Sort", height=44,
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            fg_color=GREEN, hover_color=GREEN_H, text_color=THEME["on_accent"],
            text_color_disabled=THEME["on_accent"],
            command=self._on_run,
        )
        self.run_btn.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.cancel_btn = ctk.CTkButton(
            btn_row, text="Cancel", height=44, width=100,
            fg_color=CANCEL, hover_color=CANCEL_H,
            font=ctk.CTkFont(size=13), state="disabled",
            command=self._on_cancel,
        )
        self.cancel_btn.grid(row=0, column=1, padx=(0, 8))

        self.close_btn = ctk.CTkButton(
            btn_row, text="Close", height=44, width=86,
            fg_color=INNER, hover_color=CLOSE_H,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=13), text_color=DIM,
            command=self._on_close,
        )
        self.close_btn.grid(row=0, column=2)

        prog_row = ctk.CTkFrame(run_card, fg_color="transparent")
        prog_row.pack(fill="x", padx=14, pady=(0, 6))
        prog_row.columnconfigure(0, weight=1)

        self.progress = ctk.CTkProgressBar(
            prog_row, height=8,
            fg_color=INNER, progress_color=GREEN,
        )
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.progress.set(0)

        self.pct_label = ctk.CTkLabel(
            prog_row, text="", width=42,
            font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT,
        )
        self.pct_label.grid(row=0, column=1)

        self.status_label = ctk.CTkLabel(
            run_card, text="",
            font=ctk.CTkFont(size=11), text_color=DIM, anchor="w",
        )
        self.status_label.pack(anchor="w", padx=14, pady=(2, 12))

        # ── Summary card (populated on completion) ───────────────────────
        self.summary_card = ctk.CTkFrame(runlog_tab, fg_color=INNER, corner_radius=8)
        # Not packed yet; _render_summary packs it when there is something to show.

        self.summary_banner = ctk.CTkLabel(
            self.summary_card, text="", anchor="w",
            font=ctk.CTkFont(size=12, weight="bold"),
        )  # packed/hidden dynamically

        self._summary_header_row = header_row = ctk.CTkFrame(self.summary_card, fg_color="transparent")
        header_row.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            header_row, text="RESULTS", anchor="w",
            font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT,
        ).pack(side="left")
        self.open_folder_btn = ctk.CTkButton(
            header_row, text="Open folder", height=28, width=110,
            fg_color=GREEN, hover_color=GREEN_H, text_color=THEME["on_accent"],
            text_color_disabled=THEME["on_accent"],
            font=ctk.CTkFont(size=12), command=self._open_folder,
        )
        self.open_folder_btn.pack(side="right")

        self.summary_body = ctk.CTkLabel(
            self.summary_card, text="", anchor="w", justify="left",
            font=ctk.CTkFont(size=12, family="Consolas"), text_color=TEXT,
        )
        self.summary_body.pack(fill="x", padx=12, pady=(0, 4))

        self.summary_meta = ctk.CTkLabel(
            self.summary_card, text="", anchor="w", justify="left",
            font=ctk.CTkFont(size=11), text_color=DIM,
        )
        self.summary_meta.pack(fill="x", padx=12, pady=(0, 10))

        # ── Activity log ─────────────────────────────────────────────────
        self._log_header_row = section_header("ACTIVITY LOG", runlog_tab)
        self.log_box = ctk.CTkTextbox(
            runlog_tab,
            height=140,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color=CARD,
            text_color=THEME["log_text"],
            border_color=SEP, border_width=1,
            scrollbar_button_color=SEP,
            scrollbar_button_hover_color=GREEN,
        )
        self.log_box.pack(fill="both", expand=True, padx=16, pady=(6, 16))

        # ── Preview tab (live representative ID during a run) ─────────────
        from PIL import Image as _PILImage
        preview_tab = self.tabs.tab("Preview")
        # 1x1 transparent placeholder: configure(image=None) is a no-op in
        # CTkLabel, so to reliably clear a prior run's photo on reset we swap in
        # this invisible image (public API, no private-widget access).
        self._blank_preview_img = ctk.CTkImage(
            light_image=_PILImage.new("RGBA", (1, 1), (0, 0, 0, 0)),
            dark_image=_PILImage.new("RGBA", (1, 1), (0, 0, 0, 0)), size=(1, 1),
        )
        self.preview_image_label = ctk.CTkLabel(
            preview_tab, text="Waiting for the first confident ID…",
            text_color=DIM, font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.preview_image_label.pack(pady=(28, 12))
        self.preview_species_label = ctk.CTkLabel(
            preview_tab, text="",
            text_color=TEXT, font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
        )
        self.preview_species_label.pack()
        self.preview_meta_label = ctk.CTkLabel(
            preview_tab, text="",
            text_color=DIM, font=ctk.CTkFont(family="Segoe UI", size=11),
        )
        self.preview_meta_label.pack(pady=(2, 0))
        # Refit the preview whenever the tab changes size (resize/maximize,
        # or the tab being shown for the first time).
        preview_tab.bind("<Configure>", self._on_preview_tab_resized, add="+")

    def _on_toggle_theme(self):
        """Flip light/dark live and persist the choice. Safe mid-run — it is a
        pure re-color (CTk re-resolves tuple colors), no rebuild or thread work."""
        self._theme_mode = "light" if self._theme_mode == "dark" else "dark"
        self.ctk.set_appearance_mode(self._theme_mode)
        self.theme_btn.configure(text=("🌙" if self._theme_mode == "dark" else "☀"))
        save_config({"theme": self._theme_mode})

    def _on_country_change(self, value: str):
        if value == "USA":
            self.region_combo.configure(state="normal")
        else:
            self.region_var.set("")
            self.region_combo.configure(state="disabled")

    @staticmethod
    def _device_display(value: str) -> str:
        return {"auto": "Auto", "gpu": "GPU", "cpu": "CPU"}.get((value or "cpu").lower(), "CPU")

    def _device_value(self) -> str:
        return {"Auto": "auto", "GPU": "gpu", "CPU": "cpu"}.get(self.device_var.get(), "cpu")

    def _set_device(self, value: str):
        """Persist a resolved device choice and reflect it in the dropdown."""
        self._settings["device"] = value
        self.device_var.set(self._device_display(value))
        save_config({"device": value})

    def _maybe_prompt_gpu(self):
        """First-run only (no saved device preference): detect an NVIDIA GPU off
        the UI thread and, if found, offer to use it."""
        if self._settings.get("device"):
            return

        def detect():
            name = detect_nvidia_gpu()
            self.root.after(0, lambda: self._on_gpu_detected(name))

        threading.Thread(target=detect, daemon=True).start()

    def _on_gpu_detected(self, name: Optional[str]):
        if not name:
            # No usable GPU — settle on CPU so we never ask again.
            self._set_device("cpu")
            return
        self.device_hint.configure(text=f"detected: {name}")
        from tkinter import messagebox
        use = messagebox.askyesno(
            "Use your GPU?",
            f"An NVIDIA GPU was detected:\n\n    {name}\n\n"
            "Use it to speed up species identification?\n\n"
            "If the GPU can't be initialized it falls back to CPU automatically. "
            "You can change this any time under Processing.",
            parent=self.root,
        )
        if not use:
            self._set_device("cpu")
            return
        # Verify torch can really use it before committing (safe subprocess probe).
        self.status_label.configure(
            text="Checking GPU… (one-time; may take a minute or two on first launch)")

        def verify():
            ok = probe_cuda_usable()
            self.root.after(0, lambda: self._finish_gpu_choice(ok, name))

        threading.Thread(target=verify, daemon=True).start()

    def _finish_gpu_choice(self, ok: bool, name: str):
        self.status_label.configure(text="")
        if ok:
            self._set_device("gpu")
            self._append_log(f"GPU enabled for this and future runs: {name}")
        else:
            self._set_device("cpu")
            from tkinter import messagebox
            messagebox.showinfo(
                "Using CPU",
                "The GPU could not be initialized, so processing will use the CPU. "
                "You can try again later from the Processing dropdown.",
                parent=self.root,
            )

    def _browse(self, var, title: str):
        from tkinter import filedialog
        folder = filedialog.askdirectory(title=title, parent=self.root)
        if folder:
            var.set(display_path(folder))

    def _set_progress(self, value: float):
        self._busy = False
        self.progress.set(value)
        self.pct_label.configure(text=f"{int(value * 100)}%")

    def _append_log(self, msg: str):
        self.log_box.insert("end", msg + "\n")
        self.log_box.see("end")

    def _poll(self):
        import math
        try:
            while True:
                kind, value = self._q.get_nowait()
                if kind == "log":
                    self._append_log(value)
                elif kind == "progress":
                    self._set_progress(value)
                elif kind == "status":
                    self.status_label.configure(text=value)
                    # Switch to animated bar during model load and inference
                    busy = any(k in value for k in ("Loading model", "Running inference"))
                    self._busy = busy
                    if busy:
                        self.pct_label.configure(text="")
                elif kind == "result":
                    self._pending_result = value
                elif kind == "preview":
                    self._render_preview(value)
                elif kind == "error":
                    self._pending_error = value
                elif kind == "done":
                    self._set_progress(1.0 if value == "ok" else self.progress.get())
                    self.run_btn.configure(state="normal", text="▶  Run Sort")
                    # Clear the transient "cancelling" affordances now that the
                    # run has actually stopped — otherwise the amber status/bar
                    # and "Cancelling…" button linger until the next run.
                    self.cancel_btn.configure(state="disabled", text="Cancel")
                    self.progress.configure(progress_color=self._progress_color)
                    if value == "cancelled":
                        self.status_label.configure(
                            text="Cancelled.", text_color=self._status_color
                        )
                    self.close_btn.configure(state="normal")
                    self._running = False
                    self._render_summary(value)
                    return
        except queue.Empty:
            pass
        # Animate progress bar during busy (indeterminate) phases
        if self._busy:
            self._anim_tick += 0.12
            self.progress.set(0.5 + 0.42 * math.sin(self._anim_tick))
        if self._running:
            self.root.after(100, self._poll)

    def _on_cancel(self):
        self._cancel_event.set()
        self.cancel_btn.configure(state="disabled", text="Cancelling…")
        if self._busy:
            # Model load / inference run as a single atomic call and cannot be
            # interrupted partway; cancel takes effect the moment it returns.
            # Recolour the bar + status amber so the pending cancel is obvious
            # even though the bar keeps animating (work IS still happening).
            self.progress.configure(progress_color=WARN_AMBER)
            self.status_label.configure(
                text="⚠ Cancelling — finishing current inference batch first…",
                text_color=WARN_AMBER,
            )
            self._append_log(
                "Cancelling — the current inference batch can't be stopped midway; "
                "it will stop as soon as that finishes (the bar keeps moving until then)."
            )
        else:
            self._append_log("Cancelling — will stop after the current operation…")

    def _render_summary(self, status: str):
        """Populate + show the summary card from stashed result/error state.

        Called once from the 'done' handler. `status` is 'ok' | 'cancelled' |
        'error'. Cancelled runs show nothing (card stays hidden).
        """
        if status == "error":
            msg = self._pending_error or "Run failed — see the activity log for details."
            self.summary_banner.configure(text=f"⚠ Error: {msg}", text_color=self._err_color)
            self.summary_banner.pack(fill="x", padx=12, pady=(10, 0), before=self._summary_header_row)
            self.summary_body.configure(text="")
            self.summary_meta.configure(text="")
            self.open_folder_btn.configure(state="disabled")
            self.summary_card.pack(fill="x", padx=16, pady=(6, 10), before=self._log_header_row)
            from tkinter import messagebox
            messagebox.showerror("Sort failed", msg, parent=self.root)
            return

        if status != "ok" or self._pending_result is None:
            return  # cancelled or nothing to show

        s = format_run_summary(self._pending_result)
        self._summary_output = s["output"]

        if s["banner"] is not None:
            _, text = s["banner"]  # dry-run banner
            self.summary_banner.configure(text=text, text_color=WARN_AMBER)
            self.summary_banner.pack(fill="x", padx=12, pady=(10, 0), before=self._summary_header_row)
        else:
            self.summary_banner.pack_forget()

        width = 30
        lines = [f"{label:.<{width}} {count}" for label, count in s["rows"]]
        lines.append(f"{'-' * width}")
        lines.append(f"{'TOTAL':.<{width}} {s['total']}")
        self.summary_body.configure(text="\n".join(lines))

        meta_parts = [*s["notes"], s["timing"]]
        if s["reports"]:
            meta_parts.append("report: " + " · ".join(s["reports"]))
        self.summary_meta.configure(text="\n".join(meta_parts))

        # A dry run writes nothing, so there is no output to open.
        self.open_folder_btn.configure(state="disabled" if s["banner"] is not None else "normal")
        self.summary_card.pack(fill="x", padx=16, pady=(6, 10), before=self._log_header_row)

    def _on_tab_changed(self):
        """User clicked a tab — record it so we stop auto-switching for the rest
        of the run. Defensive guard: in current CustomTkinter a programmatic
        tabs.set() does NOT fire this command (only real clicks do), but the
        _auto_switching guard keeps us correct even if that ever changes."""
        if not self._auto_switching:
            self._user_switched_tabs = True

    def _on_preview_candidate(self, candidate: dict):
        """Worker-thread callback: decode + caption a representative image and
        hand it to the UI thread via the queue. Never raises into the run."""
        try:
            from PIL import Image
            path = Path(candidate["filepath"])
            with Image.open(path) as im:
                im = im.convert("RGB")
                # Keep enough detail for a maximized window; the UI scales it
                # to fit the Preview tab (see _fit_preview).
                im.thumbnail((PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE))
            ts = read_exif_datetime(path)
            if ts is None:
                try:
                    ts = datetime.fromtimestamp(path.stat().st_mtime)
                except Exception:
                    ts = None
            when = ts.strftime("%Y-%m-%d %H:%M:%S") if ts else "—"
            label = candidate.get("prediction", "") or ""
            self._q.put(("preview", {
                "image": im,
                "size": (im.width, im.height),
                "species": sanitize_label(label) if label else "Unknown",
                "score": float(candidate.get("prediction_score", 0.0) or 0.0),
                "filename": path.name,
                "when": when,
            }))
        except Exception:
            logging.getLogger("trailcam_gui").debug(
                "Preview decode failed for %s", candidate.get("filepath"),
                exc_info=True,
            )

    def _render_preview(self, payload: dict):
        """UI-thread: show the decoded preview image + caption, and auto-switch
        to the Preview tab on the first one only."""
        img = payload["image"]
        self._preview_ctkimage = self.ctk.CTkImage(
            light_image=img, dark_image=img, size=payload["size"]
        )
        self._fit_preview()
        self.preview_image_label.configure(image=self._preview_ctkimage, text="")
        self.preview_species_label.configure(
            text=f"{payload['species']}   {payload['score'] * 100:.0f}%"
        )
        self.preview_meta_label.configure(
            text=f"{payload['filename']} · {payload['when']}"
        )
        if not self._preview_shown and not self._user_switched_tabs:
            self._auto_switching = True
            self.tabs.set("Preview")
            self._auto_switching = False
        self._preview_shown = True

    def _on_preview_tab_resized(self, _event=None):
        """Debounce window resizes: refit once dragging pauses (~80 ms)."""
        if self._preview_resize_job is not None:
            self.root.after_cancel(self._preview_resize_job)
        self._preview_resize_job = self.root.after(80, self._fit_preview)

    def _fit_preview(self):
        """Scale the current preview image to fill the Preview tab above the
        caption, keeping aspect ratio and never enlarging past the source."""
        self._preview_resize_job = None
        img = self._preview_ctkimage
        if img is None:
            return
        # winfo sizes are physical pixels, but CTkImage sizes and pack paddings
        # are logical (CTk multiplies both by display scaling), so work in
        # logical pixels throughout.
        scale = self.ctk.ScalingTracker.get_widget_scaling(self.preview_image_label) or 1.0
        tab = self.tabs.tab("Preview")
        tab_w, tab_h = tab.winfo_width(), tab.winfo_height()
        if tab_w > 1 and tab_h > 1:  # 1x1 means the tab isn't laid out/visible
            captions = (self.preview_species_label.winfo_reqheight()
                        + self.preview_meta_label.winfo_reqheight()) / scale
            # Minus pack paddings (28+12 around the image, 2 above meta) and a
            # small bottom/side margin.
            self._preview_box = (tab_w / scale - 32,
                                 tab_h / scale - captions - 28 - 12 - 2 - 16)
        box_w, box_h = (max(1, int(v)) for v in self._preview_box)
        src = img.cget("light_image")
        img.configure(size=fit_preview_size(src.width, src.height, box_w, box_h))

    def _open_folder(self):
        path = getattr(self, "_summary_output", None)
        if not path:
            return
        try:
            open_in_file_manager(Path(path))
        except ValueError as e:
            self._append_log(str(e))

    def _collect_settings(self) -> dict:
        """Read current GUI fields into a config dict for persistence.

        Excludes the move/dry_run action toggles, which always start in the
        safe state on the next launch.
        """
        return {
            "last_source": self.src_var.get().strip(),
            "last_output": self.out_var.get().strip(),
            "recursive": self.recursive_var.get(),
            "country": self.country_var.get().strip(),
            "region": self.region_var.get().strip(),
            "confidence": self.conf_var.get(),
            "species_subfolders": self.subfolders_var.get(),
            "sharpness": self.sharpness_var.get(),
            "exif_fallback": self.exif_var.get(),
            "dedupe_exact": self.dedupe_var.get(),
            "write_csv": self.csv_var.get(),
            "device": self._device_value(),
        }

    def _on_close(self):
        """Window-close handler: confirm and cancel a running sort before quitting."""
        if self._running:
            from tkinter import messagebox
            if not messagebox.askyesno(
                "Quit while running?",
                "A sort is still running. Cancel it and quit?",
                parent=self.root,
            ):
                return
            self._cancel_event.set()
        save_config(self._collect_settings())
        self.root.destroy()

    def _on_run(self):
        if self._running:
            return

        src_str = self.src_var.get().strip()
        if not src_str:
            self._append_log("Please select a source folder first.")
            return
        source = Path(src_str)
        if not source.is_dir():
            self._append_log(f"Folder not found: {source}")
            return

        dest_root = Path(self.out_var.get().strip()).resolve()
        try:
            check_dest_not_a_file(dest_root)
            check_dest_not_in_source(source.resolve(), dest_root)
        except ValueError as e:
            from tkinter import messagebox
            messagebox.showerror("Invalid output folder", str(e), parent=self.root)
            self._append_log(str(e))
            return

        save_config(self._collect_settings())

        self.log_box.delete("1.0", "end")
        self._set_progress(0)
        self.progress.configure(progress_color=self._progress_color)
        self.pct_label.configure(text="")
        self.status_label.configure(text="", text_color=self._status_color)
        self.summary_card.pack_forget()
        self._pending_result = None
        self._pending_error = None
        self._summary_output = None
        self._cancel_event.clear()
        self.run_btn.configure(state="disabled", text="Running…")
        self.cancel_btn.configure(state="normal", text="Cancel")
        self.close_btn.configure(state="disabled")
        # Reset live-preview state for this run.
        self._preview_shown = False
        self._user_switched_tabs = False
        self._preview_ctkimage = None
        self.preview_image_label.configure(
            image=self._blank_preview_img, text="Waiting for the first confident ID…"
        )
        self.preview_species_label.configure(text="")
        self.preview_meta_label.configure(text="")
        self.tabs.set("Log")  # streaming log covers model load + first batch
        self._running = True
        self.root.after(100, self._poll)

        log = logging.getLogger("trailcam_gui")
        log.setLevel(logging.DEBUG)
        log.handlers.clear()
        handler = _QueueHandler(self._q)
        handler.setFormatter(logging.Formatter(LOG_FMT_SHORT))
        log.addHandler(handler)

        country = self.country_var.get().strip() or None
        region = self.region_var.get().strip() or None

        def worker():
            try:
                result = run_sort(
                    source=source.resolve(),
                    dest_root=dest_root,
                    confidence=self.conf_var.get(),
                    country=country,
                    region=region,
                    move=self.move_var.get(),
                    dry_run=self.dry_var.get(),
                    verbose=False,
                    log=log,
                    subfolders=self.subfolders_var.get(),
                    sharpness=self.sharpness_var.get(),
                    classifier_backend="speciesnet",
                    dedupe_exact=self.dedupe_var.get(),
                    recursive=self.recursive_var.get(),
                    use_exif_timestamps=self.exif_var.get(),
                    event_window_seconds=0,
                    device=self._device_value(),
                    report_csv=(dest_root / "_sort_report.csv") if self.csv_var.get() else None,
                    progress_callback=lambda v: self._q.put(("progress", v)),
                    preview_callback=self._on_preview_candidate,
                    status_callback=lambda s: self._q.put(("status", s)),
                    cancel_event=self._cancel_event,
                )
                self._q.put(("result", result))
                self._q.put(("done", "ok"))
            except Cancelled:
                self._q.put(("log", "Run cancelled."))
                self._q.put(("done", "cancelled"))
            except Exception as e:
                log.exception("Unexpected error")
                self._q.put(("error", str(e)))
                self._q.put(("done", "error"))

        threading.Thread(target=worker, daemon=True).start()

    def run(self):
        self.root.mainloop()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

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
