"""Native A2D2 labeling using the same converted nuScenes scene and VESPA runner as rig uploads."""
import copy
from contextlib import nullcontext
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
import time

from schemas.auto_label import AutoLabelRequest
from services.gpu_lock import file_lock
from services.gpu_gate import GPU_GATE
from services.parking_axis import parking_enabled
from services.vespa_service import VespaError

log = logging.getLogger("uvicorn.error").getChild("catalog_scene")


def camera_corners(box, scan_world):
    """8 corners of a WORLD box in the camera-view frame (x forward, y left, z up; metres).

    Corner i has box-local signs (x, y, z) = bits (4, 2, 1) of i, so 0, 2, 6, 4 is the bottom ring and
    i + 1 is the corner above i. The 3D frame viewer draws `corners3d` with this order.
    """
    from ingest.model import rotation_matrix
    import numpy as np
    signs=np.array([[x,y,z] for x in (-1,1) for y in (-1,1) for z in (-1,1)])
    w,l,h=box["size"]
    corners=(signs*np.array([l,w,h])/2) @ rotation_matrix(box["rotation"]).T + box["translation"]
    return corners @ scan_world[:3,:3].T+scan_world[:3,3]


def native_scene(service, root, image, request):
    from ingest.model import pose_matrix
    from services.catalog_frame_metrics import box_metrics
    import numpy as np

    def project(points, vertices=False):
        # Brown-Conrady projection to the original front-center telecamera PNG.
        xy = np.stack((-points[:,1]/points[:,0], -points[:,2]/points[:,0]),axis=1)
        x,y = xy.T
        k1,k2,p1,p2,k3 = np.ravel(camera["Distortion"])
        r = x*x+y*y
        scale = 1+k1*r+k2*r*r+k3*r*r*r
        K = np.asarray(camera["CamMatrixOriginal"])
        u = K[0,0]*(x*scale+2*p1*x*y+p2*(r+2*x*x))+K[0,2]
        v = K[1,1]*(y*scale+p1*(r+2*y*y)+2*p2*x*y)+K[1,2]
        if vertices:
            return np.stack((u, v), axis=1).tolist()
        x1,x2=np.clip([min(u),max(u)],0,width)
        y1,y2=np.clip([min(v),max(v)],0,height)
        return [float(x1),float(y1),float(x2),float(y2)] if x2>x1 and y2>y1 else None

    physical = request.lidar_path is not None
    sequence = (image.parents[2] if physical else image).relative_to(root).as_posix()
    key = hashlib.sha256(sequence.encode()).hexdigest()
    namespace = "native-a2d2-v1" if physical else "native-photo-v1"
    if parking_enabled(physical):
        namespace = "native-a2d2-parking-v2"
    cache = service.output_root/namespace/str(request.dataset_key)/key
    cache.mkdir(parents=True,exist_ok=True)
    payload_file = cache/"scene.json"
    started = time.monotonic()
    with file_lock(cache/"convert.lock", timeout=5):
        if not payload_file.is_file():
            with tempfile.TemporaryDirectory(dir=cache) as scratch:
                work = Path(scratch)
                env = os.environ.get("UNIDEPTH_PYTHON", str(service.python))
                module = "ingest.a2d2" if physical else "ingest.single_photo"
                command = [env, "-m", module, str(root), str(image), str(work)]
                if not physical and request.calibration_path:
                    command.extend(["--calibration", str(root / request.calibration_path)])
                log.info("[VESPA_NATIVE_SCENE] dataset=%s sequence=%s stage=%s event=started",request.dataset_key,sequence,module)
                try:
                    with (nullcontext() if physical else GPU_GATE.hold("unidepth_photo")):
                        subprocess.run(command,check=True,timeout=600,cwd=Path(__file__).resolve().parents[1])
                except (subprocess.SubprocessError, OSError) as error:
                    raise VespaError(422,"NATIVE_CONVERSION_FAILED",f"{module} failed to prepare this capture.") from error
                converted = work/"converted"
                meta = json.loads((work/"source.json").read_text())
                scoped = copy.copy(service)
                scoped.data_root, scoped.version = converted,"v1.0-trainval"
                conversion_seconds = time.monotonic()-started
                result = scoped.generate(AutoLabelRequest(scene_name="scene-0001",class_mode=8))
                if result.meta.get("use_lidar") is not physical:
                    raise ValueError("VESPA sensor mode does not match the source")
                def table(t):
                    return json.loads((converted/scoped.version/(t+".json")).read_text())
                poses = {x["token"]:x for x in table("ego_pose")}
                sensors = {x["token"]:x["channel"] for x in table("sensor")}
                cal = {x["token"]:x for x in table("calibrated_sensor")}
                samples = {}
                report = service.output_root / str(result.run_id) / "parking-axis.json"
                parking = None
                if physical and report.is_file():
                    parking = {(r["sample_token"], r["track_id"])
                               for r in json.loads(report.read_text())["changes"] if r["track_id"] is not None}
                for row in table("sample_data"):
                    extrinsic = cal[row["calibrated_sensor_token"]]
                    if not row["is_key_frame"] or sensors[extrinsic["sensor_token"]]!="LIDAR_TOP":
                        continue
                    pose = poses[row["ego_pose_token"]]
                    world_scan = pose_matrix(pose["translation"],pose["rotation"]) @ pose_matrix(extrinsic["translation"],extrinsic["rotation"])
                    samples[meta["sources"][str(row["timestamp"])]] = {
                        "worldFromScan":world_scan.tolist(),"sampleToken":row["sample_token"],
                        "boxes":[b.model_dump(mode="json") for b in result.results[row["sample_token"]]]}
                    if parking is not None:
                        current = samples[meta["sources"][str(row["timestamp"])]]
                        current["parkingTrackIds"] = [b["track_id"] for b in current["boxes"]
                            if (row["sample_token"], b.get("track_id")) in parking]
                wall = time.monotonic()-started
                payload = {"sourceCamera":meta["sourceCamera"],"samples":samples, "scene3d":{
                    "runId":str(result.run_id),"resultChecksum":result.result_checksum,"keyframes":len(samples),
                    "sweeps":meta["sweeps"], "boxes":sum(len(s["boxes"]) for s in samples.values()),
                    "maxGapSeconds":meta["maxGapSeconds"], "poseSource":meta["pose_source"],
                    "intrinsicsSource":meta.get("intrinsicsSource","A2D2"),"depthPoints":meta.get("depthPoints"),
                    "conversionSeconds":round(conversion_seconds,3),"elapsedSeconds":round(wall,3),"fps":len(samples)/wall}}
                temp = work/"result.json"
                temp.write_text(json.dumps(payload,allow_nan=False))
                temp.replace(payload_file)
        else:
            payload=json.loads(payload_file.read_text())
    camera=payload["sourceCamera"]
    width,height=camera["Resolution"]
    sample=payload["samples"].get(request.image_path)
    labels=[]
    if sample:
        scan_world=np.linalg.inv(np.array(sample["worldFromScan"]))
        for b in sample["boxes"]:
            corners=camera_corners(b, scan_world)
            if min(corners[:,0])<=0.05:
                continue
            rect=project(corners)
            if rect:
                labels.append(dict(name=b["detection_name"],score=b["detection_score"],box=rect,worldBox=b,
                                   projectedCorners=project(corners, vertices=True),footprint=corners[[0,2,6,4],:2].tolist(),
                                   corners3d=corners.round(4).tolist()))
    response=dict(width=width,height=height,labels=labels,useLidar=physical,frameId=request.frame_id,
                  boxes3d=sample["boxes"] if sample else [],geometryVersion=2,depthSource="LiDAR" if physical else "UniDepth V2",
                  coordinateFrame="scene" if physical else "camera-local",velocityMeasured=False,
                  elapsedSeconds=round(time.monotonic()-started,3),scene3d=payload["scene3d"],isKeyframe=bool(sample))
    if sample and "parkingTrackIds" in sample:
        response["parkingTrackIds"] = sample["parkingTrackIds"]
    if physical and request.boxes_path and sample:
        boxes = (root/request.boxes_path).resolve()
        if not boxes.is_relative_to(root) or boxes.suffix!=".json" or boxes.stat().st_size>8*1024**2:
            raise ValueError("Invalid A2D2 GT document")
        truth=[]
        names={"Car":"car","Pedestrian":"pedestrian","Truck":"truck","Bus":"bus","Bicycle":"bicycle"}
        for b in json.loads(boxes.read_text()).values():
            corners=np.array(b["3d_points"],float)
            if b["class"] in names and corners.shape==(8,3) and min(corners[:,0])>0.05:
                rect=project(corners)
                if rect:
                    truth.append((names[b["class"]],rect))
        response["evaluation"]=box_metrics(truth,labels,set(names.values()))
    elif request.boxes_path and request.calibration_path and sample:
        from services.catalog_frame_metrics import kitti_center_metrics
        response["evaluation"]=kitti_center_metrics(root/request.calibration_path,root/request.boxes_path,sample["boxes"])
    log.info("[VESPA_NATIVE_SCENE] frame=%s run=%s event=completed keyframes=%s seconds=%s",request.frame_id,
             payload["scene3d"]["runId"],payload["scene3d"]["keyframes"],payload["scene3d"]["elapsedSeconds"])
    return response
