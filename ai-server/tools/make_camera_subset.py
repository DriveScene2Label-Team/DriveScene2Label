"""Make a copy of a nuScenes-format dataset that keeps only some cameras (LiDAR and everything else unchanged).

For testing VESPA with one or two cameras on real data, e.g. through the upload flow:

  python tools/make_camera_subset.py --data-root /data/v1.0-mini --version v1.0-mini \
      --cameras CAM_FRONT CAM_BACK --out /tmp/mini-front-back [--copy] [--zip /tmp/mini-front-back.zip]

Metadata: sample_data, calibrated_sensor and sensor rows of the other cameras are removed; the other tables are
copied as they are. Files: by default samples/, sweeps/ and maps/ are symlinked (local runs only). --copy copies
just the files the remaining sample_data rows and maps reference, so the folder (or --zip) can be uploaded.
"""
import argparse
import json
import os
import shutil
import zipfile
from pathlib import Path


def subset(data_root, version, cameras, out, copy=False):
    src, out = Path(data_root), Path(out)
    meta, out_meta = src / version, out / version
    out_meta.mkdir(parents=True, exist_ok=False)
    J = lambda name: json.loads((meta / f"{name}.json").read_text())
    sensors = J("sensor")
    known = {s["channel"] for s in sensors if s["modality"] == "camera"}
    unknown = set(cameras) - known
    if unknown:
        raise SystemExit(f"not cameras of this dataset: {sorted(unknown)} (has {sorted(known)})")
    drop_sensors = {s["token"] for s in sensors if s["modality"] == "camera" and s["channel"] not in cameras}
    calib = J("calibrated_sensor")
    drop_calib = {c["token"] for c in calib if c["sensor_token"] in drop_sensors}
    sample_data = [sd for sd in J("sample_data") if sd["calibrated_sensor_token"] not in drop_calib]
    tables = {"sensor": [s for s in sensors if s["token"] not in drop_sensors],
              "calibrated_sensor": [c for c in calib if c["token"] not in drop_calib],
              "sample_data": sample_data}
    for f in meta.glob("*.json"):
        if f.stem in tables:
            (out_meta / f.name).write_text(json.dumps(tables[f.stem]))
        else:
            shutil.copyfile(f, out_meta / f.name)
    if copy:
        files = [sd["filename"] for sd in sample_data] + [m["filename"] for m in J("map")]
        for rel in files:
            target = out / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / rel, target)
    else:
        for name in ("samples", "sweeps", "maps"):
            if (src / name).exists():
                os.symlink((src / name).resolve(), out / name)
    return {"cameras": sorted(cameras), "sample_data": len(sample_data),
            "sample_data_removed": sum(1 for _ in J("sample_data")) - len(sample_data)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", required=True, help="folder holding <version>/ and samples/")
    ap.add_argument("--version", required=True)
    ap.add_argument("--cameras", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--copy", action="store_true", help="copy the referenced files instead of symlinking folders")
    ap.add_argument("--zip", help="also write this .zip of the copied folder (implies --copy)")
    a = ap.parse_args()
    report = subset(a.data_root, a.version, a.cameras, a.out, copy=a.copy or bool(a.zip))
    if a.zip:
        out = Path(a.out)
        with zipfile.ZipFile(a.zip, "w", zipfile.ZIP_STORED) as z:  # JPG/bin barely compress
            for p in sorted(out.rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(out).as_posix())
    print(json.dumps(report))


if __name__ == "__main__":
    main()
