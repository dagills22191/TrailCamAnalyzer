import logging
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_identify as ti

LOG = logging.getLogger("test")
BIRD = "u;aves;;;;;bird"


class Detector:
    def __init__(self, *dets):
        self.dets, self.calls = list(dets), 0

    def preprocess(self, image):
        return image

    def predict(self, name, image):
        self.calls += 1
        return {"detections": self.dets}


class Classifier:
    label = BIRD

    def __init__(self):
        self.sizes = []

    def preprocess(self, image):
        self.sizes.append(image.size)
        return image

    def batch_predict(self, ids, images):
        assert len(set(ids)) == len(ids)
        return [{"filepath": i, "classifications": {"classes": [self.label], "scores": [0.9]}} for i in ids]


class Encoder:
    def __init__(self):
        self.sizes = []

    def encode(self, crops):
        self.sizes += [c.size for c in crops]
        return ["feat"] * len(crops)


def det(conf, bbox=(0.0, 0.0, 0.5, 0.5), label="animal"):
    return {"label": label, "conf": conf, "bbox": list(bbox), "category": "1"}


@pytest.fixture
def photo(tmp_path):
    pytest.importorskip("speciesnet")

    def make(name="a.jpg"):
        Image.new("RGB", (200, 100), "green").save(tmp_path / name)
        return tmp_path / name
    return make


def make(detector, encoder=None, has_animal=lambda raw: True):
    c = Classifier()
    return ti.Identifier(detector, c, encoder, LOG, has_animal=has_animal), c


def test_every_solid_box_is_classified(photo):
    who, c = make(Detector(det(0.9), det(0.3, (0.5, 0.5, 0.25, 0.5)), det(0.19)), Encoder())
    [(_, raw)] = who.photos([photo()])
    assert c.sizes == [(100, 50), (50, 50)]
    assert [x["feat"] for x in raw["frames"][0]["crops"]] == ["feat", "feat"]


def test_photo_without_a_solid_box_is_classified_whole(photo):
    who, c = make(Detector(det(0.05)))
    [(_, raw)] = who.photos([photo()])
    assert c.sizes == [(200, 100)] and raw["frames"][0]["crops"][0]["dets"][0]["conf"] == 0.05


def test_unreadable_photo_is_reported_and_the_rest_continue(photo, tmp_path):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"nope")
    paths = [photo("1.jpg"), bad] + [photo(f"{i}.jpg") for i in range(2, 30)]
    who, _ = make(Detector(det(0.9)))
    got = list(who.photos(paths))
    assert [p for p, _ in got] == paths
    assert [bool(r["error"]) for _, r in got] == [False, True] + [False] * 28


def test_non_birds_never_reach_the_bird_model(photo):
    e = Encoder()
    who, c = make(Detector(det(0.9)), e)
    c.label = "u;mammalia;carnivora;canidae;canis;familiaris;domestic dog"
    list(who.photos([photo()]))
    assert e.sizes == []


def fake_video(monkeypatch, readable=lambda p: True):
    asked = []

    def frames(path, positions):
        asked.append(tuple(positions))
        return [(p, Image.new("RGB", (64, 64))) for p in positions if readable(p)]
    monkeypatch.setattr(ti, "video_frames", frames)
    return asked


def test_video_looks_at_three_frames_then_six_more_only_if_empty(monkeypatch):
    asked = fake_video(monkeypatch)
    found, _ = make(Detector(det(0.9)))
    [(_, raw)] = found.videos([Path("v.mp4")])
    assert asked == [ti.LOOK_FIRST] and len(raw["frames"]) == 3
    asked.clear()
    empty, _ = make(Detector(), has_animal=lambda raw: False)
    [(_, raw)] = empty.videos([Path("v.mp4")])
    assert asked == [ti.LOOK_FIRST, ti.LOOK_AGAIN] and len(raw["frames"]) == 9 and raw["error"] is None


def test_broken_videos_are_flagged(monkeypatch, tmp_path):
    fake_video(monkeypatch, readable=lambda p: p < 0.3)
    who, _ = make(Detector(), has_animal=lambda raw: False)
    assert "part" in next(who.videos([Path("v.mp4")]))[1]["error"]
    monkeypatch.undo()
    pytest.importorskip("cv2")
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"nope")
    assert next(who.videos([bad]))[1]["error"]


def test_real_video_frames(tmp_path):
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    path = tmp_path / "v.mp4"
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
    for i in range(20):
        out.write(np.full((48, 64, 3), i * 12, np.uint8))
    out.release()
    shots = ti.video_frames(path, (0.1, 0.5, 0.9))
    grey = [image.getpixel((5, 5))[0] for _, image in shots]
    assert len(shots) == 3 and grey == sorted(grey) and grey[0] < grey[2]


def test_bird_model_can_catch_up_later(photo):
    path = photo()
    without, _ = make(Detector(det(0.9)))
    [(_, raw)] = without.photos([path])
    assert raw["frames"][0]["crops"][0]["feat"] is None
    detector = Detector()
    later, c = make(detector, Encoder())
    assert later.finish(path, raw, False)
    assert raw["frames"][0]["crops"][0]["feat"] == "feat" and detector.calls == 0 and c.sizes == []


def test_large_photos_are_read_a_few_at_a_time(photo, monkeypatch):
    monkeypatch.setattr(ti, "CHUNK_PIXELS", 45_000)  # each test photo is 20,000 pixels
    paths = [photo(f"{i}.jpg") for i in range(5)]
    assert [len(c) for c in ti._chunks(paths)] == [2, 2, 1]
    who, _ = make(Detector(det(0.9)))
    assert [p for p, _ in who.photos(paths)] == paths


def test_out_of_gpu_memory_moves_that_model_to_the_cpu(photo):
    torch = pytest.importorskip("torch")

    class Tight(Detector):
        device = "cuda"

        class model:
            moved = None

            @classmethod
            def to(cls, where):
                cls.moved = where

        def predict(self, name, image):
            if self.device == "cuda":
                raise torch.cuda.OutOfMemoryError("full")
            return super().predict(name, image)
    d = Tight(det(0.9))
    who, _ = make(d)
    [(_, raw)] = who.photos([photo()])
    assert raw["error"] is None and d.device == d.model.moved == "cpu"
