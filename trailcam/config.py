"""Constants, theme, persisted settings, checkpoints, and run-summary models."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

__version__ = "1.4.2"


# Amber accent used to signal a pending cancel (progress bar + status text).
# Status accents, as (light, dark) so they re-theme with appearance mode.
WARN_AMBER = ("#b8791f", "#d4912f")


# Red accent used for the error banner on the summary card.
ERROR_RED = ("#b23b3b", "#c0392b")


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

    banner = ("dry_run", "DRY RUN — no files were moved.") if result.dry_run else None

    return {
        "rows": rows,
        "total": result.total_files_sorted,
        "timing": timing,
        "reports": reports,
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


def resolve_confidence_threshold(
    confidence: Optional[float],
    profile: str = "balanced",
) -> float:
    """Resolve confidence threshold from explicit value or named profile."""
    if confidence is not None:
        return confidence
    return CONFIDENCE_PROFILES.get(profile, CONFIDENCE_PROFILES["balanced"])


# SpeciesNet weights on the Addax HuggingFace mirror, pinned to an exact commit.
# To adopt a newer upstream model, update the revision (and verify info.json's
# "version") in a release — never track the moving "main" branch.
MODEL_HF_REPO = "Addax-Data-Science/SPECIESNET-v4-0-2-A"


MODEL_HF_REVISION = "49bfed106dee7995fb96d22ebbcfd5fd91edf036"  # v4.0.2a


# Labels that never represent an identified wild species (matched against the
# sanitized, lower-cased most-specific label part).
_NON_SPECIES_LABELS = {"blank", "unknown", "animal", "no cv result"}


# Additionally suppressed from the live preview only: people and vehicles are
# valid sort categories with their own folders, but should not be shown as the
# preview's representative "confident wild animal".
_PREVIEW_EXTRA_EXCLUDED = {"human", "person", "vehicle"}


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
    report_path: Optional[Path] = None
    csv_report_path: Optional[Path] = None
    checkpoint_path: Optional[Path] = None
