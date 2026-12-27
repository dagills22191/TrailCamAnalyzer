"""Bird naming: which species are possible in a place, and BioCLIP 2 to pick one.

BioCLIP 2 always picks something, so callers must only hand it crops SpeciesNet
already believes are birds. Its text side is precomputed (tools/make_bird_text.py);
the app runs the image side only, and matching a saved result needs no model.
"""
from __future__ import annotations

import base64
import json
import logging
import sys
from functools import lru_cache
from pathlib import Path
from typing import Optional

import numpy as np

BIOCLIP_REPO = "imageomics/bioclip-2"
BIOCLIP_REVISION = "2957b322090f9cb17ae72c71981c7218a28d81e0"
BIOCLIP_FILES = ["open_clip_config.json", "open_clip_model.safetensors", "merges.txt", "vocab.json",
                 "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json"]
BATCH = 16


def data_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "data"


@lru_cache(maxsize=1)
def _lists() -> dict:
    return json.loads((data_dir() / "birds.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _text() -> tuple[np.ndarray, float]:
    with np.load(data_dir() / "bird_text.npz") as f:
        if str(f["model"]) != BIOCLIP_REVISION:
            raise RuntimeError("bird_text.npz was built for a different BioCLIP version")
        return f["text"].astype(np.float32), float(f["scale"])


@lru_cache(maxsize=1)
def common_names() -> dict[str, str]:
    """Scientific name (lower case) -> the common name used for folders."""
    return {sci.lower(): common for sci, common in _lists()["species"]}


def region_key(country: Optional[str], region: Optional[str]) -> Optional[str]:
    """The bird list to use, or None when there is none for this place."""
    regions = _lists()["regions"]
    state = f"{country}-{region}".upper()
    return state if region and state in regions else country if country in regions else None


def birds_of(country: Optional[str], region: Optional[str]) -> list[str]:
    """Common names of the birds that live here."""
    key, lists = region_key(country, region), _lists()
    return [lists["species"][i][1] for i in lists["regions"][key]] if key else []


class BirdMatcher:
    """Matches saved image features against the birds of one region."""

    def __init__(self, key: str):
        lists = _lists()
        index = lists["regions"][key]
        self.names = [lists["species"][i][1] for i in index]
        text, self._scale = _text()
        self._text = text[index]

    def match(self, feature: str) -> tuple[str, float]:
        logits = self._scale * (self._text @ unpack(feature))
        p = np.exp(logits - logits.max())
        best = int(p.argmax())
        return self.names[best], float(p[best] / p.sum())


def pack(vector: np.ndarray) -> str:
    return base64.b64encode(vector.astype(np.float16).tobytes()).decode("ascii")


def unpack(feature: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(feature), dtype=np.float16).astype(np.float32)


class BirdEncoder:
    """BioCLIP 2's image side. Downloads about 1.7 GB the first time."""

    def __init__(self, log: logging.Logger, use_gpu: bool = False):
        import open_clip
        import torch
        from huggingface_hub import snapshot_download

        want = dict(repo_id=BIOCLIP_REPO, revision=BIOCLIP_REVISION, allow_patterns=BIOCLIP_FILES)
        folder = None
        try:
            cached = Path(snapshot_download(local_files_only=True, **want))
            if all((cached / name).is_file() for name in BIOCLIP_FILES):
                folder = cached
        except Exception:
            pass  # not cached yet, or incomplete
        if folder is None:
            log.info("Downloading the bird model (BioCLIP 2, about 1.7 GB, one time)...")
            folder = snapshot_download(**want)
        self._torch = torch
        self.device = "cuda" if use_gpu and torch.cuda.is_available() else "cpu"
        model, _, self._prepare = open_clip.create_model_and_transforms(f"local-dir:{folder}")
        # Only the image side is used; drop the text side to save memory.
        model.transformer = None
        model.token_embedding = None
        self._model = model.eval()
        if self.device == "cuda":
            try:
                self._model.half().to("cuda")
            except torch.cuda.OutOfMemoryError:
                self._to_cpu()
                log.warning("Not enough GPU memory for the bird model; it will run on the CPU.")
        log.info("Bird model ready (%s)", "GPU" if self.device == "cuda" else "CPU")

    def encode(self, crops: list) -> list[str]:
        out: list[str] = []
        for k in range(0, len(crops), BATCH):
            batch = self._torch.stack([self._prepare(c) for c in crops[k:k + BATCH]])
            try:
                out += self._run(batch)
            except self._torch.cuda.OutOfMemoryError:
                self._to_cpu()
                out += self._run(batch)
        return out

    def _to_cpu(self) -> None:
        self._model.to("cpu").float()
        self.device = "cpu"
        self._torch.cuda.empty_cache()

    def _run(self, batch) -> list[str]:
        batch = batch.to(self.device)
        if self.device == "cuda":
            batch = batch.half()
        with self._torch.inference_mode():
            features = self._model.encode_image(batch, normalize=True).float().cpu().numpy()
        return [pack(f) for f in features]
