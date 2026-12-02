"""Inventory and fingerprint the local experiment archives without extracting them."""
import argparse
import hashlib
import json
import tarfile
import time
import zipfile
from pathlib import Path


def inspect(path):
    started = time.monotonic()
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            names = [x.filename for x in archive.infolist() if not x.is_dir()]
        photos = [n for n in names if n.endswith(".png") and
                  any(part in n.split("/") for part in ("image_2", "camera", "train", "val", "test"))]
        lidar = sum(n.endswith((".bin", ".npz")) for n in names)
        labels = sum(any(part in n.split("/") for part in ("label3D", "label_2", "trainannot", "valannot", "testannot")) for n in names)
        expected = len(photos)
        scenes = None
    else:
        scenes = []
        expected = lidar = labels = 0
        with tarfile.open(path, "r|gz") as archive:
            for member in archive:
                if not member.isfile():
                    continue
                name = member.name.removeprefix("./")
                if name.startswith("samples/CAM_") and name.lower().endswith((".jpg", ".png")):
                    expected += 1
                elif name.startswith("samples/LIDAR_TOP/"):
                    lidar += 1
                elif name == "v1.0-mini/scene.json":
                    scenes = [{"name": s["name"], "frames": s["nbr_samples"]} for s in json.load(archive.extractfile(member))]
                elif name == "v1.0-mini/sample_annotation.json":
                    labels = len(json.load(archive.extractfile(member)))
    return {"archive": path.name, "size_bytes": path.stat().st_size, "sha256": checksum,
            "source_camera_images_for_clip": expected, "source_lidar_frames": lidar,
            "source_label_count": labels, "label_count_unit": "annotations" if scenes is not None else "files",
            "scenes": scenes, "inspection_seconds": round(time.monotonic() - started, 3)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    paths = sorted(p for p in args.directory.rglob("*") if p.is_file() and p.name.lower().endswith((".zip", ".tgz", ".tar.gz")))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as stream:
        for path in paths:
            result = inspect(path)
            print(json.dumps(result, ensure_ascii=False), file=stream, flush=True)
            print(result["archive"], result["source_camera_images_for_clip"], flush=True)
