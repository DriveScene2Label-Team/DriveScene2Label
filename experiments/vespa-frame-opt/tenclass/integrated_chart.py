"""Plot the measured live runner wall time and engine storage for the four real cases."""
import argparse
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("cases", nargs=4)
    args = parser.parse_args()
    root = args.root
    result = {}
    winners = read(root / "analysis/summary.json")["cases"]
    fastest_fp32 = min(args.cases[1:3], key=lambda k:winners[k]["detector_median_seconds"])
    mixed_family = "split" if fastest_fp32 == args.cases[2] else "full"
    for i, case in enumerate(args.cases):
        actual = read(root / "integrated" / case / "summary.json")
        if not actual["verified_2d"] or not actual["verified_3d"]:
            raise ValueError(f"Live output did not verify: {case}")
        storage = None
        if i == 1:
            storage = sum(read(root / case / f"len{length}/build.json")["engine_bytes"] for length in (4,5,7))
        elif i == 2:
            storage = sum(read(root / "split-build" / f"build-{part}-fp32.json")["bytes"]
                          for part in ("prefix","len4","len5","len7"))
        elif i == 3:
            parts = ["len4","len5","len7"]
            if mixed_family == "split":
                parts.insert(0,"prefix")
            storage = sum(read(root / "precision" / mixed_family / part / "engine.json")["size_bytes"]
                          for part in parts)
        result[case] = {"integrated_seconds":actual["seconds"],
                        "box_count":actual["box_count"], "engine_bytes":storage}
    (root / "analysis/live-summary.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    names=["Current backbone · FP32","TRT B6 · FP32","TRT B6 + shared features · FP32",
           ("TRT B6 + shared · mixed FP16" if mixed_family=="split" else "TRT B6 · mixed FP16")]
    fig, axes = plt.subplots(1,2,figsize=(10.8,3.4),layout="constrained",gridspec_kw={"width_ratios":[1.15,1]})
    values=[v["integrated_seconds"] for v in result.values()]
    def bars(ax, rows, vals, color, unit):
        ax.barh(range(len(rows)),vals,color=color,height=.55)
        for i, value in enumerate(vals):
            ax.text(value + max(vals)*.02, i, f"{value:.2f} {unit}",va="center")
        ax.set_yticks(range(len(rows)),rows)
        ax.invert_yaxis()
        ax.set_xlim(0,1.34*max(vals))
        ax.spines[["top","right","left"]].set_visible(False)
        ax.tick_params(axis="y",length=0)
    det = [winners[c]["detector_median_seconds"] for c in args.cases]
    ax = axes[0]
    for offset,series,color,label in [(-.18,det,"#27727d","2D detector · median of 3"),
                                      (.18,values,"#798dac","Live runner to 3D · one run")]:
        y = [i+offset for i in range(len(names))]
        ax.barh(y,series,height=.31,color=color,label=label)
        for ypos,val in zip(y,series):
            ax.text(val+.015*max(values),ypos,f"{val:.2f}",va="center",fontsize=8)
    ax.set_yticks(range(len(names)),names)
    ax.set_xlim(0,max(values)*1.22)
    ax.invert_yaxis()
    ax.spines[["top","right","left"]].set_visible(False)
    ax.tick_params(axis="y",length=0)
    ax.set(xlabel="Wall time (seconds)",title="Six-camera detection and live 3D output")
    ax.legend(loc="upper center",bbox_to_anchor=(.5,-.23),frameon=False,fontsize=8,ncol=2)
    bars(axes[1],["B6","B6 + shared","Mixed FP16"],
         [v["engine_bytes"]/2**30 for v in list(result.values())[1:]],"#875a38","GiB")
    axes[1].set(xlabel="Serialized engine storage (GiB)",title="Sum of required TensorRT engines")
    fig.suptitle("scene-0061  /  6 cameras × 10 classes  /  one LiDAR sweep")
    for ext in ("png","svg"):
        fig.savefig(root/"analysis/graphs"/("live-runner."+ext),dpi=145,bbox_inches="tight")
    plt.close(fig)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
