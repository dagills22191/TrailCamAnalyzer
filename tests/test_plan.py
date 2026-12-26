"""The planner must never overwrite, delete, or move a file the user placed."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import logging

import tc_labels as t
from tc_plan import COPY, DUPLICATE, MOVE, RELABEL, SKIP, Job, execute, make_plan
from tc_store import Store
from trailcam_sorter import compute_file_sha256, is_already_copied

LOG = logging.getLogger("test")
WHEN = "20260601_080000"
STAMP = "2026-06-01_08-00-00"


@pytest.fixture
def box(tmp_path):
    class Box:
        src, out = tmp_path / "card", tmp_path / "out"
        store = Store(None, "m")

        def photo(self, name="a.jpg", data=None):
            p = self.src / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data or name.encode() * 50)
            os.utime(p, (1_700_000_000, 1_700_000_000))
            return p

        def put(self, rel, src):
            p = self.out / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(src.read_bytes())
            os.utime(p, (1_700_000_000, 1_700_000_000))
            return p

        def plan(self, *jobs, source=None, **kw):
            return make_plan(list(jobs), self.out, source or self.src, self.store, same_content=is_already_copied, **kw)

        def sort(self, *jobs, dry_run=False, **kw):
            plan = self.plan(*jobs, **kw)
            execute(plan, self.out, self.store, LOG, dry_run=dry_run)
            return [a.kind for a in plan]

        def tree(self):
            return sorted(p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file())
    return Box()


def job(src, *names, status="ok", when=WHEN):
    levels = {"Bird": t.GROUP, "Mammal": t.GROUP, "Human": t.HUMAN}
    return Job(src, when, [t.Animal(n, 0.9, levels.get(n, t.SPECIES)) for n in names], status)


def test_new_files_are_copied_and_named(box):
    a, b, c = box.photo("a.jpg"), box.photo("b.jpg"), box.photo("c.mp4")
    assert box.sort(job(a, "Blue Jay"), job(b, status="blank"), job(c, status="review")) == [COPY] * 3
    assert box.tree() == [f"Blank/{STAMP}_Blank.jpg", f"Blue Jay/{STAMP}_Blue Jay.jpg", f"Review/{STAMP}_Review.mp4"]
    assert a.exists()


def test_two_species_go_under_the_rarer_one(box):
    a, b, c = box.photo("a.jpg"), box.photo("b.jpg"), box.photo("c.jpg")
    box.sort(job(a, "House Finch", "Blue Jay"), job(b, "House Finch"), job(c, "House Finch"))
    assert f"Blue Jay/{STAMP}_Blue Jay + House Finch.jpg" in box.tree()


def test_same_card_again_does_nothing(box):
    jobs = [job(box.photo("a.jpg"), "Blue Jay"), job(box.photo("b.jpg"), "Blue Jay")]
    box.sort(*jobs)
    before = box.tree()
    assert box.sort(*jobs) == [SKIP, SKIP] and box.tree() == before


def test_new_name_moves_the_apps_own_copy(box):
    a = box.photo()
    box.sort(job(a, "Bird"))
    assert box.sort(job(a, "Blue Jay")) == [RELABEL]
    assert box.tree() == [f"Blue Jay/{STAMP}_Blue Jay.jpg"]
    assert not (box.out / "Bird").exists() and a.exists()


@pytest.mark.parametrize("old", ["Bird", "Corvus Species", "Review", "Unmatched Videos"])
def test_older_version_vague_folders_are_tidied(box, old):
    a = box.photo()
    box.put(f"{old}/{STAMP}_{old}_3.jpg", a)
    assert box.sort(job(a, "Common Raven")) == [RELABEL]
    assert box.tree() == [f"Common Raven/{STAMP}_Common Raven.jpg"]


@pytest.mark.parametrize("where", [
    "Favorites/2026-06-01_08-00-00_Favorites.jpg",   # moved and renamed to match
    "Favorites/2026-06-01_08-00-00_Bird.jpg",        # moved
    "Bird/my best shot.jpg",                         # renamed
    "Bird/keepers/2026-06-01_08-00-00_Bird.jpg",     # tucked into a subfolder
    "Pine Siskin/2026-06-01_08-00-00_Pine Siskin.jpg",  # already a real species, before 1.5
])
def test_files_the_user_placed_stay_put(box, where):
    a = box.photo()
    box.put(where, a)
    assert box.sort(job(a, "Blue Jay")) == [SKIP]
    assert box.tree() == [where]


def test_user_moved_a_recorded_copy(box):
    a = box.photo()
    box.sort(job(a, "Bird"))
    (box.out / "Best").mkdir()
    (box.out / f"Bird/{STAMP}_Bird.jpg").rename(box.out / "Best/x.jpg")
    assert box.sort(job(a, "Blue Jay")) == [SKIP]
    assert box.tree() == ["Best/x.jpg"]


def test_deleted_copy_is_made_again(box):
    a = box.photo()
    box.sort(job(a, "Blue Jay"))
    (box.out / f"Blue Jay/{STAMP}_Blue Jay.jpg").unlink()
    assert box.sort(job(a, "Blue Jay")) == [COPY]


@pytest.mark.parametrize("weaker", [job(None, "Bird"), job(None, status="review"), job(None, status="blank")])
def test_real_species_is_never_undone(box, weaker):
    a = box.photo()
    box.sort(job(a, "Blue Jay"))
    weaker.src = a
    assert box.sort(weaker) == [SKIP]
    assert box.tree() == [f"Blue Jay/{STAMP}_Blue Jay.jpg"]


def test_source_inside_output_is_sorted_but_the_original_stays(box):
    a = box.photo()
    kept = box.put(f"Bird/{STAMP}_Bird.jpg", a)
    box.store.plan_place(box.out, f"Bird/{STAMP}_Bird.jpg", ["Bird"])
    assert box.sort(job(kept, "Blue Jay"), source=box.out / "Bird") == [COPY]
    assert kept.exists() and (box.out / f"Blue Jay/{STAMP}_Blue Jay.jpg").exists()
    assert box.sort(job(kept, "Blue Jay"), source=box.out / "Bird") == [SKIP]


def test_never_overwrites(box):
    a, b = box.photo("a.jpg"), box.photo("b.jpg")
    other = box.put(f"Blue Jay/{STAMP}_Blue Jay.jpg", b)
    assert box.sort(job(a, "Blue Jay")) == [COPY]
    assert other.read_bytes() == b.read_bytes()
    assert box.tree() == [f"Blue Jay/{STAMP}_Blue Jay.jpg", f"Blue Jay/{STAMP}_Blue Jay_2.jpg"]


def test_destination_appearing_mid_run_is_not_overwritten(box):
    a = box.photo()
    plan = box.plan(job(a, "Blue Jay"))
    rival = box.put(f"Blue Jay/{STAMP}_Blue Jay.jpg", box.photo("z.jpg"))
    execute(plan, box.out, box.store, LOG)
    assert plan[0].error and rival.read_bytes() == b"z.jpg" * 50


def test_identical_source_files_each_keep_a_copy(box):
    jobs = [job(box.photo("a.jpg", b"same"), "Bird"), job(box.photo("b.jpg", b"same"), "Bird")]
    assert box.sort(*jobs) == [COPY, COPY]
    assert box.sort(*jobs) == [SKIP, SKIP]
    for j in jobs:
        j.animals = [t.Animal("Blue Jay", 0.9, t.SPECIES)]
    plan = box.plan(*jobs)
    assert [a.kind for a in plan] == [RELABEL, RELABEL] and not any(a.extra for a in plan)
    execute(plan, box.out, box.store, LOG)
    assert len(box.tree()) == 2


def test_exact_duplicate_option(box):
    jobs = [job(box.photo("a.jpg", b"same"), "Bird"), job(box.photo("b.jpg", b"same"), "Bird")]
    assert box.sort(*jobs, full_hash=compute_file_sha256) == [COPY, DUPLICATE]


def test_second_copy_from_1_4_3_is_reported_and_left(box, caplog):
    a = box.photo()
    box.put(f"Bird/{STAMP}_Bird.jpg", a)
    box.put(f"House Finch/{STAMP}_House Finch.jpg", a)
    caplog.set_level(logging.INFO)
    assert box.sort(job(a, "House Finch")) == [SKIP]
    assert len(box.tree()) == 2 and "Another copy" in caplog.text


def test_dry_run_changes_nothing(box):
    a, b = box.photo("a.jpg"), box.photo("b.jpg")
    box.put(f"Bird/{STAMP}_Bird.jpg", a)
    assert box.sort(job(a, "Blue Jay"), job(b, "Blue Jay"), dry_run=True) == [RELABEL, COPY]
    assert box.tree() == [f"Bird/{STAMP}_Bird.jpg"]


def test_move_mode(box):
    a, b = box.photo("a.jpg"), box.photo("b.jpg")
    box.put(f"Bird/{STAMP}_Bird.jpg", b)
    assert box.sort(job(a, "Blue Jay"), job(b, "Blue Jay"), move=True) == [MOVE, RELABEL]
    assert not a.exists() and b.exists()  # already in the output, so the original stays on the card


def test_folder_with_anything_left_is_kept(box):
    a = box.photo()
    box.sort(job(a, "Bird"))
    (box.out / "Bird/notes.txt").write_text("mine")
    box.sort(job(a, "Blue Jay"))
    assert "Bird/notes.txt" in box.tree()


def test_sorting_part_of_a_card_does_not_shuffle_files(box):
    both, f1, j1, j2 = (box.photo(f"{n}.jpg") for n in "abcd")
    full = [job(both, "Blue Jay", "House Finch"), job(f1, "House Finch"), job(j1, "Blue Jay"), job(j2, "Blue Jay")]
    box.sort(*full)
    before = box.tree()
    assert f"House Finch/{STAMP}_House Finch + Blue Jay.jpg" in before
    part = [full[0], full[2], job(box.photo("e.jpg", f1.read_bytes()), "House Finch")]
    for jobs in (full[:1], part[:2], full):
        assert set(box.sort(*jobs)) == {SKIP}
    assert box.tree() == before


def test_crash_after_a_move_is_recognised(box, monkeypatch):
    a = box.photo()
    box.sort(job(a, "Bird"))
    monkeypatch.setattr(box.store, "forget_place", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        box.sort(job(a, "Pine Siskin"))
    monkeypatch.undo()
    assert box.sort(job(a, "Blue Jay")) == [RELABEL]
    assert box.tree() == [f"Blue Jay/{STAMP}_Blue Jay.jpg"]


def test_flat_output(box):
    a, b = box.photo("a.jpg"), box.photo("b.jpg")
    box.put(f"{STAMP}_Bird.jpg", a)
    assert box.sort(job(a, "Blue Jay"), job(b, status="blank"), subfolders=False) == [RELABEL, COPY]
    assert box.tree() == [f"{STAMP}_Blue Jay.jpg", f"Blank/{STAMP}_Blank.jpg"]
    assert box.sort(job(a, "Blue Jay"), job(b, status="blank"), subfolders=False) == [SKIP, SKIP]


def test_failed_copy_leaves_nothing_behind_and_the_rest_continue(box, monkeypatch):
    import shutil
    a, b = box.photo("a.jpg"), box.photo("b.jpg")
    real = shutil.copy2

    def flaky(src, dst):
        real(src, dst)
        if src == a:
            raise OSError(5, "card pulled out")
    monkeypatch.setattr(shutil, "copy2", flaky)
    plan = box.plan(job(a, "Blue Jay"), job(b, "House Finch"))
    execute(plan, box.out, box.store, LOG)
    assert [bool(x.error) for x in plan] == [True, False]
    assert box.tree() == [f"House Finch/{STAMP}_House Finch.jpg"]


def test_full_disk_stops_the_run(box, monkeypatch):
    import errno
    import shutil

    def full(*_):
        raise OSError(errno.ENOSPC, "no space")
    monkeypatch.setattr(shutil, "copy2", full)
    with pytest.raises(OSError):
        box.sort(job(box.photo(), "Blue Jay"))


def test_move_to_another_drive_keeps_the_original_until_the_copy_is_done(box, monkeypatch):
    import shutil
    import tc_plan
    a = box.photo()
    real = Path.stat

    class Elsewhere:
        def __init__(self, st): self._st = st
        st_dev = -1
        def __getattr__(self, k): return getattr(self._st, k)
    monkeypatch.setattr(Path, "stat", lambda p, **k: Elsewhere(real(p, **k)) if p == a else real(p, **k))
    monkeypatch.setattr(shutil, "copy2", lambda *_: (_ for _ in ()).throw(OSError(5, "bad read")))
    with pytest.raises(OSError):
        tc_plan._transfer(a, box.src / "b.jpg", keep=False)
    assert a.exists()


def test_raw_files_inside_the_output_do_not_match_themselves(box):
    raw = box.put("Incoming/a.jpg", box.photo())
    assert box.sort(job(raw, "Blue Jay"), source=box.out / "Incoming") == [COPY]
    assert box.sort(job(raw, "Blue Jay"), source=box.out / "Incoming") == [SKIP]


def test_file_in_its_right_place_inside_the_source_is_done(box):
    kept = box.put(f"Blue Jay/{STAMP}_Blue Jay.jpg", box.photo())
    assert box.sort(job(kept, "Blue Jay"), source=box.out / "Blue Jay") == [SKIP]


def test_recycle_bin_and_unfinished_copies_do_not_count(box):
    a = box.photo()
    box.put("$RECYCLE.BIN/S-1/$RABC.jpg", a)
    box.put(f"Blue Jay/{STAMP}_Blue Jay.jpg.part", a)
    assert box.sort(job(a, "Blue Jay")) == [COPY]


def test_blocked_rename_of_a_read_only_file_leaves_no_partial_copy(box, monkeypatch):
    a = box.photo()
    a.chmod(0o444)
    real = os.rename
    monkeypatch.setattr(os, "rename", lambda *_: (_ for _ in ()).throw(PermissionError(13, "in use")))
    box.sort(job(a, "Blue Jay"))
    assert box.tree() == []
    monkeypatch.setattr(os, "rename", real)
    assert box.sort(job(a, "Blue Jay")) == [COPY]
    a.chmod(0o666)


@pytest.mark.parametrize("before, after", [
    (["Blue Jay", "Squirrel X"], ["Squirrel X", "Bird"]), (["Deer", "Human"], ["Human"]), (["Deer", "Vehicle"], ["Vehicle"]),
])
def test_a_setting_never_drops_a_named_species(box, before, after):
    a = box.photo()
    box.sort(job(a, *before))
    tree = box.tree()
    assert box.sort(job(a, *after)) == [SKIP] and box.tree() == tree


def test_switching_species_folders_off_moves_nothing(box):
    a = box.photo()
    box.sort(job(a, "Blue Jay"))
    assert box.sort(job(a, "Blue Jay"), subfolders=False) == [SKIP]


def test_planning_can_be_stopped(box):
    class Stop(Exception):
        pass

    def step(i):
        if i == 1:
            raise Stop
    hashed = []
    with pytest.raises(Stop):
        box.plan(job(box.photo("a.jpg"), "Blue Jay"), job(box.photo("b.jpg"), "Blue Jay"), step=step,
                 full_hash=lambda p: hashed.append(p) or p.name)
    assert len(hashed) == 1


def test_move_that_cannot_remove_the_original_is_not_a_failure(box, monkeypatch):
    import tc_plan
    a = box.photo()

    def transfer(src, dst, keep):
        dst.write_bytes(src.read_bytes())
        return False
    monkeypatch.setattr(tc_plan, "_transfer", transfer)
    plan = box.plan(job(a, "Blue Jay"), move=True)
    execute(plan, box.out, box.store, LOG)
    assert plan[0].original_left and plan[0].error is None
