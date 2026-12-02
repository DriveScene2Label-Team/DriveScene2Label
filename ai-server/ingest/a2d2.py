"""Adapt one released A2D2 front-center drive to the existing LiDAR + camera converter."""
import argparse
import json
import os
from pathlib import Path
import shutil
import zipfile

import cv2
import numpy as np

from .convert_folder import convert_folder
from .model import IngestError, quaternion

# The distributed scan is already in the camera-view frame (forward, left, up).
OPTICAL_TO_FLU = np.array([[0.,0.,1.],[-1.,0.,0.],[0.,-1.,0.]])


def read_points(path):
    with zipfile.ZipFile(path) as archive, archive.open("points.npy") as stream:
        member = archive.getinfo("points.npy")
        if member.file_size > 16 * 1024 ** 2:
            raise ValueError("A2D2 scan exceeds frame limit")
        version = np.lib.format.read_magic(stream)
        if version not in ((1, 0), (2, 0)):
            raise ValueError("Unsupported A2D2 scan")
        reader = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
        shape, fortran, dtype = reader(stream)
        if (len(shape) != 2 or shape[1] != 3 or not 0 < shape[0] <= 300000 or dtype.kind not in "fi"
                or shape[0]*3*dtype.itemsize != member.file_size-stream.tell()):
            raise ValueError("Invalid A2D2 point coordinates")
        points = np.frombuffer(stream.read(), dtype=dtype).reshape(shape, order="F" if fortran else "C")
        if not np.isfinite(points).all():
            raise ValueError("Non-finite A2D2 points")
        return points


def convert(root, image, work):
    sequence = image.parents[2]
    if image.parent.name != "cam_front_center" or image.parents[1].name != "camera" or not sequence.is_relative_to(root):
        raise IngestError("A2D2_FRONT_REQUIRED","Choose a front-center A2D2 frame")
    cal_file = next((d/"cams_lidars.json" for d in (sequence, *sequence.parents)
                     if d.is_relative_to(root) and (d/"cams_lidars.json").is_file()), None)
    if not cal_file or cal_file.stat().st_size > 1024 * 1024:
        raise IngestError("A2D2_CALIBRATION_REQUIRED","Missing A2D2 cams_lidars.json")
    camera = json.loads(cal_file.read_text())["cameras"]["front_center"]
    if camera["Lens"] != "Telecam":
        raise IngestError("A2D2_CALIBRATION_REQUIRED", "Expected front-center pinhole calibration")
    w,h = camera["Resolution"]
    folder = work/"rig"
    images, scans = folder/"images"/"CAM_FRONT", folder/"lidar"
    images.mkdir(parents=True)
    scans.mkdir()
    (folder/"rig.json").write_text(json.dumps({"lidar":{"channel":"LIDAR_TOP"}, "cameras":{"CAM_FRONT":{
        "width":w, "height":h, "K":camera["CamMatrixOriginal"], "dist":camera["Distortion"][0],
        "rotation":quaternion(OPTICAL_TO_FLU), "translation":[0,0,0]}}}))
    sources = {}
    members = sorted(image.parent.glob("*_camera_*.png"))
    if len(members) > 256:
        raise IngestError("A2D2_SCENE_TOO_LARGE","A native A2D2 scene supports at most 256 sweeps")
    for rgb in members:
        ts = int(json.loads(rgb.with_suffix(".json").read_text())["cam_tstamp"])
        if str(ts) in sources:
            raise ValueError("Duplicate A2D2 timestamp")
        sources[str(ts)] = rgb.relative_to(root).as_posix()
        scan = sequence/"lidar"/rgb.parent.name/rgb.name.replace("_camera_","_lidar_").replace(".png",".npz")
        np.save(scans/f"{ts}.npy",read_points(scan).astype(np.float32))
        try:
            os.link(rgb, images/f"{ts}.png")
        except OSError:
            shutil.copyfile(rgb, images/f"{ts}.png")
    times = sorted(map(int,sources))
    if len(times) < 2 or times[-1]-times[0] > 3600_000_000:
        raise ValueError("Invalid A2D2 capture interval")
    manifest = convert_folder(folder, work/"converted", overlay=False)
    manifest.update(sources=sources, sourceCamera=camera, maxGapSeconds=max(np.diff(times))/1e6)
    (work/"source.json").write_text(json.dumps(manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root","image","work"):
        parser.add_argument(name,type=Path)
    args = parser.parse_args()
    convert(args.root.resolve(),args.image.resolve(),args.work)
