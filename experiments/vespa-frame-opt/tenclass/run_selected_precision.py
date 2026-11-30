"""Select the measured FP32 winner, then build and measure only that mixed-precision candidate."""
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import time

from run_local import OUTPUT


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def wait_for_rigid():
    marker = OUTPUT / "execution-rigid-trt-split-fp32/invocation.json"
    deadline = time.monotonic() + 1200
    while time.monotonic() < deadline:
        if marker.is_file():
            try:
                done = read(marker).get("returncode")
            except (json.JSONDecodeError, OSError):
                done = None
            if done == 0:
                return
            if done is not None:
                raise RuntimeError(f"Independent split replay exited {done}")
        time.sleep(2)
    raise TimeoutError(f"Waiting for independent replay: {marker}")


def launch(label, script, *args, cpu=False):
    wrapper = [sys.executable, "-B", str(Path(__file__).with_name("run_local.py"))]
    if cpu:
        wrapper.append("--cpu")
    subprocess.run([*wrapper, label, "/bench/tenclass/"+script, *args], check=True)


def main():
    wait_for_rigid()
    timing = {}
    for case in ("trt-fp32","trt-split-fp32"):
        rows = [json.loads(line) for line in (OUTPUT/case/"events.jsonl").read_text().splitlines()]
        if sorted(r["repeat"] for r in rows) != [1,2,3] or not all(r["case"]==case for r in rows):
            raise ValueError(f"Unexpected measurement rows: {case}")
        timing[case] = median(r["seconds"] for r in rows)
    best = min(timing,key=timing.get)
    family = "split" if best=="trt-split-fp32" else "full"
    parts = (["prefix"] if family=="split" else []) + ["len4","len5","len7"]
    output = OUTPUT/"precision"
    selection = {"metric":"six-camera predecoded BGR to 10-prompt final 2D boxes, median of 3",
                 "seconds":timing,"winner":best,"family":family}
    (output/"selection.json").write_text(json.dumps(selection,indent=2)+"\n",encoding="utf-8")
    print("FP32 winner:",selection, flush=True)
    needed = [p for p in parts if not (output/family/p/"conversion.json").is_file()]
    if needed:
        launch("selected-mixed-convert","mixed_precision.py","convert",family,*needed,cpu=True)
    launch("selected-mixed-build","mixed_precision.py","build",family,*parts)
    launch("selected-mixed-measure","trt_ten.py","measure","--mode",family,"--precision","fp16")


if __name__=="__main__":
    main()
