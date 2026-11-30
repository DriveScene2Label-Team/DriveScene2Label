"""Measure host process CPU time during the warm mixed-FP16 six-camera GPU detector."""
import json
import os
from pathlib import Path
from statistics import median
import time

import torch

from integrated import trt_predictor
from trt_ten import config, load_views


def cpu_capacity():
    affinity = len(os.sched_getaffinity(0))
    quota = Path("/sys/fs/cgroup/cpu.max")
    limits = quota.read_text().split() if quota.exists() else []
    cores = affinity if not limits or limits[0]=="max" else min(affinity,int(limits[0])/int(limits[1]))
    return affinity, limits, cores


def main():
    out = Path("/out")
    case = "trt-split-fp16"
    row = json.loads((out/case/"events.jsonl").read_text().splitlines()[0])
    expected = [v["boxes"] for v in row["cameras"]]
    m = config()
    cameras,_ = load_views(m)
    # SplitRuntime writes a startup inventory. Keep this new probe's telemetry
    # separate from the sealed optimization results.
    import trt_split
    trt_split.AUDIT = out/"gt-preprocess"/"detector-runtime"
    runtime,infer = trt_predictor(case,m)
    assert infer(cameras)==expected
    samples = []
    affinity,limits,cores = cpu_capacity()
    for _ in range(3):
        torch.cuda.synchronize()
        start,cpu = time.perf_counter(),time.process_time()
        boxes = infer(cameras)
        torch.cuda.synchronize()
        cpu_sec,wall_sec = time.process_time()-cpu,time.perf_counter()-start
        assert boxes==expected
        samples.append({"wall_seconds":wall_sec,"cpu_seconds":cpu_sec,
                        "average_busy_cores":cpu_sec/wall_sec,
                        "process_pct_of_available_cpu":100*cpu_sec/wall_sec/cores})
    report = {"case":case,"sample":m["sample_token"],"affinity_cpus":affinity,"cgroup_limit":limits,
              "available_cpu_equivalents":cores,"repeats":samples,
              "median":{k:median(s[k] for s in samples) for k in samples[0]},
              "scope":"Process CPU, all threads, predecoded BGR input through 2D boxes. One warmup; initialization, JPEG decode and downstream excluded. CPU occupancy includes driver waits that consume CPU time.",
              "all_repeats_exact_against_saved_2d":True}
    (out/"gt-preprocess/detector-cpu.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report))


if __name__=="__main__":
    main()
