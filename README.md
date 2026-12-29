# TrailCam Sorter

Automatically identifies animals in trail camera photos and videos using Google [SpeciesNet](https://github.com/google/speciesnet), names birds with [BioCLIP 2](https://huggingface.co/imageomics/bioclip-2), then sorts the files into species-named folders with clean date-based filenames.

## What it does

- Identifies 2000+ species (plus vehicles, birds, etc.) using Google SpeciesNet — runs on CPU, no GPU required
- **Names birds** — a second model picks among the birds that really occur in your state or country, and leaves a bird in `Bird/` when it isn't sure
- **Looks at every photo and video itself** — videos are identified from their own frames (three, then six more if nothing is found)
- **Several species in one photo** — one copy, filed under the less common one, with every name in the filename. With a person in the photo, it goes under `Domestic Dog` or `Human` unless there is a clearly identified bird
- **Check and fix** — the Check tab shows the doubtful results as pictures. Click one to zoom in. Choose **Right**, **Fix**, **Nothing there**, **Unsure** or **Reject**, and the app moves the file and remembers your answer
- **Plain folder names** — a real species, or `Bird`, `Squirrel`, `Mammal` or `Other Animal` when that's all it can tell
- Renames all output files to `yyyy-mm-dd_HH-MM-SS_Species Name.ext` for easy browsing and sorting
- Puts files with no animal found in `Blank/`, so nothing is silently left out. Skim that folder: a small or brief visitor can be missed
- Safe to re-run on the same card: files already in the output are not copied again, and saved results make a repeat run take seconds
- Puts photos too blurry to use in `Reject/`, so they never need checking (you can turn this off)
- Routes uncertain or low-confidence results to a `Review/` folder for manual inspection
- **Copy or move** — non-destructive copy by default, or move to save disk space
- **Species subfolders** — organises output into one folder per species, or dump flat into a single folder
- **Geofencing** — optionally filter predictions by country and US state to improve accuracy in your region
- **Confidence threshold** — tune how certain the model needs to be before filing a result (default 0.4)
- **Sharpest frame selection** — when your camera fires bursts, scores each frame for sharpness and keeps only the clearest one
- **EXIF timestamp fallback** — optionally use image EXIF capture date/time when filenames do not follow the expected timestamp pattern
- **Recursive or top-level scan** — walk the full source folder tree, or scan only the top-level folder
- **Exact duplicate detection** — skip byte-identical files based on content hash to avoid redundant copies
- **Pick up where it stopped** — results are saved as they are made, so a cancelled run continues instead of starting over
- **CSV summary report** — optionally write species/category counts to a CSV for spreadsheet analysis
- **Dry run mode** — preview exactly what would be copied/moved without touching any files
- **Verbose logging** — per-file debug output for troubleshooting
- Saves a `_sort_report.json` summary with species counts and every animal found in each file

**Output structure:**
```
~/TrailCamAnimals/
  White-Tailed Deer/
    2022-10-08_19-15-28_White-Tailed Deer.jpg
    2022-10-08_19-15-28_White-Tailed Deer_2.jpg
    2022-10-08_19-15-28_White-Tailed Deer.mp4
  American Black Bear/
    2022-04-11_20-00-08_American Black Bear.jpg
  Bobcat/
    2022-03-25_17-23-53_Bobcat.jpg
  Coyote/
    2022-03-21_14-39-20_Coyote.jpg
  Vehicle/
    2022-03-26_15-12-03_Vehicle.jpg
  Review/
    2022-06-17_07-12-44_Review.jpg
  _sort_report.json
  _sort_dashboard.html  (optional, via render_sort_dashboard.py)
```

## Upgrading

### To v1.7.0

- Nothing new to download, and saved results are reused.
- When you sort a card again, blurry photos move from `Review/` to `Reject/`, and photos of a stump or log that never moves go to `Blank/`. Untick **Put blurry photos in Reject** to keep the blurry ones in `Review/`.
- Once a day the app asks GitHub whether there is a newer version. Untick **Tell me about new versions** to stop it.

### To v1.6.0

- No new download, and saved results are reused: sorting an old card again takes seconds.
- Many empty scenes that went to `Review/` now go to `Blank/`. A person or vehicle far in the distance can end up there too.
- Files already sorted by 1.5 can move out of `Review/` or `Mammal/`. A file under a wrong species stays there until you fix it in the Check tab.

### To v1.5.0

- The first run downloads about 1.7 GB more, for bird names. Turn off **Name bird species** to skip it.
- Pick a country (and a state in the USA). Without one, birds are not named.
- Sort an old card again into the same output folder to give its `Bird` and Latin-named files their new names. If a later run gives a file a better name, the app moves its own earlier copy to the new folder instead of making a second one. It never moves a named file back to a vague folder, and it leaves files you moved or renamed yourself where they are.
- `Unmatched Videos/` is no longer used.

### v1.3.0 → v1.3.1 (recommended)

v1.3.1 fixes a first-run model download issue where the download could hang silently with no progress shown. If you installed v1.3.0 and experienced a freeze at "Loading model…" with no network activity, upgrade to v1.3.1.

- Model weights are now downloaded from HuggingFace (no account required) instead of Kaggle, which was affected by an API auth change in `kagglehub` 1.0
- Download progress is now shown in the Log tab for both the classifier and detector weight files
- The app no longer hangs due to GPU probe issues on CPU-only machines

To upgrade: download and run the new `TrailCamSorter-Setup.exe` — no uninstall needed. Your cached model weights are preserved.

---

## Requirements

- **Windows installer users:** no Python or conda needed — the installer bundles everything
- **From source:** [Miniconda](https://docs.anaconda.com/miniconda/) or Anaconda (Python 3.11)
- ~3 GB disk space for model weights (downloaded automatically on first run to `~/.cache/huggingface/` and `~/.cache/kagglehub/`)
- GPU optional — runs fine on CPU at ~1–3 sec/image

**Python dependencies** (installed via pip):
| Package | Purpose |
|---|---|
| `speciesnet` | Google's species classification model (pulls in PyTorch, MegaDetector, etc.) |
| `open_clip_torch` | Runs BioCLIP 2, which names birds |
| `customtkinter` | Modern GUI framework |
| `opencv-python` | Sharpness scoring (blur detection) |

## Installation

### Option A: Windows installer (recommended)

Download `TrailCamSorter-Setup.exe` from the [Releases](../../releases) page and run it. The setup wizard installs the app to Program Files, creates a Start Menu shortcut, and registers an uninstaller. No Python or conda required. Model weights (~3 GB) are downloaded on first run.

### Option B: From source

```bash
conda create -n trailcam python=3.11 pip -y
conda activate trailcam
pip install -r requirements.txt
```

## Developer quickstart

```bash
# from repo root
conda create -n trailcam python=3.11 pip -y
conda activate trailcam
pip install -r requirements.txt

# run tests
python -m pytest -q
```

### Building the Windows installer

```powershell
# from repo root
.\installer\build.ps1

# also build portable single-file executable
.\installer\build.ps1 -OneFile

# build only portable single-file executable (skip installer)
.\installer\build.ps1 -OneFileOnly
```

Notes:
- The build script now auto-detects `pyinstaller` and Inno Setup (`ISCC.exe`) where possible.
- You can override tool paths:
  - `./installer/build.ps1 -PyInstallerExe "C:/path/to/pyinstaller.exe" -InnoExe "C:/path/to/ISCC.exe"`
- Use `-SkipInstaller` to build only `dist/TrailCamSorter/`.
- Portable onefile output path: `dist/TrailCamSorter-Portable.exe`.
- Onefile startup can be slower than onedir builds because dependencies are unpacked at launch.

## Usage

**GUI (recommended):**
```bash
python trailcam_sorter.py
```

Set a country (and US state) so the app knows which birds and animals are possible. Hover over any option for what it does.

**Command line:**
```bash
# Dry run — shows what would happen, copies nothing
python trailcam_sorter.py "D:/TrailCam/June2024" --dry-run

# Copy files with optional geofencing
python trailcam_sorter.py "D:/TrailCam/June2024" --country USA --region VA

# File every bird as "Bird" (skips the bird model)
python trailcam_sorter.py "D:/TrailCam/June2024" --no-bird-names

# Move instead of copy, custom output folder, lower confidence threshold
python trailcam_sorter.py "D:/TrailCam/June2024" --move -o "E:/Sorted" --confidence 0.3

# Use a confidence preset profile (conservative|balanced|recall)
python trailcam_sorter.py "D:/TrailCam/June2024" --confidence-profile conservative

# Select classifier backend (currently speciesnet)
python trailcam_sorter.py "D:/TrailCam/June2024" --classifier-backend speciesnet

# Copy only the sharpest frame from each burst (reduces output volume)
python trailcam_sorter.py "D:/TrailCam/June2024" --sharpest

# EXIF fallback is enabled by default (good for raw SD-card imports)
python trailcam_sorter.py "D:/TrailCam/June2024" --use-exif-timestamps

# Advanced: disable fallback only if you intentionally want strict filename-only parsing
python trailcam_sorter.py "D:/TrailCam/June2024" --no-exif-timestamps

# Also write a species/category CSV summary for spreadsheets
python trailcam_sorter.py "D:/TrailCam/June2024" --report-csv "D:/TrailCam/sort-summary.csv"

# Skip exact duplicate files by content hash
python trailcam_sorter.py "D:/TrailCam/June2024" --dedupe-exact

# Flat output — all files in one folder, no species subfolders
python trailcam_sorter.py "D:/TrailCam/June2024" --no-subfolders

# Scan top-level folder only, skip subfolders
python trailcam_sorter.py "D:/TrailCam/June2024" --no-recursive

# Verbose/debug output — shows per-file detail in the log
python trailcam_sorter.py "D:/TrailCam/June2024" --verbose
```

**All options:**
```
positional:
  source              Folder to scan (recursive). Omit to open the GUI.

optional:
  -o, --output        Destination root (default: ~/TrailCamAnimals)
  -c, --confidence    Minimum confidence 0–1 (default: 0.4). Below this goes to Review/
  --confidence-profile
                      Confidence preset: conservative (0.60), balanced (0.40 default), recall (0.25)
  --classifier-backend
                      Classifier backend implementation (default: speciesnet)
  --country           ISO 3166-1 alpha-3 code (e.g. USA) — optional geofencing (see Notes)
  --region            US state abbreviation (e.g. VA) — only applies when country=USA
  --move              Move files instead of copying
  --no-subfolders     Put all files flat in the output folder instead of species subfolders
  --no-recursive      Scan only the top-level source folder; ignore subfolders
  --no-bird-names     Do not name bird species; file every bird as Bird
  --no-reject         Leave blurry photos in Review/ instead of moving them to Reject/
  --sharpest          Copy only the sharpest photo per camera and second. Videos always included.
  --use-exif-timestamps
                      Use image EXIF date/time when filenames don't match expected timestamp format (default: on)
  --no-exif-timestamps
                      Advanced: disable fallback and require strict timestamp-style filenames only
  --report-csv        Optional path to write species/category counts CSV
  --dedupe-exact      Skip exact duplicate files based on content hash
  --dry-run           Preview without touching any files
  -v, --verbose       Debug output

retired in 1.5 (accepted, but ignored):
  --video-match-mode, --event-window-seconds, --checkpoint-file, --resume-from-checkpoint
```

## Benchmark script

Times a full identification run. Nothing is copied and saved results are not used.

```bash
python scripts/benchmark_sorter.py "D:/TrailCam/June2024" --country USA --region VA --device gpu --report-json bench.json
```

## Local dashboard script

Generate a simple local HTML dashboard from `_sort_report.json` for quick visual review.

```bash
python scripts/render_sort_dashboard.py "D:/TrailCam/June2024/_sort_report.json"

# custom output path + page title
python scripts/render_sort_dashboard.py "D:/TrailCam/June2024/_sort_report.json" --output-html "D:/TrailCam/dashboard.html" --title "June 2024 TrailCam Run"
```

## Review remediation script

If you manually audit files in `Review/`, you can bulk reclassify them with a CSV mapping.

CSV format:

```csv
filename,new_species
2024-06-15_08-30-12_Review.jpg,Odocoileus Virginianus
2024-06-15_08-30-20_Review.mp4,Ursus Americanus
```

Usage:

```bash
python scripts/apply_review_reclassifications.py "D:/TrailCam/June2024/Review" "D:/TrailCam/June2024" "D:/TrailCam/reclassify.csv"

# copy instead of move
python scripts/apply_review_reclassifications.py "D:/TrailCam/June2024/Review" "D:/TrailCam/June2024" "D:/TrailCam/reclassify.csv" --copy
```

## File naming convention

The sorter expects standard trail cam filenames:
```
20240615_083012.jpg      base image (classified)
20240615_083012_1.jpg    variant
20240615_083012_2.jpg    variant
20240615_083012.mp4      video
```

Files that don't match this pattern use EXIF/modified-time fallback by default.
Use `--no-exif-timestamps` to force strict filename-only behavior.

## Notes

- Model weights are cached in `~/.cache/huggingface/` and `~/.cache/kagglehub/` after the first run
- Saved results live in `%LOCALAPPDATA%\TrailCamSorter\results.db`. Deleting that file is safe; the next run identifies everything again
- Your fixes from the Check tab live beside it in `fixes.db`. **Keep that file**: deleting it forgets every fix. If it cannot be read, the app stops before sorting instead of undoing your work
- **When names improve:** if a later run gives a file a better name, the app moves its own earlier copy to the new folder instead of making a second one. It never moves a named file back to a vague folder, and it leaves files you moved or renamed yourself where they are.
- SpeciesNet covers 2000+ species trained on 65M images (MegaDetector + EfficientNet V2 ensemble)
- On Windows, run inside a `conda activate trailcam` session or use the full Python path
- **Geofencing** (`--country`/`--region`) applies a geographic range prior from wildlife databases. Use ISO 3166-1 alpha-3 codes for country (e.g. `USA`, not `US`) and 2-letter state abbreviations for region (e.g. `VA`, not `US-VA`). Region is only supported for USA. Leaving both blank is safe.
- **Sharpness / blur detection** (`--sharpest`) scores each image in a burst using Laplacian variance and keeps only the highest-scoring frame. Useful for reducing output when your camera fires 3–5 shots per trigger. Videos are always copied regardless of this setting.
- **EXIF timestamp fallback** is enabled by default and lets non-standard image filenames (for example `DSCF0001.JPG`) still be grouped and named by capture time. If EXIF is unavailable/unreadable, file modified time is used as a fallback. These derived times are also used in output filenames. Use `--no-exif-timestamps` for strict filename-only behavior.
- `--no-exif-timestamps` is an advanced troubleshooting option. Most users should leave fallback enabled, especially when importing directly from SD cards.
- **Dry run naming** simulates collision handling, so planned destination names include suffixes (`_2`, `_3`, etc.) just like real runs when files already exist.

## Report schema (quick reference)

Each non-dry run writes `_sort_report.json` to the output folder.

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

## Credits

- [SpeciesNet](https://github.com/google/speciesnet) and MegaDetector find and identify animals.
- [BioCLIP 2](https://huggingface.co/imageomics/bioclip-2) (Imageomics Institute, MIT license) names birds.
- The lists of birds per state and country were made with the [BirdNET](https://github.com/birdnet-team) location model (Cornell Lab of Ornithology and Chemnitz University of Technology).
