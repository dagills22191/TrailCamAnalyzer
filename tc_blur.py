"""Is a photo too blurred to be any use? Two numbers, measured once per photo."""
from __future__ import annotations

import io
from pathlib import Path
from typing import Optional

BLURRED = 1.0        # sharpness under this is no use at all
BLURRED_COLOR = 2.0  # daylight photos hold more detail; dark night ones score 1.5 even when sharp
COLORFUL = 8.0


def is_blurred(sharpness: float, color: float) -> bool:
    return sharpness < (BLURRED_COLOR if color > COLORFUL else BLURRED)


def measure(path: Path) -> Optional[tuple[float, float]]:
    """(sharpness, color), or None when the photo cannot be read."""
    try:
        import cv2
        import numpy as np
        from PIL import Image
        with Image.open(io.BytesIO(path.read_bytes())) as image:
            image.draft("RGB", (1280, 960))  # reads a large photo at a fraction of its size
            rgb = image.convert("RGB")
        # The cut-off rows hold the strip where the camera prints the date.
        grey = np.asarray(rgb.convert("L").resize((960, 640)), np.float32)[20:570]
        detail = np.abs(cv2.Laplacian(cv2.GaussianBlur(grey, (0, 0), 1.0), cv2.CV_32F))
        tiles = detail.reshape(11, 50, 16, 60).mean((1, 3))
        small = np.asarray(rgb.resize((160, 100)), np.float32)[4:86]
        return float(np.percentile(tiles, 90)), float((small.max(2) - small.min(2)).mean())
    except Exception:
        return None
