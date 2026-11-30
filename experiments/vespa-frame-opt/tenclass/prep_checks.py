"""Run an independent downstream replay, live runner and GT evaluation for each selected input path."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

HERE=Path(__file__).resolve().parent
ROOT=Path("/out/prep-offload")


def execute(label,script,*args):
    logs=ROOT/"validation"
    logs.mkdir(parents=True,exist_ok=True)
    logfile=logs/f"{label}-{time.time_ns()}.log"
    print("Running",label,flush=True)
    with logfile.open("w") as log:
        subprocess.run([sys.executable,"-u",str(HERE/script),*args],stdout=log,stderr=subprocess.STDOUT,check=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("cases",nargs="+",choices=["reference","mask","dali","triton"])
    args=p.parse_args()
    for case in args.cases:
        if not (ROOT/"downstream"/case/"index.json").exists():
            execute("replay-"+case,"downstream.py","--root",str(ROOT),"--meta","/old/vision-final","--case",case)
        report=ROOT/"integrated"/case/"summary.json"
        if report.is_file() and json.loads(report.read_text())["verified"]: continue
        if case=="triton": execute("live-"+case,"prep_server.py","live")
        else: execute("live-"+case,"prep_offload.py","live",case)
    execute("ground-truth","gt_frame.py","--root",str(ROOT),"--out",str(ROOT/"gt"),"--cases",*args.cases)
