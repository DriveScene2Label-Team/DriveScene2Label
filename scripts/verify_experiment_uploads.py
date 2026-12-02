"""Upload the recorded experiment inputs to an isolated local Spring app and verify the catalog."""
import argparse
import json
import time
import urllib.request
from pathlib import Path
from zipfile import ZipFile


def run(args):
    api = f"http://127.0.0.1:{args.port}/api"
    def call(path, method="GET", body=None, binary=False):
        raw = isinstance(body, bytes)
        data = body if raw or body is None else json.dumps(body).encode()
        request = urllib.request.Request(api+path, method=method, data=data, headers={
            "Content-Type": "application/octet-stream" if raw else "application/json"})
        with urllib.request.urlopen(request, timeout=180) as response:
            value = response.read()
            return value if binary else json.loads(value or b"null")

    inventory = [json.loads(line) for line in args.inventory.read_text(encoding="utf-8").splitlines()]
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open("a", encoding="utf-8") as log:
        def record(**data):
            print(json.dumps({"scope":"local_spring","time_utc":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),**data}),file=log,flush=True)
            print(data["archive"],data["event"],flush=True)
        for row in inventory:
            name = row["archive"]
            path, = args.directory.rglob(name)
            if path.stat().st_size != row["size_bytes"]:
                raise ValueError(f"Size changed: {name}")
            try:
                existing = next((d for d in call("/datasets/library") if d["name"]==name and d["sizeBytes"]==row["size_bytes"]), None)
                if existing:
                    did = existing["id"]
                else:
                    started = time.monotonic()
                    session = call("/dataset-uploads/sessions","POST",{"filename":name,"sizeBytes":path.stat().st_size})
                    route = "/dataset-uploads/sessions/"+session["id"]
                    record(archive=name,event="transfer_started",size_bytes=path.stat().st_size)
                    with path.open("rb") as source:
                        offset = 0
                        while chunk := source.read(session["chunkBytes"]):
                            call(route+"/parts?offset="+str(offset),"POST",chunk)
                            offset += len(chunk)
                    record(archive=name,event="transfer_finished",received_bytes=offset,wall_seconds=round(time.monotonic()-started,3))
                    started = time.monotonic()
                    session = call(route+"/complete","POST")
                    while session["status"] in ("PROCESSING","QUEUED") and time.monotonic()-started<3600:
                        time.sleep(.5 if path.suffix==".zip" else 3)
                        session=call(route)
                    if session["status"]!="COMPLETED":
                        raise RuntimeError(str(session.get("errorMessage") or session["status"]))
                    did=session["datasetId"]
                    record(archive=name,event="registered",dataset_id=did,wall_seconds=round(time.monotonic()-started,3))
                entry=next(d for d in call("/datasets/library") if d["id"]==did)
                index=call(f"/datasets/{did}/search-index")
                if index["totalImages"]!=row["source_camera_images_for_clip"]:
                    raise ValueError(f"Unexpected index size {index}")
                if path.suffix==".zip":
                    route=f"/datasets/{did}/camera-frames"
                    frames=call(route)
                    frame=frames[0]
                    with ZipFile(path) as archive:
                        if call(f"{route}/{frame['id']}/image",binary=True)!=archive.read(frame["imagePath"]):
                            raise ValueError("Image bytes differ")
                        if row["source_lidar_frames"] and call(f"{route}/{frame['id']}/lidar",binary=True)!=archive.read(frame["imagePath"].replace("/camera/","/lidar/").replace("_camera_","_lidar_")[:-4]+".npz"):
                            raise ValueError("LiDAR bytes differ")
                    if bool(frame["hasMask"] or frame["hasBoxes"]) != bool(row["source_label_count"]):
                        raise ValueError("GT availability differs")
                else:
                    scenes=call(f"/datasets/{did}/scenes")
                    target, = (s for s in scenes if s["name"]=="scene-0061")
                    record(archive=name,event="label_target_verified",scene_id=target["id"],scene_name=target["name"])
                record(archive=name,event="verified",dataset_id=did,frames=entry["frameCount"],files=entry["fileCount"],
                       sensor=entry["sensorKind"],labels=entry["hasLabels"],index_status=index["status"],
                       indexed=index["indexedImages"],index_target=index["totalImages"])
            except Exception as exc:
                record(archive=name,event="failed",error=str(exc))
                raise


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory",type=Path)
    p.add_argument("inventory",type=Path)
    p.add_argument("log",type=Path)
    p.add_argument("--port",type=int,default=18465)
    run(p.parse_args())
