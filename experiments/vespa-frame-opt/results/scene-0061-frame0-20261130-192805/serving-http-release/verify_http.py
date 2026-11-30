"""Check a real loopback POST /auto-label with one nuScenes keyframe and an isolated output directory."""
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import traceback
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SAMPLE = "ca9a282c9e77460f8360f564131a8af5"
SCENE = "scene-0061"
ROOT = Path("/evidence")
OUT = Path("/out")
SERVER = Path("/app/ai-server")


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def make_fixture(tmp, manifest):
    import yaml

    root = Path(manifest["dataset"])
    fixture = tmp / "nuscenes"
    version = "v1.0-mini"
    meta = fixture / version
    meta.mkdir(parents=True)
    orig = root / version
    scene, = [r for r in read(orig/"scene.json") if r["name"] == SCENE]
    sample, = [r for r in read(orig/"sample.json") if r["token"] == SAMPLE]
    assert scene["first_sample_token"] == SAMPLE and sample["scene_token"] == scene["token"]
    sensors = {s["token"]:s for s in manifest["sensors"]}
    assert len(sensors) == 7 and len([s for s in sensors.values() if s["channel"].startswith("CAM_")]) == 6
    scans = [r for r in read(orig/"sample_data.json") if r["token"] in sensors]
    assert len(scans)==7 and all(r["sample_token"]==SAMPLE and r["is_key_frame"] for r in scans)
    for row in scans:
        sensor = sensors[row["token"]]
        assert row["filename"] == sensor["file"]
        src = root / row["filename"]
        assert hashlib.sha256(src.read_bytes()).hexdigest() == sensor["sha256"]
        dest = fixture / row["filename"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.symlink_to(src)
    # nuScenes builds its reverse index on construction. Retain only references for this one sample.
    anns = [dict(r,prev="",next="") for r in read(orig/"sample_annotation.json") if r["sample_token"]==SAMPLE]
    ann_by_instance = {a["instance_token"]:a["token"] for a in anns}
    instances = [dict(i,nbr_annotations=1,first_annotation_token=ann_by_instance[i["token"]],
                      last_annotation_token=ann_by_instance[i["token"]])
                 for i in read(orig/"instance.json") if i["token"] in ann_by_instance]
    changed = {"scene":[dict(scene,nbr_samples=1,last_sample_token=SAMPLE)], "sample":[dict(sample,prev="",next="")],
        "sample_data":[dict(r,prev="",next="") for r in scans], "sample_annotation":anns, "instance":instances}
    for table in orig.glob("*.json"):
        if table.stem in changed:
            save(meta/table.name,changed[table.stem])
        else:
            (meta/table.name).symlink_to(table)
    (fixture/"maps").symlink_to(root/"maps",target_is_directory=True)
    repo = tmp/"vespa"
    repo.mkdir()
    src_repo = Path("/opt/vespa")
    for item in src_repo.iterdir():
        if item.name != "configs":
            (repo/item.name).symlink_to(item, target_is_directory=item.is_dir())
    (repo/"configs/vlm").mkdir(parents=True)
    original = src_repo/"configs/vlm/p_final.yaml"
    config = yaml.safe_load(original.read_text())
    assert hashlib.sha256(original.read_bytes()).hexdigest() == manifest["config_sha256"]
    config["remove_ground"]["acc_M"] = 0
    (repo/"configs/vlm/p_final.yaml").write_text(yaml.safe_dump(config))
    interpreter = tmp / "traced_vespa_python"
    interpreter.write_text('#!/bin/sh\nexec /opt/vespa-env/bin/python "$@" --experiment-seed 42 --detector-trace\n')
    interpreter.chmod(0o755)
    return fixture,repo,interpreter


def run(tmp):
    from fastapi import FastAPI
    import uvicorn

    sys.path.insert(0,str(SERVER))
    from main import app
    from services.vespa_service import VespaService
    assert isinstance(app,FastAPI)
    vision = ROOT/"vision-final"
    manifest = read(vision/"manifest.json")
    fixture,repo,interpreter = make_fixture(tmp,manifest)
    os.environ.update(VESPA_DATA_ROOT=str(fixture),VESPA_DATASET_VERSION="v1.0-mini",VESPA_ROOT=str(repo),
                      VESPA_PYTHON=str(interpreter),VESPA_OUTPUT_ROOT=str(OUT/"runs"),VESPA_EXECUTOR="local",
                      VESPA_RESIDENT_ENABLED="false",VESPA_RIGID_ENABLED="true")
    if "VESPA_GROUNDING_PREPROCESS" in os.environ:
        raise ValueError("Unexpected override of runner default.")
    service = VespaService()
    assert service.configured() and service._targets(SCENE)=={SAMPLE}
    app.state.vespa_service = service
    request = {"scene_name":SCENE,"class_mode":8,"job_id":6130,"execution_token":"3ef1191e-b489-47df-8c47-bce34bb3f549"}
    save(OUT/"request.json",request)
    server = uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=0,lifespan="off",log_level="info"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
        thread = threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(400):
                if server.started:
                    break
                if not thread.is_alive():
                    raise RuntimeError("Uvicorn exited during startup.")
                time.sleep(.025)
            else:
                raise TimeoutError("Uvicorn did not start.")
            t = time.perf_counter()
            try:
                with urlopen(Request(f"http://127.0.0.1:{port}/auto-label",data=json.dumps(request).encode(),
                                  headers={"Content-Type":"application/json"}), timeout=180) as resp:
                    status, body = resp.status,json.load(resp)
            except HTTPError as e:
                status,body=e.code,json.load(e)
            elapsed = time.perf_counter()-t
            save(OUT/"response.json",body)
            save(OUT/"http.json",{"status":status,"elapsed_seconds":elapsed})
            if status != 200:
                raise ValueError(f"HTTP {status}: {body}")
        finally:
            server.should_exit = True
            thread.join(10)
            close = getattr(service, 'close', None)
            if close is not None:
                close()
    assert body["job_id"]==request["job_id"] and body["execution_token"]==request["execution_token"]
    assert set(body["results"])=={SAMPLE} and body["mapping_name"]=="8class"
    actual=body["results"][SAMPLE]
    expected=read(ROOT/"replay-3d/preprocess_reuse-1/boxes.json")
    canon=lambda row:{k:v for k,v in row.items() if k not in ("yaw_rad","track_id")}
    ref3d=[canon(b) for b in expected]
    local=(OUT/"runs"/body["artifact_path"]).resolve()
    assert local.is_relative_to((OUT/"runs").resolve())
    raw3d = read(local)
    checksum=hashlib.sha256(json.dumps(raw3d,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    assert body["result_checksum"]==checksum and raw3d["results"][SAMPLE]==actual
    run_dir=OUT/"runs"/body["run_id"]
    trace=[json.loads(l) for l in (run_dir/"detector-results.jsonl").read_text().splitlines()]
    existing=[json.loads(l) for l in (ROOT/"serving-runner/detector-results.jsonl").read_text().splitlines()]
    by_hash={r["image_sha256"]:r for r in existing}
    events=[json.loads(l) for l in (vision/"events.jsonl").read_text().splitlines()]
    base,=[r for r in events if r["case"]=="preprocess_reuse" and r["repeat"]==1]
    import cv2
    by_camera={hashlib.sha256(cv2.imread(str(fixture/s["file"])).tobytes()).hexdigest():s["channel"]
               for s in manifest["sensors"] if s["channel"].startswith("CAM_")}
    cams = [s["channel"] for s in manifest["sensors"] if s["channel"].startswith("CAM_")]
    expected2d={cams[c["camera_index"]]:c["boxes"] for c in base["cameras"]}
    assert len(trace)==len(existing)==len(by_hash)==len(by_camera)==6 and {r["image_sha256"] for r in trace}==set(by_camera)
    raw_matches={by_camera[r["image_sha256"]]:r["boxes"]==expected2d[by_camera[r["image_sha256"]]]
                 and r["mode"]=="backbone" and r["classes"]==manifest["classes"]
                 and r["threshold"]==manifest["threshold"] for r in trace}
    passed=all(raw_matches.values()) and [canon(b) for b in actual]==ref3d
    summary={"passed":passed,"status":status,"seconds":elapsed,"job_id":request["job_id"],"scene":SCENE,"sample":SAMPLE,
             "sensor_sha256_verified":7,"boxes_2d":sum(len(r["boxes"]) for r in trace),
             "detector_equal_to_g2_by_camera":raw_matches,"boxes_3d":len(actual),
             "geometry_exact_in_order":[canon(b) for b in actual]==ref3d, "artifact_checksum_verified":True,
             "runner_mode":"backbone","http":"urllib loopback -> Uvicorn real FastAPI POST /auto-label -> VespaService.generate -> actual local subprocess runner",
             "fixture":"Single-frame nuScenes metadata; six image files and one LiDAR file linked read-only. Ground removal acc_M=0. Optional runner CLI trace and seed=42, CLIP lifespan omitted."}
    previous = read(ROOT/"serving-http/response.json")
    summary.update(
        release_base="d26c246a7e718cc17173e0e0d6696ad9a9f41e15",
        reference_checksum=previous["result_checksum"], actual_checksum=body["result_checksum"],
        checksum_equals_prior_http=previous["result_checksum"] == body["result_checksum"],
        response_boxes_including_tracks_exact=previous["results"] == body["results"],
        checkout_source_sha256={f:hashlib.sha256((SERVER/f).read_bytes()).hexdigest()
            for f in ("main.py","services/vespa_runner.py","services/vespa_service.py","services/grounding_runtime.py","services/grounding_probe.py","routers/auto_label.py")})
    save(OUT/"summary.json",summary)
    if not passed:
        raise ValueError(f"HTTP output differs from reference: {summary}")
    print(json.dumps(summary),flush=True)


if __name__=="__main__":
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp))
    except BaseException:
        save(OUT/"status.json",{"status":"failed", "error":traceback.format_exc()})
        raise
    save(OUT/"status.json",{"status":"completed"})
