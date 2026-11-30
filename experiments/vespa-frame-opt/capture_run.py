"""Run a local benchmark command and retain stdout, stderr and GPU telemetry."""
import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

def now():
    return datetime.now(timezone.utc).isoformat()

def sample_gpu(path, stop):
    fields = ["index", "utilization.gpu", "memory.used", "temperature.gpu", "power.draw"]
    command = ["nvidia-smi", "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"]
    with path.open("x", newline="", encoding="utf-8") as stream:
        out = csv.writer(stream)
        out.writerow(["utc", "gpu", "utilization_pct", "used_mib", "temperature_c", "power_w", "error"])
        while not stop.is_set():
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
                for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
                    out.writerow([now(), *row, ""])
            except (OSError, subprocess.SubprocessError) as exc:
                out.writerow([now(), "", "", "", "", "", str(exc)])
            stream.flush()
            stop.wait(2)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args=parser.parse_args()
    cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not cmd:
        parser.error("supply a command after --")
    path = args.dest
    path.mkdir(parents=True, exist_ok=False)
    invocation = {"started_utc":now(), "command":cmd, "cwd":str(Path.cwd())}
    def save():
        (path/"invocation.json").write_text(json.dumps(invocation,ensure_ascii=False,indent=2),encoding="utf-8")
    save()
    stop = threading.Event()
    sampler = threading.Thread(target=sample_gpu, args=(path/"gpu.csv", stop))
    sampler.start()
    start=time.perf_counter()
    try:
        with (path/"stdout.log").open("xb") as out, (path/"stderr.log").open("xb") as err:
            invocation["returncode"] = subprocess.run(cmd, stdout=out, stderr=err).returncode
    except BaseException as exc:
        invocation["error"]=repr(exc)
        raise
    finally:
        stop.set()
        sampler.join()
        invocation.update(finished_utc=now(),wall_seconds=time.perf_counter()-start)
        save()
    return invocation["returncode"]

if __name__=="__main__":
    sys.exit(main())
