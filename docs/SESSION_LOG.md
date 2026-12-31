# Session Log

Newest first. Each entry cites its commits; `git log` is the full backstop.

## 2026-12-29 — 1.7.0 (built, not released)

- **Reject:** badly blurred photos without a name go to `Reject` instead of `Review`, and there is a Reject button. It takes 9 of 1,038 `Review` files on the woods set and none on the winter card. An earlier version took 19 and 2, but on an unseen card it rejected a deer seen through a fogged lens, so a photo with a small box or an animal name on any box now stays in `Review`.
- **Things that never move** go to `Blank` when the classifier calls the box blank, others from the same folder show it over a day or more, and 90% of the boxes in that place are blank. Winter card: `Review` 878 to 227. Woods: 32 files. Feeder card: 4, all a stump. Without the 90% test it also took 3 birds on a perch and a squirrel.
- **Before and after:** the big photo window shows the same camera's photos on either side, with **Same as this**.
- **Bird names:** when SpeciesNet is under 60% sure of a bird, the bird model must be 85% sure of the name.
- **Update notice**, at most one request a day, can be turned off.
- Tested and left out: SpeciesNet 5.0.7 and BioCLIP 2.5 (no better on real photos), copying names from neighboring photos (right 11 times in 36), and one tile per burst (already there).
- **Unseen card** (4,822 files, dry run): `Review` 407 to 121. 100 of the 286 files moved to `Blank` were looked at, none with an animal; nearly all are one log, so this says little about other places.
- Two design reviews and one code review. The code review found 5 bugs, all fixed with tests: a 1970 camera date stopped the sort, sorting part of a card could turn a perch into scenery for good, a faintly named animal could be overlooked, Same as this could use a name that had just changed, and the saved results stayed locked during a sort.
- **Reject on 10,444 more unseen photos:** 25 were badly blurred and none were rejected (16 `Blank`, 6 named, 3 `Review`). It will rarely act by itself; the button does most of the work.
- **Both installers built from `f8cc2a9`.** Each packaged app sorted 998 files the same as the source code, from saved results, and reached GitHub for the version check. The installers have not been run. Waiting for Tim to try it before release.
- Commits: `a31d5e5` (features), `f8cc2a9` (the Reject fix).

## 2026-12-29 — 1.6.1 (released)

- **Unsure** button on every tile and in the big photo window, for photos the user cannot identify either. The file goes to `Review` and is not listed as doubtful again. It was only inside the Fix window before, as "Not sure".
- **Size** menu for the tiles: Small, Medium, Large, Extra large. The choice is remembered.
- **Released v1.6.1** with both installers (tag at `02965b4`).

## 2026-12-28 — 1.6.0 (released)

- **Filing rules** for turkeys, people with dogs, empty scenes, and bursts, all from saved results. On 33,635 real files: `Review` 4,253 to 1,038, `Mammal` 739 to 301, known wrong rare names 27 to 5. On the feeder card, 6 of 1,228 files are filed differently.
- **Check tab:** doubtful results as pictures, with Right, Fix and Undo. Fixes are saved by content in their own file before anything moves, and later sorts never undo them.
- Of 100 random files moved from `Review` to `Blank`, none showed an animal; at least 2 showed a person far away.
- With 33,635 files loaded, the tab opens in about 1.9 s. Sorting them again from saved results takes about 2 minutes, nearly all of it reading the files.
- Two independent reviews found 13 or so problems with fixes and undo (a waiting move surviving an undo, a second window, an unplugged drive, copies the user had filed). Fixed, each with a test that failed before.
- **Fair test on 5,883 files the rules had never seen**, labeled blind and compared with 1.5.0: 167 filed differently. Of 48 sampled that moved to `Blank`, all 48 were empty. Of the 42 others clear enough to judge, 1.6 was right on 36 and wrong on 6 (3 squirrels given the wrong species, 3 with no animal visible); 1.5.0 was right on 13, vague on 27, wrong on 2.
- **Known limit:** `Review` fell only from 998 to 878 there. About 800 of those are one camera, mostly the same log in snow, boxed as an animal every time. Idea for 1.7: treat a box that never moves, in scenes the model calls blank, as scenery.
- Both packaged apps sorted real folders (471 and 232 files) with every file intact and the same folders as the source code, apart from one video.
- **Tim tried the Check tab** on 471 files: 33 answered, 16 of them name changes. Added from that: zoom, **Nothing there** on every tile, and an empty list that says it is empty because it was all answered.
- Zoom was tested by running the source code in a real window, not separately in the installed app. Tim approved the release. The CPU installer was not installed; its packaged app sorted 232 files correctly.
- **Released v1.6.0** with both installers (tag at `2b4c010`).

## 2026-12-26 — 1.5.0 (released)

- **Birds get names:** BioCLIP 2 names each bird SpeciesNet finds, choosing from per-state and per-country lists made once with BirdNET's location model. SpeciesNet's own state list was unusable for birds (it lacked Carolina Wren in Virginia).
- **Every file is identified by itself.** Videos use their own frames, so nearest-photo matching and `Unmatched Videos` are gone. Several species in a photo: one copy, under the less common one.
- **Plain folder names**, saved results per file, and relabeling that moves only the app's own copies.
- Blind-labeled checks: 34 of 35 names right on clear feeder birds; animals on the woods set 25 of 26 for both 1.4.3 and 1.5; people 28 of 28 (1.4.3: 26).
- Of 24 videos filed as Blank, a 25-frame check found something in 2.
- Sorting into a copy of the 1.4.3 output moved 694 files and added none. Full, part, full again: nothing moved.
- Time on the GPU, first run: 471 files in 107 s (1.4.3: 47 s). Second run of 1,228 files: 8 s.
- 7 videos on the feeder card are damaged and go to Review. They no longer make each run reload the models.
- Independent review found 12 problems, all fixed with tests: files inside the output matching themselves and never being sorted, leftover partial copies counting as sorted, no CPU fallback when SpeciesNet runs out of GPU memory, high memory use on large photos, settings changes undoing names, two open windows losing saved results, and smaller ones. IDs were unchanged on both photo sets afterwards.
- Known weak spot: folders with only a few files are less reliable (about 9 of 49 clearly wrong or doubtful), because a photo goes under its least common species.
- Install test on the GPU version: 1,228 files in 328 s, 694 moved to better folders, none lost or duplicated, originals unchanged. Same card again: 2 s. A second card (225 files) also sorted cleanly.
- Backlit birds can be misnamed: on the second card about 6 crows were probably filed as Common Raven.
- Not tested: installing the CPU version. Its packaged app sorted 12 files correctly.
- **Released v1.5.0** with both installers (tag at `b1de538`).

## 2026-12-26 — Review and 1.4.3 (released)

- Top-down review: `docs/REVIEW_2026-12-26.md` (`8f959ef`).
- **Nothing left out:** blanks go to `Blank/`, unmatched videos to `Unmatched Videos/`, and the results card says so. Video-only folders are sorted without loading the model.
- **Re-runs do not duplicate:** a file already in the output under the same name is skipped and counted. With Move on, the original stays in the source. Limit: a file that gets a *different* species on a later run is still copied to the new folder.
- Checked by dry run on a real card using the previous run's predictions: 1,228 files = 1,143 already sorted + 50 blank + 35 unmatched.
- **CPU over GPU upgrade broke (WinError 127 on `torch_cuda.dll`):** the installer never removed old files, so 277 GPU-version leftovers (3.84 GB) stayed. Setup now clears `_internal` first. Reinstall test: 0 leftovers, and a full real sort completed (1,228 files accounted for, 1,134 not copied again, 685 s on CPU). 9 files got a different label than the earlier GPU run and so were copied to a second folder.
- Errno 22 fix confirmed in the real app: launched from the installer, RedirectionGuard is off.
- Pinned `speciesnet==5.0.4`, because 5.0.6 documents a different output format.
- **GPU build** made on TIMHOME11 in its own environment (torch 2.11.0+cu128). Full real sort: 121 s, 1,228 files accounted for, 1 newly copied, same labels as the earlier GPU run.
- **Released v1.4.3** with both installers (tag at `8fbdbba`).

## 2026-12-26 — Errno 22 fix applied to the installer

- **Cause confirmed:** a probe app launched by a test installer's post-install step (same `[Run]` pattern as ours, Inno 6.7.3) inherited RedirectionGuard and could not open the cached `info.json` symlink. The same probe started normally opened it.
- **Fix:** `setup.iss` `[Run]` now launches the app through Explorer. With that line the probe ran un-elevated, without the policy, and opened the file. RedirectionGuard stays on for Setup.
- **Side effect:** the post-install launch starts in `System32` rather than the app folder. The app uses no relative paths, so this should not matter.
- **Not done:** no 1.4.3 build yet, so the fix is untested with the real app and installer.

## 2026-11-29 — Repo catch-up, Errno 22 diagnosis

- Fast-forwarded a stale desktop checkout from 1.3.0 (`3205431`) to `2bf8dee`. 101 tests pass. Latest release is v1.4.2; `2bf8dee` is unreleased. Entries for 1.3.0–1.4.2 were never written here; see `git log`.
- **Bug:** after installing 1.4.2 (GPU), Sort failed with `[Errno 22] Invalid argument` on the cached model's `info.json`.
- **Evidence:** the cache is intact. The running app had Windows RedirectionGuard enabled, and enabling only that policy in a test process reproduced the exact error (underlying `WinError 448`). Inno Setup 6.7 enables it on Setup by default and child processes inherit it. With Developer Mode on, HuggingFace caches files as symlinks, which the policy blocks.
- **Inferred:** the app inherited the policy from the installer's post-install Launch checkbox.
- **Proposed, not applied:** start the app through Explorer in `setup.iss` `[Run]`, verify with a test installer, ship as 1.4.3. Keep RedirectionGuard on for Setup. Reopening from the Start menu is the suggested workaround, not yet confirmed.

## 2026-06-14 — Phase 4c, Advanced-mode removal + tooltips, v1.2.0 release

**Shipped v1.2.0:** https://github.com/dagills22191/TrailCamAnalyzer/releases/tag/v1.2.0

- **Phase 4c — path separator normalization** (`03fb250`). Added module-level `display_path(p)` (`os.path.normpath`, empty→empty). Source field (from filedialog, forward slashes) and Output field (config default, backslashes) now both render native separators. Applied at `src_var`/`out_var` init and in `_browse`. TDD: `tests/test_display_path.py` (3 tests). Closed out Phase 4.
- **Removed "Advanced mode" + added hover tooltips** (`3763c93`). Advanced mode only gated 3 toggles (2 on by default) — not worth the friction. Removed the gate; all 6 option toggles now show in two rows. Added a self-contained `_Tooltip` class (plain tkinter Toplevel, ~400ms delay, no new dependency, themed to INNER/TEXT/SEP) attached to all 6 checkboxes + Country/Region + Confidence slider via a local `tip()` helper. "(recommended)" moved off the EXIF label into its tooltip. Also folded in the **geofence/confidence hint truncation fix** (hint moved to its own full-width line). Dropped `advanced_mode` from `resolve_startup_settings` + persisted save; deleted `_set_advanced_mode`/`_on_advanced_mode_toggle`/`advanced_frame`; updated `tests/test_startup_settings.py`. Brainstormed first; spec at `docs/superpowers/specs/2026-06-14-remove-advanced-mode-tooltips-design.md` (gitignored).
- **Version bump + release** (`ecc357a`). `__version__` → 1.2.0; **also fixed installer `AppVersion` in setup.iss which had been stale at "1.0" through the entire 1.0.0→1.1.1 series.** Built via `build.ps1 -OneFile`, smoke-tested the windowed frozen exe by process-liveness (its `--version` prints nothing to console), zipped portable, pushed master + tag `v1.2.0`, `gh release create` with both assets (Setup.exe 207 MB, Portable.zip 304 MB). 82 tests green throughout.

**Process notes (now in project_setup memory):** version lives in TWO files (trailcam_sorter.py:47 + setup.iss); keep in sync. Frozen exe is windowed — smoke-test via Start-Process/HasExited, not stdout.
