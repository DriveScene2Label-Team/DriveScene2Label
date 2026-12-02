"""Measure the A2D2 sensor adapter against a native ZIP without launching GPU inference."""
import argparse
import importlib.metadata
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai-server"))
from ingest.a2d2 import convert


def measure(archive, scratch):
    with TemporaryDirectory(dir=scratch) as temp:
        root = (Path(temp)/"source").resolve()
        work = (Path(temp)/"work").resolve()
        with ZipFile(archive) as source:
            if not all((root/member.filename).resolve().is_relative_to(root) for member in source.infolist()):
                raise ValueError("Invalid archive member")
            source.extractall(root)
        rgb = next(iter(sorted(root.rglob("*_camera_*.png"))))
        started = time.perf_counter()
        convert(root, rgb, work)
        wall = time.perf_counter()-started
        meta = json.loads((work/"source.json").read_text())
        return dict(scope="local_cpu_conversion", archive=archive.name, input_frame=rgb.name,
                    kiss_icp=importlib.metadata.version("kiss-icp"), elapsed_seconds=round(wall,4),
                    input_sweeps_per_second=meta["sweeps"]/wall, keyframes=meta["keyframes"],
                    sweeps=meta["sweeps"], height_m=meta["lidar_height_m"], pose_source=meta["pose_source"],
                    max_gap_seconds=meta["maxGapSeconds"])


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives",type=Path,nargs="+")
    parser.add_argument("--scratch",type=Path)
    args=parser.parse_args()
    for archive in args.archives:
        print(json.dumps(measure(archive,args.scratch),allow_nan=False))
