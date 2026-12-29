"""A fix must be saved before anything moves, never lose a file, and never be undone by a later sort."""
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_fixes as fx
import trailcam_sorter as ts
from tc_check import needs_a_look
from tc_store import Store
from test_nothing_lost import BIRD, BLANK, card, files, sort, world  # noqa: F401  (fixtures)

JAY1 = "Blue Jay/2026-01-01_08-00-00_Blue Jay.jpg"


@pytest.fixture
def desk(world, card, tmp_path):  # noqa: F811
    """A sorted card and the means to fix it."""
    class Desk:
        out, src, results = tmp_path / "out", card, tmp_path / "r.db"

        def __init__(self):
            self.fixer = fx.Fixer(self.fixes, lambda: Store(self.results, ts.model_id()))

        def fixes(self):
            return fx.Fixes(fx.fixes_path(self.results))

        def sort(self, **kw):
            r = sort(card, tmp_path, **kw)
            self.fixer.set_records(r.records)
            self.records = {x.source.name: x for x in r.records}
            return r

        def tree(self):
            return files(self.out)

        def answer(self, name):
            f = self.fixes()
            try:
                return f.get(self.records[name].key)
            finally:
                f.close()
    d = Desk()
    d.sort()
    d.jay, d.empty, d.video, d.bad = (d.records[n] for n in (
        "20260101_080000.jpg", "20260101_080000_1.jpg", "20260101_080001.mp4", "20260101_080002.jpg"))
    return d


def test_a_fix_moves_the_copy_and_later_sorts_leave_it(desk):
    before = {p.name: p.read_bytes() for p in desk.src.iterdir()}
    assert desk.fixer.fix([desk.jay], ["Tufted Titmouse", "Blue Jay"]) == []
    moved = "Tufted Titmouse/2026-01-01_08-00-00_Tufted Titmouse + Blue Jay.jpg"
    assert moved in desk.tree() and JAY1 not in desk.tree() and len(desk.tree()) == 4
    assert desk.jay.names == ["Tufted Titmouse", "Blue Jay"] and desk.jay.fixed and desk.jay.paths == [desk.out / moved]
    tree = desk.tree()
    r = desk.sort()
    assert desk.tree() == tree and r.total_files_sorted == 0
    assert {p.name: p.read_bytes() for p in desk.src.iterdir()} == before


def test_a_fix_holds_in_a_new_output_and_under_a_new_filename(desk, tmp_path):
    desk.fixer.fix([desk.jay], ["Osprey"])
    (desk.src / "20260101_080000.jpg").rename(desk.src / "20260202_090000.jpg")
    ts.run_sort(desk.src, tmp_path / "out2", 0.4, "USA", "VA", False, False, ts.logging.getLogger("t"),
                results_path=desk.results)
    assert "Osprey/2026-02-02_09-00-00_Osprey.jpg" in files(tmp_path / "out2")


def test_the_first_name_is_always_the_folder(desk):
    desk.fixer.fix([desk.jay], ["Osprey", "Blue Jay"])
    desk.fixer.fix([desk.jay], ["Blue Jay", "Osprey"])
    assert "Blue Jay/2026-01-01_08-00-00_Blue Jay + Osprey.jpg" in desk.tree()
    desk.sort()
    assert "Blue Jay/2026-01-01_08-00-00_Blue Jay + Osprey.jpg" in desk.tree()


@pytest.mark.parametrize("name", ["Blank", "Review", "Reject"])
def test_a_species_can_be_fixed_to_nothing_there_or_not_sure(desk, name):
    assert desk.fixer.fix([desk.jay], ["Osprey", name]) == []
    assert desk.jay.names == [name]
    desk.sort()
    assert sum(p.startswith(name + "/") for p in desk.tree()) == (1 if name == "Reject" else 2)
    jay = desk.records["20260101_080000.jpg"]
    assert jay.names == [name] and jay not in [r for r, _ in needs_a_look(list(desk.records.values()))]


def test_right_is_remembered(desk):
    assert desk.fixer.right([desk.jay]) == [] and desk.answer("20260101_080000.jpg") == ["Blue Jay"]
    assert JAY1 in desk.tree() and desk.jay.fixed


def test_undo_steps_back_through_everything(desk):
    start = desk.tree()
    desk.fixer.right([desk.empty])
    desk.fixer.fix([desk.jay, desk.video], ["Osprey"])
    middle = desk.tree()
    desk.fixer.fix([desk.jay], ["Bald Eagle"])
    assert desk.fixer.undo() == [] and desk.tree() == middle and desk.answer("20260101_080000.jpg") == ["Osprey"]
    assert desk.jay.names == ["Osprey"] and desk.jay.fixed
    assert desk.fixer.undo() == [] and desk.tree() == start and desk.answer("20260101_080000.jpg") is None
    assert not desk.jay.fixed and desk.empty.fixed and not (desk.out / "Osprey").exists()
    desk.fixer.undo()
    assert not desk.empty.fixed and not desk.fixer.can_undo and desk.fixer.undo() == []
    desk.sort()
    assert desk.tree() == start


def test_undo_still_works_after_another_sort(desk):
    start = desk.tree()
    desk.fixer.fix([desk.jay], ["Osprey"])
    desk.sort()
    assert desk.fixer.undo() == [] and desk.tree() == start
    now = desk.records["20260101_080000.jpg"]
    assert now.names == ["Blue Jay"] and not now.fixed and now.paths == [desk.out / JAY1]


def test_two_photos_from_one_second_are_both_kept(desk):
    desk.fixer.fix([desk.jay, desk.empty], ["Osprey"])
    assert [p for p in desk.tree() if "Osprey" in p] == [
        "Osprey/2026-01-01_08-00-00_Osprey.jpg", "Osprey/2026-01-01_08-00-00_Osprey_2.jpg"]


def test_never_overwrites_a_file_that_is_in_the_way(desk):
    other = desk.out / "Osprey/2026-01-01_08-00-00_Osprey.jpg"
    other.parent.mkdir()
    other.write_bytes(b"mine")
    desk.fixer.fix([desk.jay], ["Osprey"])
    assert other.read_bytes() == b"mine" and (desk.out / "Osprey/2026-01-01_08-00-00_Osprey_2.jpg").exists()


def test_a_copy_that_was_moved_or_changed_is_left_alone(desk):
    (desk.out / JAY1).rename(desk.out / "mine.jpg")
    assert "no longer" in desk.fixer.fix([desk.jay], ["Osprey"])[0]
    desk.video.paths[0].write_bytes(b"edited")
    assert "changed" in desk.fixer.fix([desk.video], ["Osprey"])[0]
    assert not (desk.out / "Osprey").exists() and desk.answer("20260101_080000.jpg") == ["Osprey"]
    desk.sort()
    assert "mine.jpg" in desk.tree()


def test_a_move_cut_short_is_finished_by_the_next_sort(desk, monkeypatch):
    class Killed(BaseException):
        pass

    def die(*a, **k):
        raise Killed
    monkeypatch.setattr(fx, "carry_out", die)
    with pytest.raises(Killed):
        desk.fixer.fix([desk.jay], ["Osprey"])
    assert JAY1 in desk.tree() and desk.answer("20260101_080000.jpg") == ["Osprey"]
    monkeypatch.undo()
    f, s = desk.fixes(), Store(desk.results, ts.model_id())
    fx.finish_waiting(f, s, desk.out, ts.logging.getLogger("t"))
    assert "Osprey/2026-01-01_08-00-00_Osprey.jpg" in desk.tree() and JAY1 not in desk.tree()
    assert f.waiting(desk.out) == []
    f.close(), s.close()


def test_a_file_open_elsewhere_is_moved_later(desk, monkeypatch):
    def busy(*a, **k):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(fx, "refile", busy)
    assert "next sort" in desk.fixer.fix([desk.jay], ["Osprey"])[0]
    monkeypatch.undo()
    monkeypatch.setattr(ts, "load_rules", lambda log: None)
    f, s = desk.fixes(), Store(desk.results, ts.model_id())
    fx.finish_waiting(f, s, desk.out, ts.logging.getLogger("t"))
    f.close(), s.close()
    assert "Osprey/2026-01-01_08-00-00_Osprey.jpg" in desk.tree()


def test_nothing_moves_when_the_fix_cannot_be_saved(desk, monkeypatch):
    def full(*a):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(fx.Fixes, "save", full)
    before = desk.tree()
    assert "could not be saved" in desk.fixer.fix([desk.jay], ["Osprey"])[0]
    assert desk.tree() == before and desk.jay.names == ["Blue Jay"] and not desk.fixer.can_undo


@pytest.mark.parametrize("damage", [b"", b"garbage" * 500])
def test_a_damaged_file_of_fixes_stops_the_sort(desk, damage):
    path = fx.fixes_path(desk.results)
    path.write_bytes(damage)
    before = desk.tree()
    with pytest.raises(fx.FixesUnreadable, match="fixes.db"):
        desk.sort()
    assert desk.tree() == before and path.read_bytes() == damage
    assert "could not be read" in desk.fixer.fix([desk.jay], ["Osprey"])[0] and desk.tree() == before


def test_losing_the_saved_results_does_not_lose_a_fix(desk):
    desk.fixer.fix([desk.jay], ["Osprey"])
    desk.results.unlink()
    before = desk.tree()
    desk.sort()
    assert desk.tree() == before


def test_every_identical_copy_gets_the_fix(desk):
    (desk.src / "20260101_090000.jpg").write_bytes((desk.src / "20260101_080000.jpg").read_bytes())
    desk.sort()
    desk.fixer.fix([desk.records["20260101_080000.jpg"]], ["Osprey"])
    assert [p for p in desk.tree() if "Osprey" in p] == [
        "Osprey/2026-01-01_08-00-00_Osprey.jpg", "Osprey/2026-01-01_09-00-00_Osprey.jpg"]
    desk.fixer.undo()
    assert JAY1 in desk.tree() and "Blue Jay/2026-01-01_09-00-00_Blue Jay.jpg" in desk.tree()


def test_after_a_dry_run_the_fix_waits_for_the_real_sort(desk, tmp_path):
    out = tmp_path / "new"
    kw = dict(results_path=desk.results)
    args = (0.4, "USA", "VA", False)
    r = ts.run_sort(desk.src, out, *args, True, ts.logging.getLogger("t"), **kw)
    assert all(x.paths == [] and x.picture == x.source for x in r.records)
    desk.fixer.set_records(r.records)
    assert desk.fixer.fix([r.records[0]], ["Osprey"]) == [] and not out.exists()
    ts.run_sort(desk.src, out, *args, False, ts.logging.getLogger("t"), **kw)
    assert "Osprey/2026-01-01_08-00-00_Osprey.jpg" in files(out)


def test_without_species_folders_only_the_name_changes(desk, tmp_path):
    out = tmp_path / "flat"
    r = ts.run_sort(desk.src, out, 0.4, "USA", "VA", False, False, ts.logging.getLogger("t"),
                    results_path=desk.results, subfolders=False)
    desk.fixer.set_records(r.records)
    desk.fixer.fix([r.records[0]], ["Osprey"])
    assert "2026-01-01_08-00-00_Osprey.jpg" in files(out)
    desk.fixer.fix([r.records[0]], ["Blank"])
    assert sum(p.startswith("Blank/") for p in files(out)) == 2


def test_the_users_original_never_moves(desk, tmp_path):
    """The source can be inside the output, already sorted."""
    r = ts.run_sort(desk.out / "Blue Jay", desk.out, 0.4, "USA", "VA", False, False, ts.logging.getLogger("t"),
                    results_path=desk.results)
    before = desk.tree()
    desk.fixer.set_records(r.records)
    assert all(x.is_original for x in r.records)
    assert desk.fixer.fix([r.records[0]], ["Osprey"]) == [] and desk.tree() == before and r.records[0].fixed


def test_after_a_move_the_only_copy_is_moved_like_any_other(desk, tmp_path):
    out = tmp_path / "moved"
    r = ts.run_sort(desk.src, out, 0.4, "USA", "VA", True, False, ts.logging.getLogger("t"), results_path=desk.results)
    desk.fixer.set_records(r.records)
    desk.fixer.fix([r.records[0]], ["Osprey"])
    assert "Osprey/2026-01-01_08-00-00_Osprey.jpg" in files(out) and len(files(out)) == 4


def test_a_file_sorted_before_version_1_5_can_be_fixed(desk):
    con = sqlite3.connect(desk.results)
    con.execute("DELETE FROM placed")
    con.commit(), con.close()
    old = desk.out / "Ring-Necked Pheasant/2026-01-01_08-00-00_Ring-Necked Pheasant.jpg"
    old.parent.mkdir()
    (desk.out / JAY1).rename(old)
    desk.sort()
    r = desk.records["20260101_080000.jpg"]
    assert r.names == ["Ring-Necked Pheasant"] and r.suggested == ["Blue Jay"] and r.paths == [old]
    desk.fixer.fix([r], ["Blue Jay"])
    assert JAY1 in desk.tree() and not old.parent.exists()
    desk.fixer.undo()
    assert old.exists()


def test_right_confirms_where_the_file_really_is(desk):
    mine = desk.out / "Favourites/best.jpg"
    mine.parent.mkdir()
    (desk.out / JAY1).rename(mine)
    desk.sort()
    r = desk.records["20260101_080000.jpg"]
    assert r.names == ["Favourites"] and r.paths == [mine]
    desk.fixer.right([r])
    desk.sort()
    assert mine.exists() and len(desk.tree()) == 4


def test_the_report_says_what_the_user_fixed(desk):
    import json
    desk.fixer.fix([desk.jay], ["Osprey"])
    desk.sort()
    report = json.loads((desk.out / "_sort_report.json").read_text(encoding="utf-8"))
    assert [f["fixed_by_user"] for f in report["files"]] == [["Osprey"], None, None, None]


@pytest.mark.parametrize("bad", ["", "  ", "a/b", "a\\b", "..", "a..b", "CON", "con.txt", "LPT1", "Fox + Deer", "Fox +",
                                 "Fox.", "Fox_2", "x" * 61, "a:b", "a?"])
def test_bad_names_are_refused(bad):
    with pytest.raises(ValueError):
        fx.check_name(bad)


def test_good_names_are_tidied():
    assert fx.check_name("  Neighbor's   Cat ") == "Neighbor's Cat" and fx.check_name("Fox 2") == "Fox 2"


def test_a_move_out_of_the_output_folder_is_refused(desk):
    f, s = desk.fixes(), Store(desk.results, ts.model_id())
    move = fx.Move(str(desk.out), JAY1, "../elsewhere/x.jpg", desk.jay.key, ("X",))
    f.save({}, [move])
    path, problem = fx.carry_out(move, f, s)
    assert path is None and "outside" in problem and JAY1 in desk.tree() and f.waiting(desk.out) == []
    f.close(), s.close()


# ---- bursts in a whole sort

@pytest.fixture
def cats(world, tmp_path, monkeypatch):  # noqa: F811
    """Three photos a second apart: a bobcat, a bobcat, and the same animal called a cat."""
    from PIL import Image
    labels = {40: "u;mammalia;carnivora;felidae;lynx;rufus;bobcat",
              80: "u;mammalia;carnivora;felidae;felis;catus;domestic cat"}
    src = tmp_path / "card2"
    src.mkdir()
    for n, shade in enumerate((40, 40, 80)):
        exif = Image.Exif()
        exif[306] = f"2026:06:01 08:00:0{n}"
        Image.new("L", (40 + n, 30), shade).save(src / f"2026060{1}_08000{n}.jpg", exif=exif)

    def raw(self, path, encoder):
        with Image.open(path) as im:
            shade = min(labels, key=lambda s: abs(s - im.getpixel((5, 5))))
        return {"v": 1, "error": None, "frames": [{"crops": [
            {"dets": [{"label": "animal", "conf": 0.9, "bbox": [0, 0, 1, 1]}], "whole": False,
             "classes": [labels[shade]], "scores": [0.8], "feat": None}]}]}
    monkeypatch.setattr(type(world), "raw", raw)

    def go(**kw):
        return ts.run_sort(src, tmp_path / "out", 0.4, "USA", "VA", False, False, ts.logging.getLogger("t"),
                           results_path=tmp_path / "r.db", **kw)
    go.src, go.out = src, tmp_path / "out"
    return go


CAT = "20260601_080002.jpg"


def test_a_burst_name_is_marked_and_part_of_the_burst_leaves_it(cats):
    r = cats()
    assert r.species_counts == {"Bobcat": 3}
    assert [x.renamed for x in r.records] == [False, False, True] and len({x.burst for x in r.records}) == 1
    before = files(cats.out)
    for name in ("20260601_080000.jpg", "20260601_080001.jpg"):
        (cats.src / name).unlink()
    r = cats()
    assert files(cats.out) == before and r.records[0].names == ["Bobcat"] and r.records[0].suggested == ["Domestic Cat"]


def test_the_rest_of_the_burst_corrects_a_photo_sorted_alone(cats, tmp_path):
    away = tmp_path / "away"
    away.mkdir()
    for name in ("20260601_080000.jpg", "20260601_080001.jpg"):
        (cats.src / name).rename(away / name)
    assert cats().species_counts == {"Domestic Cat": 1}
    for p in list(away.iterdir()):
        p.rename(cats.src / p.name)
    cats()
    assert len(files(cats.out)) == 3 and all(p.startswith("Bobcat/") for p in files(cats.out))


def test_fixing_one_photo_never_changes_its_neighbours(cats, tmp_path):
    fixer = fx.Fixer(lambda: fx.Fixes(tmp_path / "fixes.db"), lambda: Store(tmp_path / "r.db", ts.model_id()))
    r = cats()
    fixer.set_records(r.records)
    fixer.fix([r.records[0]], ["Domestic Cat"])
    before = files(cats.out)
    assert sorted(p.split("/")[0] for p in before) == ["Bobcat", "Bobcat", "Domestic Cat"]
    cats()
    assert files(cats.out) == before


# ---- found in review

def busy(monkeypatch):
    def refuse(*a, **k):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(fx, "refile", refuse)
    monkeypatch.setattr(fx.time, "sleep", lambda s: None)


OSPREY = "Osprey/2026-01-01_08-00-00_Osprey.jpg"


def test_undo_cancels_a_move_that_is_still_waiting(desk, monkeypatch):
    start = desk.tree()
    with monkeypatch.context() as m:
        busy(m)
        desk.fixer.fix([desk.empty], ["Osprey"])
    assert desk.fixer.undo() == [] and desk.empty.names == ["Blank"]
    desk.sort()
    assert desk.tree() == start


def test_a_fix_that_could_not_move_can_be_tried_again(desk, monkeypatch):
    with monkeypatch.context() as m:
        busy(m)
        desk.fixer.fix([desk.jay], ["Osprey"])
        assert desk.jay.names == ["Blue Jay"]
    assert desk.fixer.fix([desk.jay], ["Osprey"]) == [] and OSPREY in desk.tree()


def test_changing_your_mind_cancels_the_earlier_move(desk, monkeypatch):
    start = desk.tree()
    with monkeypatch.context() as m:
        busy(m)
        desk.fixer.fix([desk.jay], ["Osprey"])
    desk.fixer.fix([desk.jay], ["Blue Jay"])
    desk.sort()
    assert desk.tree() == start


def test_undo_finds_a_file_that_a_later_sort_put_there(desk, tmp_path):
    out, log = tmp_path / "new", ts.logging.getLogger("t")

    def go(dry, **kw):
        r = ts.run_sort(desk.src, out, 0.4, "USA", "VA", False, dry, log, results_path=desk.results, **kw)
        desk.fixer.set_records(r.records)
        return r.records[1]
    desk.fixer.fix([go(True)], ["Osprey"])
    now = go(False)
    assert OSPREY in files(out) and now.names == ["Osprey"]
    assert desk.fixer.undo() == [] and now.names == ["Blank"] and not now.fixed
    assert "Blank/2026-01-01_08-00-00_Blank.jpg" in files(out) and OSPREY not in files(out)
    desk.fixer.fix([now], ["Osprey"])
    go(False, subfolders=False)
    desk.fixer.undo()
    assert not any("Osprey" in p for p in files(out)) and len(files(out)) == 4


def test_a_fix_saved_in_another_window_during_a_sort_wins(desk, monkeypatch):
    real, tree = ts._identify, []

    def meanwhile(*a, **k):
        got = real(*a, **k)
        desk.fixer.fix([desk.jay], ["Osprey"])
        tree.extend(desk.tree())
        return got
    monkeypatch.setattr(ts, "_identify", meanwhile)
    desk.sort()
    assert OSPREY in tree and desk.tree() == tree


def test_a_file_answered_while_others_are_moved_is_left_alone(desk, monkeypatch):
    desk.sort(name_birds=False)
    con = sqlite3.connect(desk.results)
    con.execute("UPDATE placed SET names='[\"Bird\"]' WHERE path LIKE 'blue jay%'")
    con.commit(), con.close()
    (desk.out / "Bird").mkdir()
    old = desk.out / "Bird/2026-01-01_08-00-00_Bird.jpg"
    (desk.out / JAY1).rename(old)
    con = sqlite3.connect(desk.results)
    con.execute("UPDATE placed SET path='bird/2026-01-01_08-00-00_bird.jpg' WHERE path LIKE '%08-00-00_blue jay.jpg'")
    con.commit(), con.close()
    real = ts.tc_plan.execute

    def late(*a, **k):
        f = desk.fixes()
        f.save({desk.jay.key: ["Bird"]}, [])
        f.close()
        real(*a, **k)
    monkeypatch.setattr(ts.tc_plan, "execute", late)
    desk.sort()
    assert old.exists()


def test_undo_does_not_erase_a_newer_answer_from_another_window(desk):
    desk.fixer.fix([desk.jay], ["Osprey"])
    other = fx.Fixer(desk.fixes, lambda: Store(desk.results, ts.model_id()))
    r = desk.sort()
    other.set_records(r.records)
    other.fix([r.records[0]], ["Bald Eagle"])
    assert "another window" in desk.fixer.undo()[0]
    assert desk.answer("20260101_080000.jpg") == ["Bald Eagle"] and any("Bald Eagle" in p for p in desk.tree())


def test_fixing_one_copy_leaves_the_users_own_copy(desk):
    (desk.src / "20260101_090000.jpg").write_bytes((desk.src / "20260101_080000.jpg").read_bytes())
    desk.sort()
    mine = desk.out / "Favourites/best.jpg"
    mine.parent.mkdir()
    (desk.out / "Blue Jay/2026-01-01_09-00-00_Blue Jay.jpg").rename(mine)
    desk.sort()
    ours = next(r for r in desk.records.values() if r.paths == [desk.out / JAY1])
    desk.fixer.fix([ours], ["Osprey"])
    assert mine.exists() and OSPREY in desk.tree()


def test_a_file_the_user_refiled_after_a_fix_is_left_alone(desk):
    desk.fixer.fix([desk.jay], ["Osprey"])
    mine = desk.out / "Bald Eagle/2026-01-01_08-00-00_Bald Eagle.jpg"
    mine.parent.mkdir()
    (desk.out / OSPREY).rename(mine)
    desk.sort()
    assert mine.exists() and len(desk.tree()) == 4 and not desk.records["20260101_080000.jpg"].fixed


def test_a_missing_output_drive_keeps_the_move_waiting(desk):
    away = desk.out.with_name("unplugged")
    desk.fixer.fix([desk.jay], ["Osprey"])
    desk.out.rename(away)
    assert "next sort" in desk.fixer.undo()[0]
    away.rename(desk.out)
    desk.sort()
    assert JAY1 in desk.tree() and OSPREY not in desk.tree()


def test_a_crash_after_the_move_leaves_no_claim_on_the_old_place(desk, monkeypatch):
    class Killed(BaseException):
        pass

    def die(*a):
        raise Killed
    with monkeypatch.context() as m:
        m.setattr(Store, "forget_place", die)
        with pytest.raises(Killed):
            desk.fixer.fix([desk.jay], ["Osprey"])
    assert OSPREY in desk.tree()
    desk.sort()
    s = Store(desk.results, ts.model_id())
    assert s.placement(desk.out, JAY1) is None and s.placement(desk.out, OSPREY) == ["Osprey"]
    s.close()
    assert len(desk.tree()) == 4


def test_an_error_after_the_move_does_not_lose_track_of_the_file(desk, monkeypatch):
    real = fx.Fixes._open

    def shaky(self):
        real(self)
        db = self._db

        class Db:
            def __getattr__(self, name):
                return getattr(db, name)

            def __enter__(self):
                return db.__enter__()

            def __exit__(self, *a):
                return db.__exit__(*a)

            def execute(self, sql, *a):
                if sql.startswith("DELETE FROM waiting"):
                    raise sqlite3.OperationalError("locked")
                return db.execute(sql, *a)
        self._db = Db()
    monkeypatch.setattr(fx.Fixes, "_open", shaky)
    assert desk.fixer.fix([desk.jay], ["Osprey"]) == [] and desk.jay.paths == [desk.out / OSPREY]
    monkeypatch.undo()


def test_a_fix_from_part_of_the_card_covers_every_copy_the_app_made(desk):
    twin = desk.src / "20260101_090000.jpg"
    twin.write_bytes((desk.src / "20260101_080000.jpg").read_bytes())
    desk.sort()
    twin.unlink()
    f = desk.fixes()
    f.save({desk.jay.key: ["Osprey"]}, [])
    f.close()
    desk.sort()
    assert sum(p.startswith("Osprey/") for p in desk.tree()) == 2 and JAY1 not in desk.tree()


@pytest.mark.parametrize("move", [False, True])
def test_a_fixed_original_inside_the_output_stays_and_is_not_copied(desk, move):
    before = desk.tree()

    def go(move):
        return ts.run_sort(desk.out / "Blue Jay", desk.out, 0.4, "USA", "VA", move, False, ts.logging.getLogger("t"),
                           results_path=desk.results)
    r = go(move)
    desk.fixer.set_records(r.records)
    desk.fixer.fix([r.records[0]], ["Osprey"])
    assert desk.tree() == before
    go(False)
    assert desk.tree() == before


def test_undoing_right_never_moves_the_file(desk):
    r = desk.sort(name_birds=False)
    jay, start = r.records[0], desk.tree()
    assert jay.names == ["Blue Jay"] and jay.suggested == ["Bird"]
    desk.fixer.right([jay])
    assert desk.fixer.undo() == [] and desk.tree() == start and jay.names == ["Blue Jay"]


def test_undo_goes_back_to_an_answer_that_was_still_waiting(desk, monkeypatch):
    with monkeypatch.context() as m:
        busy(m)
        desk.fixer.fix([desk.jay], ["Osprey"])
    desk.fixer.fix([desk.jay], ["Bald Eagle"])
    assert desk.fixer.undo() == [] and OSPREY in desk.tree() and desk.jay.names == ["Osprey"]
    assert desk.fixer.undo() == [] and JAY1 in desk.tree() and len(desk.tree()) == 4


def test_undoing_right_restores_a_waiting_move(desk, monkeypatch):
    with monkeypatch.context() as m:
        busy(m)
        desk.fixer.fix([desk.jay], ["Osprey"])
    desk.fixer.right([desk.jay])
    desk.fixer.undo()
    assert OSPREY in desk.tree() and desk.answer("20260101_080000.jpg") == ["Osprey"]


def test_undo_can_be_tried_again_when_the_file_is_locked(desk, monkeypatch):
    desk.fixer.fix([desk.jay], ["Osprey"])

    def locked(path):
        raise PermissionError(13, "in use")
    with monkeypatch.context() as m:
        m.setattr(fx, "content_key", locked)
        assert "Try it again" in desk.fixer.undo()[0] and desk.fixer.can_undo
    assert desk.fixer.undo() == [] and JAY1 in desk.tree()


def test_a_new_answer_replaces_a_waiting_move_even_after_a_dry_run(desk, monkeypatch, tmp_path):
    with monkeypatch.context() as m:
        busy(m)
        desk.fixer.fix([desk.jay], ["Osprey"])
    r = desk.sort(dry_run=True)
    desk.fixer.fix([r.records[0]], ["Bald Eagle"])
    f, s = desk.fixes(), Store(desk.results, ts.model_id())
    assert f.waiting() == []
    f.close(), s.close()
    desk.sort()
    assert any("Bald Eagle" in p for p in desk.tree()) and OSPREY not in desk.tree()


@pytest.mark.parametrize("move", [False, True])
def test_a_new_file_answered_during_the_sort_gets_that_answer(desk, monkeypatch, tmp_path, move):
    real, out = ts.tc_plan.execute, tmp_path / "late"

    def late(*a, **k):
        f = desk.fixes()
        f.save({desk.jay.key: ["Osprey"]}, [])
        f.close()
        real(*a, **k)
    monkeypatch.setattr(ts.tc_plan, "execute", late)
    r = ts.run_sort(desk.src, out, 0.4, "USA", "VA", move, False, ts.logging.getLogger("t"), results_path=desk.results)
    assert OSPREY in files(out) and len(files(out)) == 4 and r.records[0].names == ["Osprey"]
    assert r.records[0].paths == [out / OSPREY]


def test_undoing_a_reject_puts_the_file_back(desk):
    before = desk.tree()
    desk.fixer.fix([desk.jay], ["Reject"])
    assert "Reject/2026-01-01_08-00-00_Reject.jpg" in desk.tree()
    assert desk.fixer.undo() == [] and desk.tree() == before
    desk.sort()
    assert desk.tree() == before
