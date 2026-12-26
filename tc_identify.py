"""Run the models: every animal in a photo or video becomes raw output to save.

Nothing here decides on names (see tc_labels), so changing a setting never needs
the models again.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

from tc_labels import FEATURE_MIN, missing_features, wants_bird_name

RAW_VERSION = 1
MIN_BOX = 0.20   # boxes fainter than this are mostly noise
MAX_BOXES = 12
CHUNK = 8
# Where to look in a video, as fractions of its length. The second set only if the first finds nothing.
LOOK_FIRST = (0.1, 0.5, 0.9)
LOOK_AGAIN = (0.0, 0.2, 0.3, 0.4, 0.65, 0.8)


def read_photo(path: Path):
    from speciesnet.utils import load_rgb_image
    image = load_rgb_image(str(path))
    if image is None:
        raise OSError("cannot read this photo")
    return image


def video_frames(path: Path, positions: Iterable[float]) -> list:
    """[(position, image)] for the frames that could be read."""
    import cv2
    from PIL import Image
    video = cv2.VideoCapture(str(path))
    try:
        total = int(video.get(cv2.CAP_PROP_FRAME_COUNT)) if video.isOpened() else 0
        out = []
        for position in positions:
            video.set(cv2.CAP_PROP_POS_FRAMES, int(position * max(total - 1, 0)))
            ok, frame = video.read() if total > 0 else (False, None)
            if ok:
                out.append((position, Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))))
        return out
    finally:
        video.release()


def readable(path: Path, is_video: bool) -> bool:
    """Whether a file that failed before can be read now."""
    try:
        if is_video:
            wanted = (*LOOK_FIRST, *LOOK_AGAIN)
            return len(video_frames(path, wanted)) == len(wanted)
        read_photo(path)
        return True
    except Exception:
        return False


def _box_pixels(image, bbox) -> tuple[int, int, int, int]:
    x, y, w, h = bbox
    left, top = int(x * image.width), int(y * image.height)
    return left, top, left + max(1, int(w * image.width)), top + max(1, int(h * image.height))


def bird_crop(image, bbox):
    """A square a little larger than the box, the framing BioCLIP 2 was tested with."""
    x, y, w, h = bbox
    cx, cy = (x + w / 2) * image.width, (y + h / 2) * image.height
    half = max(w * image.width, h * image.height) * 1.15 / 2
    return image.crop((max(0, int(cx - half)), max(0, int(cy - half)),
                       min(image.width, max(int(cx + half), int(cx) + 1)),
                       min(image.height, max(int(cy + half), int(cy) + 1))))


class Identifier:
    """detector and classifier are SpeciesNet's; encoder is a BirdEncoder, or None without bird naming."""

    def __init__(self, detector, classifier, encoder, log: logging.Logger, *,
                 has_animal: Callable[[dict], bool], workers: int = 4):
        self._detector, self._classifier, self._encoder = detector, classifier, encoder
        self._log, self._has_animal = log, has_animal
        self._pool = ThreadPoolExecutor(workers)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def photos(self, paths: list[Path]) -> Iterator[tuple[Path, dict]]:
        def load(path):
            try:
                image = read_photo(path)
                return image, self._detector.preprocess(image), None
            except Exception as e:  # corrupt files raise all sorts of things
                return None, None, str(e) or type(e).__name__

        pending = [self._pool.submit(load, p) for p in paths[:CHUNK * 2]]
        for start in range(0, len(paths), CHUNK):
            chunk = paths[start:start + CHUNK]
            loaded = [f.result() for f in pending[:CHUNK]]
            following = paths[start + CHUNK * 2:start + CHUNK * 3]
            pending = pending[CHUNK:] + [self._pool.submit(load, p) for p in following]
            good = [(image, ready) for image, ready, error in loaded if error is None]
            frames = iter(self._frames(good))
            for path, (_, _, error) in zip(chunk, loaded):
                if error is None:
                    yield path, {"v": RAW_VERSION, "error": None, "frames": [next(frames)]}
                else:
                    self._log.warning("Could not read %s (%s); it goes to Review.", path.name, error)
                    yield path, {"v": RAW_VERSION, "error": error, "frames": []}

    def videos(self, paths: list[Path]) -> Iterator[tuple[Path, dict]]:
        ahead = [self._pool.submit(self._read_video, p, LOOK_FIRST) for p in paths[:2]]
        for i, path in enumerate(paths):
            shots = ahead.pop(0).result()
            if i + 2 < len(paths):
                ahead.append(self._pool.submit(self._read_video, paths[i + 2], LOOK_FIRST))
            raw = {"v": RAW_VERSION, "error": None, "frames": self._shots(shots)}
            wanted = len(LOOK_FIRST)
            if not self._has_animal(raw):
                more = self._read_video(path, LOOK_AGAIN)
                shots, wanted = shots + more, wanted + len(LOOK_AGAIN)
                raw["frames"] += self._shots(more)
            # The very last frames are often unreadable in a good file, so allow for a few misses.
            if len(shots) < wanted * 2 / 3 and not self._has_animal(raw):
                raw["error"] = "cannot read this video" if not shots else "only part of this video could be read"
                self._log.warning("%s: %s; it goes to Review.", path.name, raw["error"])
            yield path, raw

    def _read_video(self, path: Path, positions) -> list:
        try:
            return video_frames(path, positions)
        except Exception as e:
            self._log.debug("Video %s failed: %s", path.name, e)
            return []

    def _shots(self, shots: list) -> list[dict]:
        frames = self._frames([(image, self._detector.preprocess(image)) for _, image in shots])
        for frame, (position, _) in zip(frames, shots):
            frame["at"] = position
        return frames

    def _frames(self, images: list) -> list[dict]:
        """Detect, then classify every box, then get bird features for the likely birds."""
        frames, crops = [], []
        for n, (image, ready) in enumerate(images):
            found = self._detector.predict(str(n), ready).get("detections") or []
            dets = [{"label": d["label"], "conf": round(float(d["conf"]), 4), "bbox": list(d["bbox"])} for d in found]
            boxes = [d for d in dets if d["conf"] >= MIN_BOX][:MAX_BOXES]
            frame = {"crops": []}
            for group in ([d] for d in boxes) if boxes else [dets[:1]]:
                whole = not boxes
                piece = image.crop(_box_pixels(image, group[0]["bbox"])) if not whole else image
                crop = {"dets": group, "whole": whole, "classes": [], "scores": [], "feat": None}
                frame["crops"].append(crop)
                crops.append((crop, image, piece))
            frames.append(frame)
        ready = list(self._pool.map(lambda c: self._classifier.preprocess(c[2]), crops))
        for k in range(0, len(crops), 16):
            ids = [str(i) for i in range(k, min(k + 16, len(crops)))]
            for i, result in zip(ids, self._classifier.batch_predict(ids, ready[k:k + 16])):
                answer = result.get("classifications") or {}
                crops[int(i)][0]["classes"] = list(answer.get("classes", []))
                crops[int(i)][0]["scores"] = [round(float(s), 4) for s in answer.get("scores", [])]
        self._name_birds([(crop, image) for crop, image, _ in crops if wants_bird_name(crop, FEATURE_MIN)])
        return frames

    def _name_birds(self, birds: list) -> None:
        if self._encoder is None or not birds:
            return
        whole = [0.0, 0.0, 1.0, 1.0]
        pieces = [bird_crop(image, whole if crop["whole"] else crop["dets"][0]["bbox"]) for crop, image in birds]
        for (crop, _), feature in zip(birds, self._encoder.encode(pieces)):
            crop["feat"] = feature

    def finish(self, path: Path, raw: dict, is_video: bool) -> bool:
        """Add bird features to a result saved while the bird model was off or missing."""
        todo: dict[int, list[dict]] = {}
        for f, c in missing_features(raw):
            todo.setdefault(f, []).append(raw["frames"][f]["crops"][c])
        try:
            for f, crops in todo.items():
                if is_video:
                    shots = video_frames(path, [raw["frames"][f]["at"]])
                    if not shots:
                        return False
                    image = shots[0][1]
                else:
                    image = read_photo(path)
                self._name_birds([(crop, image) for crop in crops])
        except OSError as e:
            self._log.warning("Could not read %s again (%s)", path.name, e)
            return False
        return True
