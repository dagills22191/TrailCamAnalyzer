"""The update notice must be right about versions and silent about everything else."""
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import tc_update as u


@pytest.mark.parametrize("there,here,yes", [
    ("v1.10.0", "1.9.0", True), ("v1.7.0", "1.7.0", False), ("v1.6.1", "1.7.0", False), ("2.0", "1.7.0", True),
    ("1.7", "1.7.0", False), ("v1.8.0-beta", "1.7.0", False), ("", "1.7.0", False), (None, "1.7.0", False),
    (7, "1.7.0", False)])
def test_newer(there, here, yes):
    assert u.newer(there, here) is yes


@pytest.mark.parametrize("last,yes", [(None, True), ("x", True), (True, True), (1000, False), (1000 - 86400, True),
                                      (5000, True)])
def test_due(last, yes):
    assert u.due(last, now=1000) is yes


@pytest.mark.parametrize("reply,answer", [
    (b'{"tag_name": "v1.8.0"}', "v1.8.0"), (b'{"tag_name": "nightly"}', None), (b'{}', None), (b'[]', None),
    (b'<html>', None), (OSError("offline"), None), (TimeoutError(), None)])
def test_latest(monkeypatch, reply, answer):
    def urlopen(request, timeout):
        assert timeout <= 5
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)
    monkeypatch.setattr(u.urllib.request, "urlopen", urlopen)
    assert u.latest() == answer
