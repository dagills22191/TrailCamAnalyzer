"""Is there a newer version? Asks GitHub for one number and sends nothing about the user."""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Optional

PAGE = "https://github.com/dagills22191/TrailCamAnalyzer/releases/latest"
_API = "https://api.github.com/repos/dagills22191/TrailCamAnalyzer/releases/latest"
_DAY = 24 * 3600


def _numbers(version: object) -> Optional[tuple[int, ...]]:
    m = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", version.strip()) if isinstance(version, str) else None
    if not m:
        return None
    parts = [int(p) for p in m[1].split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def newer(there: object, here: str) -> bool:
    """Whether one version is newer than another. False for anything that is not a version."""
    a, b = _numbers(there), _numbers(here)
    return a is not None and b is not None and a > b


def due(last: object, now: float) -> bool:
    """Whether a day has passed since the last check. A clock that was set back counts as due."""
    return not isinstance(last, (int, float)) or isinstance(last, bool) or not 0 <= now - last < _DAY


def latest(timeout: float = 5) -> Optional[str]:
    """The newest released version, or None when it cannot be found out for any reason."""
    try:
        request = urllib.request.Request(_API, headers={"User-Agent": "TrailCamSorter",
                                                        "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            tag = json.loads(reply.read(1_000_000))["tag_name"]
        return tag if _numbers(tag) else None
    except Exception:
        return None
