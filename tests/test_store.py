import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from tc_store import Store, content_key


def test_results_survive_reopening_and_ignore_other_models(tmp_path):
    db = tmp_path / "sub" / "r.db"
    s = Store(db, "m1")
    s.put("k", {"v": 1})
    s.close()
    assert Store(db, "m1").get("k") == {"v": 1}
    assert Store(db, "m2").get("k") is None


def test_key_follows_content_not_name(tmp_path):
    a, b, c = tmp_path / "a.jpg", tmp_path / "b.jpg", tmp_path / "c.jpg"
    a.write_bytes(b"x" * 200_000)
    shutil.copy(a, b)
    c.write_bytes(b"x" * 199_999 + b"y")
    assert content_key(a) == content_key(b) != content_key(c)


def test_placements(tmp_path):
    s = Store(tmp_path / "r.db", "m")
    s.plan_place(tmp_path, "Bird/a.jpg", ["Bird"])
    s.close()
    s = Store(tmp_path / "r.db", "m")
    assert s.placement(tmp_path, "bird\\A.jpg") == ["Bird"]
    assert s.placement(tmp_path / "other", "Bird/a.jpg") is None
    s.forget_place(tmp_path, "Bird/a.jpg")
    assert s.placement(tmp_path, "Bird/a.jpg") is None


def test_broken_database_never_raises(tmp_path):
    db = tmp_path / "r.db"
    db.write_bytes(b"this is not a database" * 100)
    s = Store(db, "m")
    s.put("k", {"v": 1})
    s.plan_place(tmp_path, "a", ["Bird"])
    s.flush()
    assert s.get("k") == {"v": 1} and s.placement(tmp_path, "a") == ["Bird"]
    s.close()


def test_locked_database_never_raises(tmp_path, monkeypatch):
    db = tmp_path / "r.db"
    Store(db, "m").close()
    other = sqlite3.connect(db)
    other.execute("BEGIN EXCLUSIVE")
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda p, timeout: real(p, timeout=0.05))
    s = Store(db, "m")
    s.put("k", {"v": 1})
    s.flush()
    assert s.get("k") == {"v": 1}
    other.close()


def test_damaged_file_is_replaced_once(tmp_path):
    path = tmp_path / "r.db"
    path.write_bytes(b"garbage" * 500)
    s = Store(path, "m")
    s.put("k", {"v": 1})
    s.close()
    assert Store(path, "m").get("k") == {"v": 1} and (tmp_path / "r.db.damaged").exists()
