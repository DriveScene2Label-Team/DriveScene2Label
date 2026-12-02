"""Join measured upload, index and successful label events for the Seoul experiment."""
from datetime import datetime
import json
from pathlib import Path
import re
import sys


def rows(directory, name):
    return [json.loads(line) for line in (directory / name).read_text(encoding="utf-8").splitlines() if line]


def fields(text):
    return dict(re.findall(r"(\w+)=([^\s]+)", text))


def summarize(directory):
    sessions = [r for r in rows(directory, "seoul-production-upload.jsonl") if "[UPLOAD_CLIENT]" in r["message"]]
    clips = {r["dataset_id"]: fields(r["message"]) for r in rows(directory, "seoul-production-clip.jsonl")
             if "event=completed" in r["message"]}
    browser_events = rows(directory, "seoul-browser.jsonl")
    archives = {r["dataset_id"]: r for r in browser_events if r["event"] == "upload_verified_in_browser"}
    scene_pages = {r["dataset_id"]: r["scene_url"] for r in browser_events if "scene_url" in r}
    source = {r["file"]: r["source"] for r in rows(directory, "native-source-gt.jsonl")}
    source["v1.0-mini.tgz"] = "https://motional-nuscenes.s3.amazonaws.com/public/v1.0/v1.0-mini.tgz"
    camera_times = {r["frame_id"]: r for r in rows(directory, "seoul-frame-models.jsonl")}
    frames, queued, started, completed = {}, {}, {}, {}
    scenes = {}
    for e in rows(directory, "seoul-label-events.jsonl"):
        line = e["message"]
        if e["service"] != "app":
            continue
        f = fields(line)
        if line.startswith("[VESPA]") and f.get("job", "").isdigit():
            job = scenes.setdefault(int(f["job"]), {})
            if line.endswith(" accepted"):
                job["queued"] = e["at"]
            elif line.endswith(" started"):
                job["started"] = e["at"]
                job["scene"] = f["scene"]
            elif " completed boxes=" in line:
                job["finished"] = e["at"]
                job["stored_boxes"] = int(f["boxes"])
        if not line.startswith("[VESPA_FRAME]"):
            continue
        frame = int(f["frame"])
        when = datetime.fromisoformat(e["at"])
        if f["event"] == "queued":
            frames[int(f["dataset"])] = frame
            queued[frame] = when
        elif f["event"] == "started":
            started[frame] = when
        elif f["event"] == "completed":
            timing, scene, gt = re.fullmatch(r"(.+) scene=(.+) gt_metrics=(.+)", line).groups()
            scene_data = json.loads(scene)
            completion = dict(at=e["at"], frame_id=frame, attempt=f["attempt"],
                              selected_frame_labels=int(f["labels"]), worker_seconds=int(f["worker_ms"])/1000,
                              queue_seconds=(started[frame]-queued[frame]).total_seconds(),
                              elapsed_seconds=float(fields(timing)["model_seconds"]))
            count = scene_data["keyframes"] if scene_data else 1
            completion["output_frames_per_second"] = count/completion["elapsed_seconds"]
            if scene_data:
                completion["scene"] = scene_data
            if frame in camera_times:
                for k in ("modelLoadSeconds", "inferenceSeconds"):
                    completion[k] = camera_times[frame][k]
            metrics = json.loads(gt)
            if metrics is not None:
                completion["gt_comparison"] = metrics
            completed[frame] = completion
    for submission in sorted(sessions, key=lambda e: e["dataset_id"]):
        d = submission["dataset_id"]
        archive = archives[d]["archive"]
        client = fields(submission["message"])
        result = dict(dataset_id=d, archive=archive, source_url=source[archive],
                      site_path=archives[d]["url"], bytes=archives[d]["source_bytes"],
                      upload_seconds={k: int(client[k+"_ms"])/1000 for k in ("transfer", "processing", "total")},
                      clip_images=int(clips[d]["images"]), clip_seconds=int(clips[d]["wall_ms"])/1000)
        if archive == "v1.0-mini.tgz":
            evaluation = json.loads((directory/"seoul-public-scene-0061-gt.json").read_text())
            (job_id, job), = [(k, v) for k, v in scenes.items() if v.get("scene") == evaluation["scene"]]
            if job["stored_boxes"] != evaluation["predictions_total"]:
                raise ValueError("Saved and evaluated nuScenes box counts differ")
            accepted, start, end = [datetime.fromisoformat(job[k]) for k in ("queued", "started", "finished")]
            result["label"] = {**evaluation, **job, "job_id": job_id,
                               "queue_seconds": (start-accepted).total_seconds(),
                               "worker_seconds": (end-start).total_seconds()}
            result["site_path"] = scene_pages[d] + "&job=" + str(job_id)
        else:
            result["label"] = completed[frames[d]]
        yield result


if __name__ == "__main__":
    for record in summarize(Path(sys.argv[1])):
        print(json.dumps(record, ensure_ascii=False, allow_nan=False))
