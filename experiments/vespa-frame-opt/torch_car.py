"""Measure six sequential car-prompt PyTorch forwards on the TensorRT benchmark inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import time

import trt_batch as bench


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def measure(out):
    import numpy as np
    import torch
    from transformers import AutoModelForZeroShotObjectDetection, __version__ as transformers_version

    source = bench.read(bench.ORIGINAL / "manifest.json")
    cameras = bench.read(bench.SIX / "comparison.json")["cases"]
    if len(cameras) != 6 or len({c["image_sha256"] for c in cameras}) != 6:
        raise ValueError("Expected six distinct, archived camera inputs.")
    torch.set_num_threads(1)
    torch.manual_seed(42)
    torch.cuda.manual_seed_all(42)
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = source["cudnn_tf32"]
    model = AutoModelForZeroShotObjectDetection.from_pretrained(
        source["model"], revision=source["model_commit"], local_files_only=True
    ).eval().cuda()
    if {p.dtype for p in model.parameters() if p.is_floating_point()} != {torch.float32}:
        raise ValueError("Non-FP32 model parameter.")
    input_names = source["input_names"]
    output_names = source["output_names"]
    if set(output_names) != {"logits", "pred_boxes"}:
        raise ValueError(output_names)
    groups, references = [], []
    host_outputs = []
    for i in range(6):
        arrays = bench.load_group(i, 1)
        groups.append({n:torch.from_numpy(arrays[n]) for n in input_names})
        with np.load(bench.SIX / str(i) / "reference.npz") as data:
            ref = {n:data[n] for n in output_names}
        references.append(ref)
        host_outputs.append({n:torch.empty_like(torch.from_numpy(ref[n])) for n in output_names})
    device_inputs = {n:torch.empty_like(groups[0][n], device="cuda") for n in input_names}
    stream = torch.cuda.Stream()
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=False)
    bench.save(out / "manifest.json", {
        "case":"torch_fp32_b1", "model":source["model"], "revision":source["model_commit"],
        "torch":torch.__version__, "transformers":transformers_version,
        "device":torch.cuda.get_device_name(), "image":os.environ.get("BENCH_IMAGE_ID"),
        "tf32_matmul":torch.backends.cuda.matmul.allow_tf32,
        "tf32_cudnn":torch.backends.cudnn.allow_tf32, "parameter_dtype":"float32",
        "boundary":"Six sequential car. forwards. Synchronized prepared host inputs through H2D, eager model forward and D2H.",
        "outputs":output_names, "batch":1, "warmups":1, "repeats":3,
        "torch_host_buffers":"CPU tensor views and destination arrays allocated before the timer. Blocking copies on one CUDA stream.",
        "trt_host_buffers":"TRT wraps existing input arrays and allocates host result arrays inside its timer.",
        "source_sha256":bench.digest(Path(__file__)), "trt_source_sha256":bench.digest(Path(bench.__file__)),
        "input_shapes":{n:list(t.shape) for n,t in groups[0].items()},
        "input_dtypes":{n:str(t.dtype) for n,t in groups[0].items()},
        "cameras":[{"camera":c["camera"], "image_sha256":c["image_sha256"],
                    "input_sha256":bench.digest(bench.SIX / str(i) / "inputs.npz"),
                    "reference_sha256":bench.digest(bench.SIX / str(i) / "reference.npz")}
                   for i,c in enumerate(cameras)],
    })
    warm_hash = None
    with torch.no_grad(), (out / "torch_runs.jsonl").open("x") as events:
        for rep in range(4):
            torch.cuda.synchronize()
            torch.cuda.reset_peak_memory_stats()
            start = time.perf_counter()
            with torch.cuda.stream(stream):
                for group, destinations in zip(groups, host_outputs):
                    for n in input_names:
                        device_inputs[n].copy_(group[n])
                    pred = model(**device_inputs, return_dict=True)
                    for n in output_names:
                        destinations[n].copy_(getattr(pred,n))
                    del pred
            torch.cuda.synchronize()
            seconds = time.perf_counter() - start
            peaks = (torch.cuda.max_memory_allocated()/2**20, torch.cuda.max_memory_reserved()/2**20)
            outputs = [{n:t.numpy() for n,t in group.items()} for group in host_outputs]
            hashes = {n:[hashlib.sha256(g[n].tobytes()).hexdigest() for g in outputs] for n in output_names}
            counts = sum(int(np.count_nonzero(g["logits"].max(-1)>np.log(.3/.7))) for g in outputs)
            event = {"case":"torch_fp32_b1", "repeat":rep, "seconds":seconds,
                     "peak_allocated_mib":peaks[0], "peak_reserved_mib":peaks[1],
                     "box_count":counts, "raw_sha256":hashes}
            if rep:
                event["same_raw_as_warmup"] = hashes == warm_hash
                events.write(json.dumps(event) + "\n")
                events.flush()
                print(f"Six-camera repeat {rep}: {seconds:.6f} seconds, {counts} boxes", flush=True)
                if hashes != warm_hash:
                    for i,g in enumerate(outputs):
                        np.savez_compressed(raw / f"repeat{rep}-camera{i}.npz", **g)
                continue

            warm_hash = hashes
            bench.save(out / "warmup.json", event)
            rows = []
            for i,(ref,g,camera) in enumerate(zip(references,outputs,cameras)):
                np.savez_compressed(raw / f"camera{i}.npz", **g)
                score = bench.compare(ref,g)
                exact = {n:np.array_equal(ref[n],g[n]) for n in output_names}
                rows.append({"camera":camera["camera"], "image_sha256":camera["image_sha256"],
                             "pytorch":score, "elementwise_equal":exact})
            bench.save(out / "camera_quality.json", rows)
            scores = [r["pytorch"] for r in rows]
            quality = {k:sum(q[k] for q in scores) for k in ("matched","missing","extra")}
            quality.update(
                min_iou=min((v for q in scores for v in q["ious"]), default=None),
                max_score_delta=max((v for q in scores for v in q["score_deltas"]), default=None),
                raw_parity=all(q["raw_parity"]["passed"] for q in scores),
                elementwise_equal={n:all(r["elementwise_equal"][n] for r in rows) for n in output_names},
            )
            bench.save(out / "quality.json", quality)
            print(f"Warmup {seconds:.6f} seconds. Archive comparison {quality}", flush=True)


def summarize(out, trt):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = read_rows(out / "torch_runs.jsonl")
    manifest = bench.read(out / "manifest.json")
    quality = {"torch_fp32_b1":bench.read(out / "quality.json")}
    names = ["torch_fp32_b1"]
    fingerprints = {(c["camera"],c["image_sha256"]) for c in manifest["cameras"]}
    trt_manifest = bench.read(trt / "manifest.json")
    if trt_manifest["model_revision"] != manifest["revision"] or trt_manifest["image"] != manifest["image"]:
        raise ValueError("PyTorch and TensorRT revisions or container images differ.")
    for b in bench.CASES:
        d = trt / f"b{b}"
        name = f"trt_b{b}"
        case_rows = read_rows(d / "runs.jsonl")
        if any(r["case"] != name for r in case_rows):
            raise ValueError(name)
        source = bench.read(d / "camera_quality.json")
        if {(c["camera"],c["image_sha256"]) for c in source} != fingerprints or len(source)!=6:
            raise ValueError("Different camera set.")
        rows.extend(case_rows)
        quality[name] = bench.read(d / "quality.json")
        names.append(name)
    case_stats = {}
    for name in names:
        case_rows = [row for row in rows if row["case"] == name]
        if [r["repeat"] for r in case_rows] != [1,2,3]:
            raise ValueError(f"Unexpected repeats: {name}")
        times = [r["seconds"] for r in case_rows]
        if not all(v > 0 for v in times):
            raise ValueError(f"Unexpected elapsed time: {name}")
        case_stats[name] = dict(seconds=times, median_seconds=statistics.median(times),
            mean_seconds=statistics.mean(times), stable_across_all_three=all(r["same_raw_as_warmup"] for r in case_rows),
            boxes=[r["box_count"] for r in case_rows], quality_vs_archived_torch=quality[name])
    baseline = case_stats[names[0]]["median_seconds"]
    for case in case_stats.values():
        case["speedup_vs_torch_median"] = baseline / case["median_seconds"]
        case["percent_less_time_vs_torch_median"] = 100 * (1 - case["median_seconds"] / baseline)
    (out / "runs.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    bench.save(out / "summary.json", {
        "workload":"One scene-0061 frame, six identical prepared camera inputs per run, car. prompt, synchronized H2D + forward + D2H.",
        "repeats":3, "warmups":1, "model_revision":manifest["revision"], "image":manifest["image"],
        "hardware":manifest["device"], "cases":case_stats,
        "timing":"Host wall clock for six cameras. Host tensor wrappers and output buffers were prepared outside the PyTorch timer. TensorRT creates host wrappers and result arrays inside its timer.",
        "precision":"FP32 eager parameters and FP32 TensorRT image and output bindings. See each engine build for TF32 settings.",
        "exclusions":["model and engine loading","image reading and preprocessing","final box postprocessing","LiDAR","3D VESPA stages"],
        "ordering":"Each implementation ran 1 warmup then 3 repeats consecutively in its own GPU process. Cases were not interleaved.",
    })
    labels = ["PyTorch FP32 B1", "TensorRT B1", "TensorRT B2", "TensorRT B3", "TensorRT B6"]
    fig,ax = plt.subplots(figsize=(8.8,4.4),layout="constrained")
    for y,(label,name) in enumerate(zip(labels,names)):
        stats = case_stats[name]
        color = "#385775" if y==0 else "#16806b"
        med = stats["median_seconds"]
        ax.barh(y,med,height=.53,color=color,alpha=.85)
        ax.scatter(stats["seconds"],[y-.09,y,y+.09],c="#172c3c",s=18,zorder=3)
        ax.text(max(stats["seconds"])+.02*baseline,y,
                f"{med:.3f} s   {baseline/med:.2f}×", va="center",fontsize=10)
    ax.set_yticks(range(len(labels)),labels)
    ax.invert_yaxis()
    ax.set_xlim(0,1.48*max(max(s["seconds"]) for s in case_stats.values()))
    ax.set_title("Grounding DINO  |  Six cameras, one car prompt",loc="left",fontweight="bold")
    ax.set_xlabel("Six-camera wall time in seconds  ·  Bar = median, dots = 3 repeats")
    ax.spines[["top","right","left"]].set_visible(False)
    ax.grid(axis="x",alpha=.16)
    ax.set_axisbelow(True)
    plots = out / "graphs"
    plots.mkdir(exist_ok=True)
    fig.savefig(plots / "car_latency.png",dpi=180)
    fig.savefig(plots / "car_latency.svg")
    plt.close(fig)
    for name,stats in case_stats.items():
        print(name, stats["median_seconds"], stats["speedup_vs_torch_median"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("measure","summarize"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--trt", type=Path)
    args = parser.parse_args()
    if args.mode == "measure":
        measure(args.out)
    elif args.trt is None:
        parser.error("summarize requires --trt")
    else:
        summarize(args.out,args.trt)
