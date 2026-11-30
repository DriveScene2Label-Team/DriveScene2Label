"""Run an offline VESPA frame or scene benchmark with logs and GPU samples."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

BENCH = Path(__file__).resolve().parents[1]
PROJECT = BENCH.parents[1] / "ai-server"
OLD = BENCH / "results/scene-0061-frame0-20261130-192805"
OUTPUT = BENCH / "results/tenclass-20261130-220557"
IMAGE = json.loads((OLD / "dino-final-execution/invocation.json").read_text(encoding="utf-8"))["command"]
IMAGE = IMAGE[IMAGE.index("--entrypoint") + 2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--image", default=IMAGE, help="Local VESPA image (defaults to the recorded benchmark image)")
    parser.add_argument("label")
    parser.add_argument("script", help="Absolute container path, usually /bench/tenclass/...")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = ["docker", "run", "--rm", "--name", "vespa-10c-" + args.label, "--pull", "never",
           "--network", "none", "--shm-size", "1g"]
    if not args.cpu:
        cmd.extend(["--gpus", "all"])
    for source, dest, mode in [(BENCH, "/bench", "readonly"), (OLD, "/old", "readonly"),
                               (PROJECT, "/project", "readonly"), (OUTPUT, "/out", "")]:
        suffix = "," + mode if mode else ""
        cmd.extend(["--mount", f"type=bind,src={source},dst={dest}{suffix}"])
    for volume, dest, mode in [("vespa_tenclass_1130", "/scratch", ""),
                               ("drivescene-hybrid_vespa_results", "/archive", ",readonly"),
                               ("demo_model_cache", "/models", ",readonly"),
                               ("drivescene-hybrid_uploaded_datasets", "/uploads", ",readonly")]:
        cmd.extend(["--mount", f"type=volume,src={volume},dst={dest}{mode}"])
    for item in ("PYTHONPATH=/archive/experiments/20261117T181902Z-runtime/dependencies",
                 "HF_HOME=/models/huggingface", "HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1",
                 "TORCH_HOME=/models/torch", "PYTHONDONTWRITEBYTECODE=1", "PYTHONUNBUFFERED=1",
                 "PYTHONHASHSEED=42", "OMP_NUM_THREADS=1", "MKL_NUM_THREADS=1",
                 "OPENBLAS_NUM_THREADS=1", "BENCH_IMAGE_ID="+args.image):
        cmd.extend(["-e", item])
    cmd.extend(["--entrypoint", "/opt/vespa-env/bin/python", args.image, "-u", args.script, *args.args])
    OUTPUT.mkdir(parents=True, exist_ok=True)
    return subprocess.call([sys.executable, "-B", str(BENCH / "capture_run.py"),
                            "--dest", str(OUTPUT / ("execution-" + args.label)), "--", *cmd])


if __name__ == "__main__":
    sys.exit(main())
