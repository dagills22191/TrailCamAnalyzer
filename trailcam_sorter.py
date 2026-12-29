"""
Trail Cam Sorter - Identify species with Google SpeciesNet, name birds with BioCLIP 2, and sort files.

Requirements
------------
    pip install -r requirements.txt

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
import webbrowser
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import tc_blur
import tc_bursts
import tc_check
import tc_fixes
import tc_labels
import tc_plan
import tc_scenery
import tc_store
import tc_update

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

__version__ = "1.7.0"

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
VIDEO_MATCH_MODES = ("nearest", "minute")  # retired in 1.5; still accepted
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
        "tile_size": config["tile_size"] if config.get("tile_size") in list(tc_check.SIZES) else "Small",
        "species_subfolders": _as_bool(config.get("species_subfolders"), True),
        "sharpness": _as_bool(config.get("sharpness"), False),
        "exif_fallback": _as_bool(config.get("exif_fallback"), True),
        "dedupe_exact": _as_bool(config.get("dedupe_exact"), False),
        "write_csv": _as_bool(config.get("write_csv"), False),
        "name_birds": _as_bool(config.get("name_birds"), True),
        "reject_blurry": _as_bool(config.get("reject_blurry"), True),
        "check_updates": _as_bool(config.get("check_updates"), True),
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _exif_time(exif) -> Optional[datetime]:
    from PIL.ExifTags import TAGS
    for tag_id, value in exif.items():
        if TAGS.get(tag_id, str(tag_id)) in EXIF_DATETIME_TAGS and isinstance(value, str):
            try:
                return datetime.strptime(value.strip(), "%Y:%m:%d %H:%M:%S")
            except ValueError:
                continue
    return None


def read_exif_datetime(path: Path) -> Optional[datetime]:
    """Read image capture time from EXIF metadata, if present."""
    try:
        from PIL import Image
        with Image.open(path) as img:
            return _exif_time(img.getexif())
    except Exception:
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

    notes: list[str] = list(result.notices)
    if result.birds_named:
        notes.append(f"files with a bird named: {result.birds_named}")
    blanks = result.species_counts.get(tc_labels.BLANK, 0)
    if blanks:
        notes.append(f"no animal found: {blanks} in Blank — worth a quick look")
    rejects = result.species_counts.get(tc_labels.REJECT, 0)
    if rejects:
        notes.append(f"too blurry to use: {rejects} in Reject")
    if result.relabeled:
        notes.append(f"moved to a better folder: {result.relabeled}")
    if result.already_sorted_skipped:
        notes.append(f"already in output, not copied again: {result.already_sorted_skipped}")
    if result.exact_duplicates_skipped:
        notes.append(f"exact duplicates skipped: {result.exact_duplicates_skipped}")
    if result.burst_photos_left_out:
        notes.append(f"less sharp burst photos left out: {result.burst_photos_left_out}")
    if result.unreadable:
        notes.append(f"could not be read or copied: {result.unreadable} — see the log")
    if result.damaged:
        notes.append(f"damaged, could not be opened fully: {result.damaged} in Review")
    if result.originals_left:
        notes.append(f"copied, but the original could not be removed: {result.originals_left}")
    if result.results_reused:
        notes.append(f"identified earlier, results reused: {result.results_reused}")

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


@contextmanager
def download_progress(log: logging.Logger):
    """Show model downloads in the log while the block runs."""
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
        yield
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


def set_device(use_gpu: bool) -> None:
    """Select the device by gating GPU visibility, before torch looks for a GPU.

    CPU mode also sidesteps GPU-probe hangs seen on some driver setups.
    """
    os.environ["CUDA_VISIBLE_DEVICES"] = "0" if use_gpu else "-1"
    # Suppress HuggingFace Windows symlink warning (cosmetic only).
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def load_model(log: logging.Logger, use_gpu: bool = False):
    """Load SpeciesNet: its detector, classifier and rules."""
    log.info("Loading SpeciesNet model (first run downloads ~1 GB of weights)...")
    t0 = time.time()
    set_device(use_gpu)
    with download_progress(log):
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
        try:
            model = SpeciesNet(str(model_dir))
        except RuntimeError as e:
            if type(e).__name__ != "OutOfMemoryError":
                raise
            log.warning("Not enough GPU memory for SpeciesNet; it will run on the CPU, which is slower.")
            use_gpu = False
            import torch
            torch.cuda.empty_cache()
            has_gpu, torch.cuda.is_available = torch.cuda.is_available, lambda: False
            try:
                model = SpeciesNet(str(model_dir))
            finally:
                torch.cuda.is_available = has_gpu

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
    log.info("Model ready in %.1f s", time.time() - t0)
    return model


def load_rules(log: logging.Logger):
    """Load only SpeciesNet's rules, for runs where every file has a saved result."""
    from speciesnet.ensemble import SpeciesNetEnsemble
    with download_progress(log):
        return SpeciesNetEnsemble(str(_resolve_pinned_model(log)))


def load_bird_encoder(log: logging.Logger, use_gpu: bool = False):
    """Load BioCLIP 2, which names birds."""
    from tc_birds import BirdEncoder
    set_device(use_gpu)
    with download_progress(log):
        return BirdEncoder(log, use_gpu)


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
    photos: int
    videos: int
    total_files_sorted: int
    species_counts: dict[str, int]
    review_files: int
    phase_timings: dict[str, float]
    event_key_sources: dict[str, int]
    exact_duplicates_skipped: int = 0
    already_sorted_skipped: int = 0
    relabeled: int = 0
    birds_named: int = 0
    results_reused: int = 0
    burst_photos_left_out: int = 0
    unreadable: int = 0
    damaged: int = 0
    originals_left: int = 0
    notices: list[str] = field(default_factory=list)
    records: list = field(default_factory=list, repr=False)  # tc_fixes.Record, for the Check tab
    known_names: list[str] = field(default_factory=list, repr=False)  # animals that live here, to offer in a fix
    report_path: Optional[Path] = None
    csv_report_path: Optional[Path] = None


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


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def write_report(result: "RunResult", details: list[dict], log: logging.Logger) -> Path:
    """Write what happened to every file, with its path relative to the source folder."""
    report = {
        "generated": datetime.now().isoformat(),
        "version": __version__,
        "total_files_sorted": result.total_files_sorted,
        "summary": {
            "files_scanned": result.total_files_scanned,
            "photos": result.photos,
            "videos": result.videos,
            "files_with_a_bird_named": result.birds_named,
            "moved_to_a_better_folder": result.relabeled,
            "results_reused": result.results_reused,
            "less_sharp_burst_photos_left_out": result.burst_photos_left_out,
            "unreadable": result.unreadable,
            "damaged": result.damaged,
            "originals_left": result.originals_left,
        },
        "timings_seconds": result.phase_timings,
        "event_key_sources": result.event_key_sources,
        "duplicate_handling": {
            "exact_duplicates_skipped": result.exact_duplicates_skipped,
            "already_sorted_skipped": result.already_sorted_skipped,
        },
        "species_counts": result.species_counts,
        "files": details,
    }
    result.output.mkdir(parents=True, exist_ok=True)
    report_path = result.output / "_sort_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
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

def read_moment(path: Path) -> tuple[tuple[str, str, str], Optional[datetime]]:
    """Which camera took a photo, and when. One folder can hold several cameras' photos."""
    make = model = ""
    when = None
    try:
        from PIL import Image
        with Image.open(path) as img:
            exif = img.getexif()
            make, model = str(exif.get(271, "")).strip(), str(exif.get(272, "")).strip()
            when = _exif_time(exif)
    except Exception:
        pass
    return (str(path.parent), make, model), when


def read_camera(path: Path) -> tuple[str, str, str]:
    """Which camera took a photo: its folder plus the make and model."""
    return read_moment(path)[0]


def keep_sharpest(files: list[Path], log: logging.Logger) -> tuple[list[Path], int]:
    """From one second's files keep each camera's sharpest photo, plus every video."""
    by_camera: dict[tuple, list[Path]] = defaultdict(list)
    for f in files:
        if f.suffix.lower() in IMAGE_EXTS:
            by_camera[read_camera(f)].append(f)
    best = {max(photos, key=score_sharpness) for photos in by_camera.values()}
    kept = [f for f in files if f in best or f.suffix.lower() in VIDEO_EXTS]
    for f in files:
        if f not in kept:
            log.debug("Left out, a sharper photo of the same moment was kept: %s", f)
    return kept, len(files) - len(kept)


def model_id() -> str:
    """Saved results are only reused when they came from these exact models."""
    from tc_birds import BIOCLIP_REVISION
    from tc_identify import RAW_VERSION
    return f"{MODEL_HF_REVISION[:12]}+{BIOCLIP_REVISION[:12]}+v{RAW_VERSION}"


def make_combiner(rules, country: Optional[str], region: Optional[str]) -> Callable:
    """SpeciesNet's own rules for turning detector and classifier output into one label."""
    from speciesnet.geofence_utils import geofence_animal_classification, roll_up_labels_to_first_matching_level

    def combine(classes, scores, dets):
        label, score, _ = rules.prediction_combiner(
            classifications={"classes": classes, "scores": scores}, detections=dets,
            country=country, admin1_region=region, taxonomy_map=rules.taxonomy_map,
            geofence_map=rules.geofence_map, enable_geofence=rules.enable_geofence,
            geofence_fn=geofence_animal_classification, roll_up_fn=roll_up_labels_to_first_matching_level,
        )
        return str(getattr(label, "value", label)), float(score)
    combine.rules = rules
    return combine


def names_that_live_here(combine, country: Optional[str], region: Optional[str]) -> list[str]:
    """Names to offer when the user fixes one: the area's birds, and other animals SpeciesNet allows here."""
    from tc_birds import birds_of, common_names
    names = set(birds_of(country, region))
    rules = getattr(combine, "rules", None)
    for label in rules.taxonomy_map.values() if rules else ():
        if ";aves;" in label:
            continue
        label, _ = combine([label], [1.0], [{"label": "animal", "conf": 0.9, "category": "1"}])
        animal = tc_labels.animal_from_label(label, 1.0, country, region, common_names())
        if animal and animal.level in (tc_labels.SPECIES, tc_labels.DOMESTIC):
            names.add(animal.name)
    return sorted(names | {"Human", "Vehicle", tc_labels.BIRD, tc_labels.SQUIRREL, tc_labels.MAMMAL, tc_labels.OTHER})


def run_sort(
    source: Path,
    dest_root: Path,
    confidence: float,
    country: Optional[str],
    region: Optional[str],
    move: bool,
    dry_run: bool,
    log: logging.Logger,
    subfolders: bool = True,
    sharpness: bool = False,
    dedupe_exact: bool = False,
    use_exif_timestamps: bool = True,
    recursive: bool = True,
    device: str = "cpu",
    name_birds: bool = True,
    reject_blurry: bool = True,
    report_csv: Optional[Path] = None,
    results_path: Optional[Path] = None,
    progress_callback: Optional[Callable[[float], None]] = None,
    preview_callback: Optional[Callable[[dict], None]] = None,
    status_callback: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> RunResult:
    """Run the full sort pipeline. Raises Cancelled if cancel_event is set."""
    def check():
        if cancel_event and cancel_event.is_set():
            raise Cancelled()

    def status(msg: str):
        if status_callback:
            status_callback(msg)

    def progress(value: float):
        if progress_callback:
            progress_callback(value)

    progress(0.0)
    run_start = time.perf_counter()
    timings: dict[str, float] = {}
    notices: list[str] = []

    results_path = results_path or tc_store.default_path()
    fixes = tc_fixes.Fixes(tc_fixes.fixes_path(results_path))  # raises if the user's fixes cannot be read
    try:
        if not dry_run and fixes.waiting(dest_root):  # before the scan, which could list a file that is about to move
            store = tc_store.Store(results_path, model_id(), log)
            try:
                tc_fixes.finish_waiting(fixes, store, dest_root, log)
            finally:
                store.close()
    finally:
        fixes.close()

    log.info("Source : %s", source)
    log.info("Output : %s", dest_root)
    log.info("Mode   : %s", "MOVE" if move else "COPY")
    if not use_exif_timestamps:
        log.warning("EXIF fallback: disabled. Files without timestamp-style names are skipped.")
    if dry_run:
        log.info("*** DRY RUN -- no files will be touched ***")

    # 1. Find the files
    check()
    status("Scanning files…")
    source_map: dict[str, set[str]] = {}
    events = group_events(source, recursive=recursive, use_exif_timestamps=use_exif_timestamps,
                          event_source_map=source_map, log=log)
    total_files = sum(len(v) for v in events.values())
    if not events:
        log.warning("No matching files found in %s", source)
    if sharpness and not is_cv2_available():
        log.warning("Pick sharpest frame needs OpenCV, which is not available; keeping every photo.")
        sharpness = False

    files: list[tuple[str, Path, str]] = []  # (event key, path, content key)
    left_out = unreadable = 0
    for event_key, group in sorted(events.items()):
        check()
        if sharpness:
            group, dropped = keep_sharpest(group, log)
            left_out += dropped
        for path in group:
            try:
                files.append((event_key, path, tc_store.content_key(path)))
            except OSError as e:
                unreadable += 1
                log.warning("Skipping unreadable file (%s): %s", e, path)
    photos = sum(1 for _, p, _ in files if p.suffix.lower() in IMAGE_EXTS)
    log.info("Found %d photos and %d videos", photos, len(files) - photos)
    timings["scan"] = time.perf_counter() - run_start
    progress(0.05)

    # 2. Identify whatever has no saved result
    store = tc_store.Store(results_path, model_id(), log)
    fixes = None
    try:
        raws, combine, matcher, reused = _identify(
            files, store, country, region, name_birds, device, confidence, log, timings, notices,
            check, status, progress, preview_callback)

        # 3. Decide names and destinations, then copy or move
        check()
        status("Previewing (dry run)…" if dry_run else "Copying files…")
        sort_start = time.perf_counter()
        # Read again: identifying can take hours, and another window may have saved fixes meanwhile.
        fixes = tc_fixes.Fixes(tc_fixes.fixes_path(results_path))
        from tc_birds import common_names

        def reading_of(key):
            r = tc_labels.read(raws[key], combine, confidence=confidence, country=country, region=region,
                               match_bird=matcher.match if matcher else None, bird_names=common_names())
            r.animals = tc_labels.names_in(r.animals)
            return r
        with ThreadPoolExecutor(8) as pool:  # reading a photo's time and camera is mostly waiting for the disk
            moments = list(pool.map(lambda f: read_moment(f[1]) if f[1].suffix.lower() in IMAGE_EXTS else (None, None),
                                    files))
        check()
        shots = [tc_bursts.Shot(camera, when, reading_of(key)) for (camera, when), (_, _, key) in zip(moments, files)]
        bursts = tc_bursts.group(shots)
        # Names are settled as if no fixes existed, so fixing one photo never changes its neighbours.
        answers = tc_bursts.agree(shots, bursts)
        _set_aside(files, moments, answers, store, reject_blurry, status, check)
        jobs = [tc_plan.Job(path, event_key, r.animals, r.status, by_burst=bool(how), fixed=fixes.get(key))
                for (event_key, path, key), (r, how) in zip(files, answers)]
        plan = tc_plan.make_plan(jobs, dest_root, source, store, same_content=is_already_copied, move=move,
                                 subfolders=subfolders, full_hash=compute_file_sha256 if dedupe_exact else None,
                                 step=lambda i: check())

        def step(i):
            check()
            progress(0.90 + 0.10 * i / max(len(plan), 1))

        tc_plan.execute(plan, dest_root, store, log, dry_run=dry_run, step=step,
                         answered=lambda i: fixes.latest(files[i][2]) != jobs[i].fixed)
        if not dry_run:
            _follow_answers(plan, jobs, files, fixes, dest_root, store, subfolders, log)
        records = _records(plan, jobs, files, moments, answers, bursts, raws, store, source, dest_root,
                           subfolders=subfolders, move=move, dry_run=dry_run)
    finally:
        store.close()
        if fixes is not None:
            fixes.close()
    timings["sort_files"] = time.perf_counter() - sort_start
    timings["total_pipeline"] = time.perf_counter() - run_start

    failed = sum(1 for a in plan if a.error)
    changed = [a for a in plan if a.kind in (tc_plan.COPY, tc_plan.MOVE, tc_plan.RELABEL) and not a.error]
    stats = Counter(a.folder for a in changed)
    kinds = Counter(a.kind for a in plan if not a.error)
    sources = Counter(
        "filename_events" if EVENT_KEY_SOURCE_FILENAME in s
        else "exif_derived_events" if EVENT_KEY_SOURCE_EXIF in s else "mtime_derived_events"
        for s in source_map.values())
    result = RunResult(
        source=source, output=dest_root, dry_run=dry_run, total_files_scanned=total_files,
        photos=photos, videos=len(files) - photos, total_files_sorted=len(changed),
        species_counts=dict(sorted(stats.items(), key=lambda x: (-x[1], x[0]))),
        review_files=stats.get(tc_labels.REVIEW, 0), phase_timings=timings,
        event_key_sources={k: sources.get(k, 0)
                           for k in ("filename_events", "exif_derived_events", "mtime_derived_events")},
        exact_duplicates_skipped=kinds[tc_plan.DUPLICATE], already_sorted_skipped=kinds[tc_plan.SKIP],
        relabeled=kinds[tc_plan.RELABEL],
        birds_named=sum(1 for j in jobs if any(a.cls == "aves" and a.level == tc_labels.SPECIES for a in j.animals)),
        results_reused=reused, burst_photos_left_out=left_out, unreadable=unreadable + failed, notices=notices,
        damaged=sum(1 for _, _, key in files if raws[key]["error"]), originals_left=sum(a.original_left for a in plan),
        records=records, known_names=names_that_live_here(combine, country, region),
    )

    # 4. Reports
    if not dry_run and files:
        details = [{
            "file": a.src.relative_to(source).as_posix(),
            "animals": [{"name": x.name, "confidence": round(x.score, 3)} for x in j.animals],
            "result": j.status, "action": a.kind if not a.error else "failed",
            "output": a.dst.relative_to(dest_root).as_posix() if a.dst else None,
            "name_from_burst": j.by_burst, "fixed_by_user": j.fixed,
        } for a, j in zip(plan, jobs)]
        # The files are already sorted, so a report that is open in Excel must not look like a failed sort.
        try:
            result.report_path = write_report(result, details, log)
            if report_csv is not None:
                result.csv_report_path = write_species_csv(dest_root, dict(stats), log, csv_path=report_csv)
        except OSError as e:
            log.warning("Could not write a report: %s", e)
            notices.append("a report could not be written. If it is open in another program, close it.")

    log.info("")
    log.info("=== SORTING COMPLETE ===")
    for species, count in result.species_counts.items():
        log.info("%-36s  %5d", species, count)
    log.info("%-36s  %5d", "TOTAL", result.total_files_sorted)
    for note in format_run_summary(result)["notes"]:
        log.info("%s", note)
    log.info("TIMINGS (s) | %s", " ".join(f"{k}={v:.1f}" for k, v in timings.items()))
    n = result.total_files_sorted
    status(f"Complete — {n} file{'s' if n != 1 else ''} sorted")
    progress(1.0)
    return result


def _follow_answers(plan, jobs, files, fixes, dest_root, store, subfolders, log):
    """Give every copy the app put in the output its latest answer.

    That covers identical copies not matched to a source file, and fixes another window saved during this sort.
    """
    taken = set()
    for action, job, (_, _, key) in zip(plan, jobs, files):
        answer = fixes.latest(key)
        if not answer or action.error or action.kind == tc_plan.DUPLICATE:
            continue
        late = answer != job.fixed
        job.fixed = answer
        for n, path in enumerate([action.dst, *action.extra]):
            if n == 0 and not late or \
                    not store.placement(dest_root, path.relative_to(dest_root).as_posix()) or \
                    tc_plan.right_place(dest_root, path, answer, subfolders) or not path.exists():
                continue
            dst = tc_plan.free_path(dest_root, job.when, answer, path.suffix, subfolders, taken)
            try:
                tc_plan.refile(dest_root, path, dst, answer, store)
            except OSError as e:
                log.warning("Could not move a copy of %s: %s", action.src.name, e)
                continue
            if n == 0:
                action.dst, action.actual = dst, answer
            else:
                action.extra[n - 1] = dst


def _set_aside(files, moments, answers, store, reject_blurry, status, check) -> None:
    """Take photos of scenery and useless blurs out of Review. Changes answers in place."""
    def filename_time(path):
        m = EVENT_PATTERN.match(path.name)
        try:
            return datetime.strptime(m[1], "%Y%m%d_%H%M%S") if m else None
        except ValueError:
            return None

    def answer(i, folder):
        reading, how = answers[i]
        answers[i] = replace(reading, status=folder), how

    seen = [tc_scenery.Seen(path.parent, key, when or filename_time(path), reading)
            for (_, path, key), (_, when), (reading, _) in zip(files, moments, answers)]
    found = tc_scenery.find(seen, check)
    for i, (_, _, key) in enumerate(files):
        if not tc_scenery.could_be(answers[i][0]):
            continue
        # Remembered, because part of a card may show too little, or only the empty photos of a perch.
        verdict, before = found.get(i, 0), store.fact(key, "scenery") or 0
        if verdict and verdict != before and abs(verdict) >= abs(before):
            store.set_fact(key, "scenery", verdict)
        else:
            verdict = before
        if verdict > 0:
            answer(i, "blank")
    store.flush()  # or another window could not save anything until this sort is done

    if not reject_blurry:
        return
    doubtful = [i for i, (_, path, _) in enumerate(files)
                if answers[i][0].status == "review" and not answers[i][0].subject and path.suffix.lower() in IMAGE_EXTS]
    unknown = [i for i in doubtful if store.fact(files[i][2], "color") is None]
    if unknown:
        status("Looking for blurry photos…")
        with ThreadPoolExecutor(4) as pool:
            for start in range(0, len(unknown), 16):
                check()
                some = unknown[start:start + 16]
                for i, numbers in zip(some, pool.map(lambda i: tc_blur.measure(files[i][1]), some)):
                    if numbers:
                        store.set_fact(files[i][2], "sharpness", numbers[0])
                        store.set_fact(files[i][2], "color", numbers[1])
                store.flush()
    for i in doubtful:
        sharpness, color = (store.fact(files[i][2], name) for name in ("sharpness", "color"))
        if color is not None and tc_blur.is_blurred(sharpness, color):
            answer(i, "reject")


def _records(plan, jobs, files, moments, answers, bursts, raws, store, source, dest_root, *, subfolders, move,
             dry_run):
    """One record per file for the Check tab, saying where each file really is."""
    burst_of = {i: n for n, burst in enumerate(bursts) for i in burst}
    records = []
    for i, (action, job, (event_key, path, key), (camera, taken), (reading, how)) in enumerate(
            zip(plan, jobs, files, moments, answers)):
        if action.kind == tc_plan.DUPLICATE:
            continue
        paths = []
        if not dry_run and not action.error:
            paths = [action.dst] + [p for p in action.extra
                                    if store.placement(dest_root, p.relative_to(dest_root).as_posix())]
        names = list(action.actual or action.names)
        frame, box = reading.boxes.get(names[0]) or reading.best or (0, None)
        frames = raws[key]["frames"]
        records.append(tc_fixes.Record(
            key=key, source=path, when=event_key, root=dest_root, subfolders=subfolders, names=names,
            suggested=list(action.automatic), status=job.status, paths=paths,
            score=next((a.score for a in job.animals if a.name == names[0]), 0.0),
            is_original=bool(paths) and source in paths[0].parents and (not move or action.kind == tc_plan.SKIP),
            renamed=how == tc_bursts.ANOTHER, by_burst=bool(how), burst=burst_of.get(i), fixed=job.fixed is not None and (not paths or names == job.fixed or path in paths),
            at=frames[frame].get("at") if frame < len(frames) else None, box=box,
            camera=camera, taken=taken))
    return records


def _identify(files, store, country, region, name_birds, device, confidence, log, timings, notices,
              check, status, progress, preview_callback):
    """Raw results for every file, by content key, loading models only for what is missing.

    Returns (raws, combine, matcher, number of files whose saved result was reused).
    """
    from tc_birds import BirdMatcher, common_names, region_key
    from tc_identify import readable
    place = region_key(country, region) if name_birds else None
    if name_birds and place is None and files:
        log.info("Birds are not named: choose a country (and state) so the app knows which birds are possible.")
    matcher = BirdMatcher(place) if place else None

    raws: dict[str, dict] = {}
    todo: dict[str, Path] = {}
    reused = 0
    for _, path, key in files:
        if key in raws or key in todo:
            continue
        raw = store.get(key)
        # A file that failed is tried again only if it can be read now, so a broken
        # video does not make every later run load the models.
        if raw is None or (raw["error"] and readable(path, path.suffix.lower() in VIDEO_EXTS)):
            todo[key] = path
        else:
            raws[key] = raw
    reused = sum(1 for _, _, key in files if key in raws)
    paths = {key: path for _, path, key in files}
    unnamed = [k for k, raw in raws.items() if tc_labels.missing_features(raw)] if matcher else []

    if not files:
        return raws, None, matcher, 0
    load_start = time.perf_counter()
    encoder = model = None
    use_gpu = False
    if todo or unnamed:
        status("Loading models (the first run downloads them)…")
        use_gpu = resolve_use_gpu(device, log)
    # SpeciesNet first: it matters more if the GPU is short of memory.
    model = load_model(log, use_gpu=use_gpu) if todo else None
    check()
    if matcher and (todo or unnamed):
        try:
            encoder = load_bird_encoder(log, use_gpu)
        except Exception as e:
            log.warning("The bird model could not be loaded (%s).", e)
            notices.append("birds not named this time: the bird model could not be loaded. Sort again to name them.")
    check()
    combine = make_combiner(model.ensemble if model else load_rules(log), country, region)
    timings["load_model"] = time.perf_counter() - load_start
    progress(0.10)

    def names_for(raw, least):
        return tc_labels.interpret(raw, combine, confidence=least, country=country, region=region,
                                   match_bird=matcher.match if matcher else None, bird_names=common_names())

    if not todo and not (unnamed and encoder):
        return raws, combine, matcher, reused

    from tc_identify import Identifier
    start = time.perf_counter()
    who = Identifier(model.detector if model else None, model.classifier if model else None, encoder, log,
                     has_animal=lambda raw: names_for(raw, 0.40)[1] == "ok")
    photos = {p: k for k, p in todo.items() if p.suffix.lower() in IMAGE_EXTS}
    videos = {p: k for k, p in todo.items() if p.suffix.lower() in VIDEO_EXTS}
    # A video costs about four photos; weigh it that way so the bar moves evenly.
    total = len(unnamed) + len(photos) + 4 * len(videos)
    done = 0

    def advance(weight, text):
        nonlocal done
        done += weight
        status(text)
        progress(0.10 + 0.80 * done / total)
        check()

    try:
        for n, key in enumerate(unnamed, 1):
            if encoder and who.finish(paths[key], raws[key], paths[key].suffix.lower() in VIDEO_EXTS):
                store.put(key, raws[key])
            store.flush()
            advance(1, f"Naming birds: {n} of {len(unnamed)}")
        for kind, batch, weight in (("photos", photos, 1), ("videos", videos, 4)):
            for n, (path, raw) in enumerate(getattr(who, kind)(list(batch)), 1):
                key = batch[path]
                raws[key] = raw
                store.put(key, raw)
                store.flush()  # every time, so another window never waits long to save a fix
                if preview_callback and kind == "photos" and (n % 8 == 1 or n == len(batch)):
                    animals = [a for a in names_for(raw, confidence)[0] if a.level < tc_labels.HUMAN]
                    if animals:
                        top = max(animals, key=lambda a: a.score)
                        preview_callback({"filepath": str(path), "species": top.name, "prediction_score": top.score})
                advance(weight, f"Identifying {kind}: {n} of {len(batch)}")
    finally:
        store.flush()
        who.close()
    timings["inference"] = time.perf_counter() - start
    return raws, combine, matcher, reused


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
        # Tall enough for two rows of pictures in the Check tab, when the screen allows it.
        scale = ctk.ScalingTracker.get_window_scaling(self.root) or 1.0
        self.root.geometry(f"820x{max(500, min(840, int(self.root.winfo_screenheight() / scale) - 90))}")
        self.root.resizable(True, True)
        self.root.minsize(680, 500)
        self.root.configure(fg_color=THEME["bg"])

        self._q: queue.Queue = queue.Queue()
        self._running = False
        self._busy = False
        self._anim_tick = 0.0
        self._cancel_event = threading.Event()
        self._update_reply: Optional[queue.Queue] = None  # while GitHub is being asked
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
        self.root.after(1500, self._look_for_update)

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

        # Shown under the header only when there is a newer version.
        self._header = hdr
        self.update_btn = ctk.CTkButton(
            self.root, text="", height=30, corner_radius=0, fg_color=CARD, hover_color=CLOSE_H, text_color=TEXT,
            font=ctk.CTkFont(size=12), command=lambda: webbrowser.open(tc_update.PAGE))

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
        self.tabs.add("Check")
        self._check_tab_name = "Check"
        # Equal-width tabs: fix the segmented button's total width and turn off
        # dynamic resizing so its four weight-1 columns split evenly instead of
        # sizing to each label's length.
        self.tabs._segmented_button.configure(
            dynamic_resizing=False, width=460, height=32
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
        ), "Also write a spreadsheet-friendly _sort_report.csv of species counts to the output folder.").pack(side="left", padx=(0, 22))

        self.birds_var = ctk.BooleanVar(value=self._settings["name_birds"])
        tip(ctk.CTkCheckBox(
            chk_row2, text="Name bird species", variable=self.birds_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Use a second model to name birds. Needs a country (and state in the USA). "
           "The first run downloads about 1.7 GB. Birds it isn't sure about stay in Bird.").pack(side="left")

        chk_row3 = ctk.CTkFrame(opts, fg_color="transparent")
        chk_row3.pack(fill="x", padx=16, pady=(0, 8))

        self.reject_var = ctk.BooleanVar(value=self._settings["reject_blurry"])
        tip(ctk.CTkCheckBox(
            chk_row3, text="Put blurry photos in Reject", variable=self.reject_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Photos too blurry to use go to a Reject folder instead of Review, so you don't have to check them. "
           "Photos where an animal was recognized are never rejected.").pack(side="left", padx=(0, 22))

        self.updates_var = ctk.BooleanVar(value=self._settings["check_updates"])
        tip(ctk.CTkCheckBox(
            chk_row3, text="Tell me about new versions", variable=self.updates_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white", command=self._on_updates_toggled,
        ), "Once a day, ask GitHub whether there is a newer version. Nothing is downloaded, and nothing about "
           "you or your photos is sent.").pack(side="left")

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

        # ── Check tab (results as pictures, with fixes) ──────────────────
        results = tc_store.default_path()
        quiet = logging.getLogger("trailcam_check")
        fixer = tc_fixes.Fixer(lambda: tc_fixes.Fixes(tc_fixes.fixes_path(results)),
                               lambda: tc_store.Store(results, model_id(), quiet, wait=5))
        self.check = tc_check.CheckTab(self.tabs.tab("Check"), ctk, THEME, fixer, self._on_check_count,
                                       self._settings["tile_size"], lambda size: save_config({"tile_size": size}))

    def _on_check_count(self, count: int):
        """Show on the tab itself how many files need a look."""
        name = f"Check ({count:,})" if count else "Check"
        if name != self._check_tab_name:
            current = self.tabs.get() == self._check_tab_name
            self.tabs.rename(self._check_tab_name, name)
            self._check_tab_name = name
            if current:
                self.tabs.set(name)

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
                    busy = "Loading models" in value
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
                    self.check.set_busy(False)
                    done = self._pending_result if value == "ok" else None
                    if done is not None:
                        self.check.show(done.records, done.known_names)
                    else:
                        self.check.clear("The last sort did not finish. Sort again to check the results here.")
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
            # Model loading runs as a single atomic call and cannot be
            # interrupted partway; cancel takes effect the moment it returns.
            # Recolour the bar + status amber so the pending cancel is obvious
            # even though the bar keeps animating (work IS still happening).
            self.progress.configure(progress_color=WARN_AMBER)
            self.status_label.configure(
                text="⚠ Cancelling — finishing loading first…",
                text_color=WARN_AMBER,
            )
            self._append_log(
                "Cancelling — loading the models can't be stopped midway; "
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
            self._q.put(("preview", {
                "image": im,
                "size": (im.width, im.height),
                "species": candidate.get("species") or "Unknown",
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

    def _on_updates_toggled(self) -> None:
        save_config({"check_updates": self.updates_var.get()})
        self._look_for_update()

    def _look_for_update(self) -> None:
        """Say so when there is a newer version, asking at most once a day and never holding up the window."""
        if not self.updates_var.get():
            self.update_btn.pack_forget()
            return
        config = load_config()
        self._say_newer(config.get("update_latest"))
        if self._update_reply is not None or not tc_update.due(config.get("update_checked"), time.time()):
            return
        self._update_reply = reply = queue.Queue()
        threading.Thread(target=lambda: reply.put(tc_update.latest()), daemon=True).start()
        self.root.after(500, self._update_answer)

    def _update_answer(self) -> None:
        try:
            version = self._update_reply.get_nowait()
        except queue.Empty:
            self.root.after(500, self._update_answer)
            return
        self._update_reply = None
        save_config({"update_checked": time.time(), **({"update_latest": version} if version else {})})
        if version:
            if self.updates_var.get():
                self._say_newer(version)

    def _say_newer(self, version) -> None:
        if tc_update.newer(version, __version__):
            self.update_btn.configure(text=f"Version {version.strip().lstrip('v')} is out. Click to see what's new.")
            self.update_btn.pack(fill="x", after=self._header)
        else:
            self.update_btn.pack_forget()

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
            "name_birds": self.birds_var.get(),
            "reject_blurry": self.reject_var.get(),
            "check_updates": self.updates_var.get(),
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
        self.check.set_busy(True)
        self.root.after(100, self._poll)

        log = logging.getLogger("trailcam_gui")
        log.setLevel(logging.DEBUG)
        log.handlers.clear()
        handler = _QueueHandler(self._q)
        handler.setFormatter(logging.Formatter(LOG_FMT_SHORT))
        log.addHandler(handler)

        country = self.country_var.get().strip() or None
        region = self.region_var.get().strip() or None

        # Read every setting here: Tk variables are not safe to read from the worker thread.
        settings = dict(
            source=source.resolve(),
            dest_root=dest_root,
            confidence=self.conf_var.get(),
            country=country,
            region=region,
            move=self.move_var.get(),
            dry_run=self.dry_var.get(),
            subfolders=self.subfolders_var.get(),
            sharpness=self.sharpness_var.get(),
            dedupe_exact=self.dedupe_var.get(),
            recursive=self.recursive_var.get(),
            use_exif_timestamps=self.exif_var.get(),
            device=self._device_value(),
            name_birds=self.birds_var.get(),
            reject_blurry=self.reject_var.get(),
            report_csv=(dest_root / "_sort_report.csv") if self.csv_var.get() else None,
        )

        def worker():
            try:
                result = run_sort(
                    **settings,
                    log=log,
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
            except tc_fixes.FixesUnreadable as e:
                log.error("%s", e)
                self._q.put(("error", str(e)))
                self._q.put(("done", "error"))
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
    parser.add_argument("--video-match-mode", choices=VIDEO_MATCH_MODES, default=None,
                        help="Retired in 1.5 and ignored: videos are now identified from their own frames.")
    parser.add_argument("--no-bird-names", action="store_true",
                        help="Do not name bird species; file every bird as Bird.")
    parser.add_argument("--no-reject", action="store_true",
                        help="Leave blurry photos in Review instead of moving them to Reject.")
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
                        help="Retired in 1.5 and ignored: every file is identified by itself.")
    parser.add_argument("--device", choices=DEVICE_CHOICES, default="auto",
                        help="Processing device: auto (GPU if usable, else CPU; default), "
                             "cpu, or gpu (NVIDIA/CUDA).")
    parser.add_argument("--checkpoint-file", default=None,
                        help="Retired in 1.5 and ignored: results are saved automatically.")
    parser.add_argument("--resume-from-checkpoint", action="store_true",
                        help="Retired in 1.5 and ignored: results are saved automatically.")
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

    for option, given in (("--video-match-mode", args.video_match_mode),
                          ("--event-window-seconds", args.event_window_seconds),
                          ("--checkpoint-file", args.checkpoint_file),
                          ("--resume-from-checkpoint", args.resume_from_checkpoint)):
        if given:
            log.warning("%s no longer does anything (retired in 1.5) and was ignored.", option)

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

    try:
        run_sort(
            source=source,
            dest_root=dest_root,
            confidence=confidence_threshold,
            country=args.country,
            region=args.region,
            move=args.move,
            dry_run=args.dry_run,
            log=log,
            subfolders=not args.no_subfolders,
            sharpness=args.sharpest,
            dedupe_exact=args.dedupe_exact,
            use_exif_timestamps=args.use_exif_timestamps,
            recursive=not args.no_recursive,
            device=args.device,
            name_birds=not args.no_bird_names,
            reject_blurry=not args.no_reject,
            report_csv=Path(args.report_csv).resolve() if args.report_csv else None,
        )
    except tc_fixes.FixesUnreadable as e:
        log.error("%s", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
