"""Time a full identification run. Nothing is copied, and saved results are not used.

    python scripts/benchmark_sorter.py "D:/TrailCam/June2024" --country USA --region VA --device gpu
"""
from __future__ import annotations

import argparse
import json
import logging
import platform
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trailcam_sorter import DEVICE_CHOICES, run_sort  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("--country")
    parser.add_argument("--region")
    parser.add_argument("--device", choices=DEVICE_CHOICES, default="auto")
    parser.add_argument("--no-bird-names", action="store_true")
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args()
    logging.basicConfig(format="%(asctime)s  %(message)s", level=logging.INFO)

    with tempfile.TemporaryDirectory() as tmp:
        result = run_sort(args.source.resolve(), Path(tmp) / "out", 0.4, args.country, args.region, False, True,
                          logging.getLogger("benchmark"), device=args.device, name_birds=not args.no_bird_names,
                          results_path=Path(tmp) / "results.db")
    report = {"platform": platform.platform(), "processor": platform.processor(), "device": args.device,
              "photos": result.photos, "videos": result.videos, "timings_seconds": result.phase_timings}
    print(json.dumps(report, indent=2))
    if args.report_json:
        args.report_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
