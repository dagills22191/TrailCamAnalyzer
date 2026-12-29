"""The two numbers behind Reject, on made-up pictures."""
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_blur as b


def picture(tmp_path, blur=0, color=False, dark=False):
    rng = np.random.default_rng(1)
    a = rng.integers(0, 256, (120, 160, 3 if color else 1), np.uint8)
    im = Image.fromarray(np.repeat(a, 3, 2) if not color else a).resize((1920, 1280))
    if dark:
        im = Image.eval(im, lambda v: v // 6)
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    path = tmp_path / "p.jpg"
    im.save(path, quality=95)
    return path


def test_sharp_and_blurred_pictures(tmp_path):
    assert not b.is_blurred(*b.measure(picture(tmp_path)))
    assert not b.is_blurred(*b.measure(picture(tmp_path, dark=True)))
    assert b.is_blurred(*b.measure(picture(tmp_path, blur=60)))


def test_color_is_told_from_night(tmp_path):
    assert b.measure(picture(tmp_path, color=True))[1] > b.COLORFUL > b.measure(picture(tmp_path))[1]


@pytest.mark.parametrize("sharpness,color,blurred", [
    (0.99, 0, True), (1.0, 0, False), (1.99, 8, False), (1.99, 8.1, True), (2.0, 30, False)])
def test_limits(sharpness, color, blurred):
    assert b.is_blurred(sharpness, color) is blurred


def test_a_file_that_cannot_be_opened(tmp_path):
    (tmp_path / "x.jpg").write_bytes(b"not a picture")
    assert b.measure(tmp_path / "x.jpg") is None
    assert b.measure(tmp_path / "missing.jpg") is None
