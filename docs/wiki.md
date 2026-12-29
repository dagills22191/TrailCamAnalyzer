# TrailCam Sorter — Wiki

> Version 1.7.0 · Python app + Windows installer

---

## Table of Contents

1. [Overview](#overview)
2. [How It Works](#how-it-works)
3. [Installation](#installation)
4. [First Run — Model Download](#first-run--model-download)
5. [GUI Usage](#gui-usage)
6. [Command-Line Usage](#command-line-usage)
7. [All Options Reference](#all-options-reference)
8. [Output Structure](#output-structure)
9. [File Naming Convention](#file-naming-convention)
10. [Key Features In Depth](#key-features-in-depth)
11. [Confidence & Routing](#confidence--routing)
12. [Helper Scripts](#helper-scripts)
13. [Report Schema](#report-schema)
14. [Developer Guide](#developer-guide)
15. [Building the Windows Installer](#building-the-windows-installer)
16. [Troubleshooting](#troubleshooting)
17. [Roadmap](#roadmap)

---

## Overview

TrailCam Sorter automatically identifies animals in trail camera photos and videos using Google's [SpeciesNet](https://github.com/google/speciesnet) AI model, then sorts the files into species-named folders with clean date-based filenames.

**What it does in one sentence:** drop in a folder of raw trail camera files → get back an organized library of `White-Tailed Deer/`, `Coyote/`, `Review/`, etc.

**Key characteristics:**
- Identifies 2,000+ species trained on 65M images (MegaDetector + EfficientNet V2 ensemble)
- Runs entirely on CPU — no GPU required
- Non-destructive by default (copy mode)
- Names birds with BioCLIP 2, choosing among the birds that occur in your state or country
- Looks at every photo and video itself
- No cloud upload — all inference runs locally

---

## How It Works

```
1. scan             Find photos and videos, read each file's capture time
2. load_model       Load the models, only if some file has no saved result
3. inference        Find each animal, identify it, and name it if it is a bird
4. sort_files       Copy or move each file to its folder
```

### Capture time

Each file is named from its own time: the `YYYYMMDD_HHMMSS` filename, else the EXIF capture date, else the file's modified time.

### Identification

- MegaDetector finds the animals, and SpeciesNet identifies each one separately.
- Birds go to BioCLIP 2, which picks among the birds listed for your state or country. A name is used only at 70% or more; otherwise the bird stays in `Bird`.
- Videos are identified from three of their own frames, then six more if nothing was found. A brief visitor can still be missed.

### Folder choice

A photo with several species gets one copy, filed under the least common one, with every name in the filename. Vague results go to `Bird`, `Squirrel`, `Mammal` or `Other Animal`.

- **People:** when a person is clearly visible (80% or more), the order is birds at 90% or more, then `Domestic Dog`, `Human`, other animals. A "wild animal" beside a person is nearly always their dog.
- **Turkeys:** when SpeciesNet is at least 60% sure of a wild turkey, that beats the bird model, and other birds in the same photo need 90%.
- **Bursts:** photos from one camera within 5 seconds of each other, and 15 seconds in all, are compared. Mammals that look alike (cats, dogs, bears, raccoons and similar) take the name with the most evidence, and `Mammal` or unsure photos take the burst's one named mammal. Birds and people are never changed this way.
- **Empty scenes:** a parked vehicle or distant shelter in a scene the model calls blank no longer sends the file to `Review`.
- **Things that never move:** a stump or log can be boxed as an animal in every photo. A file goes to `Blank` when all it shows is such a box, the classifier calls it blank, 5 other files from the same folder show the same over a day or more, and at least 90% of the boxes in that spot are blank. A feeder perch fails the last test, because named birds sit there. The decision is remembered, so sorting part of a card later changes nothing.
- **Blurry photos:** a photo with no name that is badly blurred goes to `Reject` instead of `Review`. A photo stays in `Review` when a small box marks something in it, or when the classifier gave any box an animal's name, because a blurry animal is still worth a look.
- **Bird names:** when SpeciesNet is less than 60% sure there is a bird at all, the bird model has to be 85% sure of the name instead of 70%.

### Saved results

Results are stored per file, by content, in `%LOCALAPPDATA%\TrailCamSorter\results.db`. Sorting the same files again, or with a different confidence or region, needs no new identification. Deleting that file is safe.

Fixes made in the Check tab are kept separately, in `fixes.db` in the same folder. Keep that file. If it cannot be read, a sort stops before touching anything.

**When names improve:** if a later run gives a file a better name, the app moves its own earlier copy to the new folder instead of making a second one. It never moves a named file back to a vague folder, and it leaves files you moved or renamed yourself where they are, unless you click Fix on one.

---

## Installation

### Option A — Windows Installer (recommended)

Download `TrailCamSorter-Setup.exe` from the [Releases](../../releases) page and run it. The wizard installs to Program Files, creates a Start Menu shortcut, and registers an uninstaller. No Python or conda required.

### Option B — From Source

Requires Python 3.11+ (conda recommended):

```bash
conda create -n trailcam python=3.11 pip -y
conda activate trailcam
pip install -r requirements.txt
python trailcam_sorter.py
```

Or with a plain venv:

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
python trailcam_sorter.py
```

**Dependencies:**

| Package | Purpose |
|---|---|
| `speciesnet` | Google's species classification model (pulls in PyTorch, MegaDetector, etc.) |
| `open_clip_torch` | Runs BioCLIP 2, which names birds |
| `customtkinter` | Modern GUI framework |
| `opencv-python` | Sharpness scoring (blur detection) |

---

## First Run — Model Download

On the first sort the app downloads ~2.6 GB of model weights automatically. No Kaggle or HuggingFace account is required.

**What gets downloaded:**
- ~220 MB — SpeciesNet classifier weights (EfficientNet V2), from HuggingFace
- ~670 MB — MegaDetector detector weights (YOLOv5), from GitHub
- ~1.7 GB — BioCLIP 2, from HuggingFace (skipped when **Name bird species** is off)

**Cache location:** `%USERPROFILE%\.cache\huggingface\hub\` and `%USERPROFILE%\.cache\kagglehub\`

**Progress** is shown in the Log tab every 5 seconds:
```
Downloading via HuggingFace (no account needed)
Downloading model file: 220 MB total
  Download: 46 / 220 MB (21%) — 9.08 MB/s
  Download: 116 / 220 MB (53%) — 13.90 MB/s
  ...
Downloading md_v5a.0.0.pt (670 MB)...
  Download: 150 / 670 MB (22%)
  ...
Model ready in 374.7 s
```

If the download appears stuck (no network activity in Task Manager after several minutes), kill the app, delete any partial files from the cache folders, and relaunch.

---

## GUI Usage

Launch with no arguments to open the GUI:

```bash
python trailcam_sorter.py   # from source
# or use the Start Menu shortcut after installing
```

### Options

- **Source / Output folder**, **Scan subfolders**, **Copy / Move**, **Dry Run**
- **Country / Region** — which animals and birds are possible. Birds are named only when a country is set
- **Confidence threshold** — minimum score to accept a result (default: 0.4)
- **Name bird species** — on by default
- **Species subfolders** — off puts all files flat in the output folder
- **Pick sharpest frame** — keep only the clearest photo per camera and second
- **EXIF/modified-time fallback** — for files without a timestamp in the name
- **Skip exact duplicates** — skip byte-identical files
- **Write CSV report**, **Processing** (CPU or GPU)

### Tabs

- **Log** — streaming output during a run; shows model load, download progress, inference progress, and any errors
- **Preview** — a recent photo with an animal in it, updated as the run goes
- **Check** — the last sort as pictures, doubtful ones first: photos renamed to match their burst, species with 5 files or fewer, names under 60%, then `Review`. Click a picture to see all of it, then scroll or use **−** and **+** to zoom, and drag to move around
  - **Right** keeps the name and remembers it
  - **Fix** lets you search for or type one or more names, or choose **Nothing there** or **Unsure**. The first name is the folder
  - **Nothing there** moves it to `Blank`. For a burst, it moves every photo in it
  - **Unsure** is for when you cannot tell either. It moves to `Review` and is not listed as doubtful again
  - **Reject** is for photos too blurry to use. It moves to `Reject` and is not listed again
  - **Before and after:** the big photo window shows the photos the same camera took just before and after, up to a minute away. **Look** shows one large, and **Same as this** gives your photo its name. The answer buttons are off while you look at another photo
  - **Size** makes the pictures bigger or smaller, and is remembered
  - **Undo last fix** steps back through everything since the app was opened
  - Only sorted copies move. Originals on the card are never touched, unless **Move** is on for the sort
- **Summary** — appears after a run completes with species counts and timing

### Cancel behavior

Cancel takes effect after the files being worked on finish. Loading the models cannot be interrupted. Finished identifications are kept, so the next run continues from there.

---

## Command-Line Usage

```bash
# Dry run — preview only, no files touched
python trailcam_sorter.py "D:/TrailCam/June2024" --dry-run

# Copy with geofencing
python trailcam_sorter.py "D:/TrailCam/June2024" --country USA --region VA

# Move instead of copy, custom output folder, lower confidence
python trailcam_sorter.py "D:/TrailCam/June2024" --move -o "E:/Sorted" --confidence 0.3

# Confidence preset
python trailcam_sorter.py "D:/TrailCam/June2024" --confidence-profile conservative

# Sharpest frame only per burst
python trailcam_sorter.py "D:/TrailCam/June2024" --sharpest

# Flat output (no species subfolders)
python trailcam_sorter.py "D:/TrailCam/June2024" --no-subfolders

# Top-level only (no recursive scan)
python trailcam_sorter.py "D:/TrailCam/June2024" --no-recursive

# Skip exact duplicates
python trailcam_sorter.py "D:/TrailCam/June2024" --dedupe-exact

# CSV report
python trailcam_sorter.py "D:/TrailCam/June2024" --report-csv summary.csv

# Verbose/debug output
python trailcam_sorter.py "D:/TrailCam/June2024" --verbose
```

---

## All Options Reference

| Flag | Default | Description |
|---|---|---|
| `source` (positional) | — | Folder to scan. Omit to open GUI. |
| `-o`, `--output` | `~/TrailCamAnimals` | Destination root folder |
| `-c`, `--confidence` | `0.4` | Minimum confidence 0–1; below this → `Review/` |
| `--confidence-profile` | `balanced` | Preset: `conservative` (0.60), `balanced` (0.40), `recall` (0.25) |
| `--classifier-backend` | `speciesnet` | Classifier backend (currently only speciesnet) |
| `--country` | — | ISO 3166-1 alpha-3 (e.g. `USA`) for geofencing |
| `--region` | — | US state abbreviation (e.g. `VA`); only applies when `--country USA` |
| `--move` | off | Move files instead of copying |
| `--no-subfolders` | off | Put all files flat in output folder |
| `--no-recursive` | off | Scan top-level only, skip subfolders |
| `--sharpest` | off | Keep only the sharpest image per burst (videos always included) |
| `--no-bird-names` | off | File every bird as `Bird` |
| `--no-reject` | off | Leave blurry photos in `Review` |
| `--use-exif-timestamps` | on | Use EXIF date/time when filename lacks a timestamp |
| `--no-exif-timestamps` | — | Disable EXIF fallback; require strict timestamp filenames |
| `--report-csv` | — | Path to write species/category counts CSV |
| `--dedupe-exact` | off | Skip byte-identical files by content hash |
| `--dry-run` | off | Preview only — no files created or moved |
| `-v`, `--verbose` | off | Per-file debug output |
| `--version` | — | Print version and exit |

Retired in 1.5, accepted but ignored: `--video-match-mode`, `--event-window-seconds`, `--checkpoint-file`, `--resume-from-checkpoint`.

---

## Output Structure

```
~/TrailCamAnimals/
  White-Tailed Deer/
    2022-10-08_19-15-28_White-Tailed Deer.jpg
    2022-10-08_19-15-28_White-Tailed Deer_2.jpg
    2022-10-08_19-15-28_White-Tailed Deer.mp4
  American Black Bear/
    2022-04-11_20-00-08_American Black Bear.jpg
  Coyote/
    2022-03-21_14-39-20_Coyote.jpg
  Vehicle/
    2022-03-26_15-12-03_Vehicle.jpg
  Review/
    2022-06-17_07-12-44_Review.jpg
  _sort_report.json
  _sort_dashboard.html   (optional, via render_sort_dashboard.py)
```

Special folders:
- **`Review/`** — low-confidence results and classification failures
- **`Reject/`** — photos with no name that are too blurry to use
- **`Blank/`** — files where no animal was found (worth a quick look; small, blurred or brief visitors can be missed)
- **`Bird/`, `Squirrel/`, `Mammal/`, `Other Animal/`** — the app could tell roughly what it was
- **`_sort_report.json`** — full run summary with species counts, timing, and every animal found in each file
- **`_sort_dashboard.html`** — optional visual summary generated by `scripts/render_sort_dashboard.py`

---

## File Naming Convention

**Input (what the sorter expects):**
```
20240615_083012.jpg        base image — classified
20240615_083012_1.jpg      variant in the same burst
20240615_083012_2.jpg      variant
20240615_083012.mp4        video in the same burst
```

Files that don't match this pattern fall back to EXIF timestamp, then file modified time. Use `--no-exif-timestamps` to disable fallback and require strict filenames only.

**Output:**
```
yyyy-mm-dd_HH-MM-SS_Species Name.ext
yyyy-mm-dd_HH-MM-SS_Species Name_2.ext    (collision suffix)
```

---

## Key Features In Depth

### Geofencing

`--country USA --region VA` applies a geographic range prior from wildlife databases, filtering out species implausible for your location. This improves accuracy at the cost of potentially missing genuinely rare species.

- Country: ISO 3166-1 alpha-3 (`USA`, `CAN`, `MEX`, etc.)
- Region: 2-letter US state abbreviation (`VA`, `TX`, etc.) — USA only
- Leaving both blank is safe and works everywhere

### Sharpness / Burst Deduplication

`--sharpest` scores each still image in a burst using Laplacian variance (a standard blur detection metric) and keeps only the highest-scoring frame. Useful when your camera fires 3–5 shots per trigger. Videos are always included regardless of this setting.

Requires OpenCV (`opencv-python`). If OpenCV is unavailable, the app says so in the log and keeps every photo.

### EXIF Timestamp Fallback

Enabled by default. Allows non-standard filenames like `DSCF0001.JPG` to still be grouped and named by capture time. Priority:
1. Timestamp-style filename
2. EXIF `DateTimeOriginal`
3. File modified time

### Confidence Profiles

| Profile | Threshold | Behavior |
|---|---|---|
| `conservative` | 0.60 | More goes to `Review/`, fewer false positives |
| `balanced` | 0.40 | Default — good for most use cases |
| `recall` | 0.25 | Maximizes detections, more false positives |

### Exact Duplicate Detection

`--dedupe-exact` computes a SHA-256 hash of each file's content and skips byte-identical files. Useful when importing from multiple SD cards that may overlap.

---

## Confidence & Routing

Every file is routed based on its prediction score:

| Condition | Destination |
|---|---|
| Score ≥ threshold + identified species | `Species Name/` subfolder |
| Score < threshold | `Review/` |
| Blank frame detected | `Blank/` |
| No name, and badly blurred | `Reject/` |
| Classification failure | `Review/` |
| Human / Vehicle detected | `Human/` or `Vehicle/` |

---

## Helper Scripts

All scripts live in `scripts/`.

### `benchmark_sorter.py`

Times a full identification run. Nothing is copied and saved results are not used.

```bash
python scripts/benchmark_sorter.py "D:/TrailCam/June2024" --country USA --region VA --device gpu --report-json bench.json
```

### `render_sort_dashboard.py` — HTML dashboard

Generate a local visual summary from a completed run's `_sort_report.json`:

```bash
python scripts/render_sort_dashboard.py "D:/TrailCam/June2024/_sort_report.json"

# Custom output path and title
python scripts/render_sort_dashboard.py "D:/TrailCam/June2024/_sort_report.json" \
  --output-html "D:/TrailCam/dashboard.html" \
  --title "June 2024 TrailCam Run"
```

### `apply_review_reclassifications.py` — Bulk re-label

After manually auditing `Review/`, bulk reclassify files using a CSV mapping:

**CSV format:**
```csv
filename,new_species
2024-06-15_08-30-12_Review.jpg,White-Tailed Deer
2024-06-15_08-30-20_Review.mp4,American Black Bear
```

```bash
python scripts/apply_review_reclassifications.py \
  "D:/TrailCam/June2024/Review" \
  "D:/TrailCam/June2024" \
  "D:/TrailCam/reclassify.csv"

# Copy instead of move
python scripts/apply_review_reclassifications.py ... --copy
```

---

## Report Schema

Every non-dry run writes `_sort_report.json` to the output folder:

```json
{
  "generated": "2026-12-26T16:39:01",
  "version": "1.7.0",
  "total_files_sorted": 471,
  "summary": {
    "files_scanned": 471, "photos": 350, "videos": 121,
    "files_with_a_bird_named": 4, "moved_to_a_better_folder": 0,
    "results_reused": 0, "less_sharp_burst_photos_left_out": 0, "unreadable": 0
  },
  "timings_seconds": { "scan": 0.2, "load_model": 7.7, "inference": 95.5, "sort_files": 3.6, "total_pipeline": 107.1 },
  "event_key_sources": { "filename_events": 0, "exif_derived_events": 310, "mtime_derived_events": 90 },
  "duplicate_handling": { "exact_duplicates_skipped": 0, "already_sorted_skipped": 0 },
  "species_counts": { "White-Tailed Deer": 172, "Blank": 77 },
  "files": [
    {
      "file": "Cam1/DSCF0001.JPG",
      "animals": [ { "name": "White-Tailed Deer", "confidence": 0.992 } ],
      "result": "ok",
      "action": "copy",
      "output": "White-Tailed Deer/2024-06-15_08-30-12_White-Tailed Deer.jpg",
      "name_from_burst": false,
      "fixed_by_user": null
    }
  ]
}
```

---

## Developer Guide

### Running tests

```bash
conda activate trailcam
python -m pytest -q
```

Tests live in `tests/` and cover:

| File | What it tests |
|---|---|
| `test_sharpness.py` | Blur detection, OpenCV fallback |
| `test_grouping.py` | Event grouping logic |
| `test_path_validation.py` | Output path safety checks |
| `test_labels.py` | Names, folders and species order |
| `test_store.py` | Saved results |
| `test_plan.py` | Copy, move and relabel decisions |
| `test_identify.py` | Photo and video identification with stand-in models |
| `test_nothing_lost.py` | Whole runs: every file sorted or counted |
| `test_run_summary.py` | Summary card content |
| `test_review_reclassifications.py` | Bulk reclassification script |
| `test_dashboard.py` | Dashboard render |
| `test_display_path.py` | Path display formatting |
| `test_startup_settings.py` | Settings persistence |
| `test_theme.py` | Theme/appearance mode |

### Code structure

| File | What it does |
|---|---|
| `trailcam_sorter.py` | GUI, command line, scanning, model download, `run_sort()` |
| `tc_identify.py` | Runs the models over photos and videos |
| `tc_birds.py` | Bird lists and the BioCLIP 2 matcher |
| `tc_labels.py` | Turns raw results into names and folders (no models needed) |
| `tc_bursts.py` | Makes mammal photos from one burst agree |
| `tc_fixes.py` | Saves, applies and undoes the user's fixes |
| `tc_check.py` | The Check tab |
| `tc_scenery.py` | Finds boxes round things that never move |
| `tc_blur.py` | Measures how blurred a photo is |
| `tc_update.py` | Asks GitHub for the newest version number |
| `tc_plan.py` | Decides what to copy, move or leave alone, then does it |
| `tc_store.py` | Saved results |
| `tools/` | Regenerates `data/birds.json` and `data/bird_text.npz` |

---

## Building the Windows Installer

Requires:
- A virtual environment or conda env with `pip install -r requirements.txt pyinstaller`
- [Inno Setup 6](https://jrsoftware.org/isinfo.php) (installable via `winget install JRSoftware.InnoSetup`)

```powershell
# Standard build (onedir + installer)
.\installer\build.ps1

# Override tool paths if auto-detection fails
.\installer\build.ps1 `
  -PyInstallerExe ".\.venv\Scripts\pyinstaller.exe" `
  -PythonExe ".\.venv\Scripts\python.exe"

# Also build portable single-file exe
.\installer\build.ps1 -OneFile

# Skip Inno Setup step (just produce dist\TrailCamSorter\)
.\installer\build.ps1 -SkipInstaller
```

**Outputs:**
- `installer/output/TrailCamSorter-Setup.exe` — full installer (~216 MB)
- `dist/TrailCamSorter-Portable.exe` — portable single-file exe (if `-OneFile`)

The first build on a new machine takes 15–30 minutes (PyInstaller cold-analyses all of PyTorch). Subsequent builds reuse the cache and are faster.

Installing the new build over an existing installation does **not** require uninstalling first — Inno Setup detects the same `AppId` and upgrades in place.

---

## Troubleshooting

### Model download hangs on first run

1. Open Task Manager → Performance → Wi-Fi. If there is network activity, the download is in progress — it can take 5–15 minutes on a 100 Mbps connection.
2. If network is at zero, kill the app, delete any partial files from `%USERPROFILE%\.cache\huggingface\hub\` and `%USERPROFILE%\.cache\kagglehub\`, and relaunch.
3. Check the Log tab for progress lines. If you see "Downloading model file: 220 MB total" with no subsequent updates, the progress hook may not have taken effect — verify you have the latest installer build.

### App hangs at "Loading model..." with no network activity

This is usually a GPU probe hang. The app sets `CUDA_VISIBLE_DEVICES=-1` to force CPU mode and avoid this, but some systems still trigger it. Workaround: set the environment variable manually before launching:
```powershell
$env:CUDA_VISIBLE_DEVICES = "-1"
python trailcam_sorter.py
```

### Sharpness scoring not working

`--sharpest` requires OpenCV (`opencv-python`). If it's missing, every photo is kept. Install it:
```bash
pip install opencv-python
```

### Geofencing not improving accuracy

- Use ISO 3166-1 alpha-3 for country (`USA`, not `US`)
- Region is 2-letter state (`VA`, not `US-VA`), and only applies when `--country USA`
- Leaving both blank is always safe

### Some species show Latin names instead of common names

This is a quirk of the SpeciesNet label set — not every species has a common name populated in the model's taxonomy. Species without a common name display their scientific name. A future enhancement may add a lookup table to normalize these.

### Files not grouped correctly

If files from the same burst end up in different events, check that filenames follow the `YYYYMMDD_HHMMSS` pattern. If they use non-standard names, ensure EXIF fallback is enabled (it is by default). Use `--verbose` to see which timestamp source was used for each event.

---

## Roadmap

See [`PLAN_phased_improvements.md`](../PLAN_phased_improvements.md) for the full tracked roadmap. Summary:

| Phase | Status | Focus |
|---|---|---|
| 1 — Safety & correctness | ✅ Complete | Path validation, clean shutdown, sharpness fallback, version flag, cancel UX |
| 2 — Run UX | 🔲 Planned | Clearer progress messaging, end-of-run summary, better error surfacing |
| 3 — Options & persistence | 🔲 Planned | Persist last-used settings, checkpoint/resume polish, CSV improvements |
| 4 — Polish | 🔲 Planned | README updates, GUI wording nits, Latin→common name label mapping |

**Deferred (future):**
- Module split (`trailcam_sorter.py` → `core/` + `ui/`) — deferred until contributors arrive
- Plugin classifier backend interface
- Local dashboard with species trends and confidence distributions
