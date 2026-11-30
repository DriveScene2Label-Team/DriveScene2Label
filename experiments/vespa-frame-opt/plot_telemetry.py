"""Plot the saved GPU time series without mixing different experiment durations."""
import argparse
import csv
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv",type=Path)
    p.add_argument("output",type=Path)
    args=p.parse_args()
    with args.csv.open(encoding="utf-8-sig",newline="") as stream:
        rows=[r for r in csv.DictReader(stream) if not r["error"] and r["gpu"]=="0"]
    if not rows:
        raise ValueError("No telemetry for GPU 0")
    start=datetime.fromisoformat(rows[0]["utc"])
    times=[(datetime.fromisoformat(row["utc"])-start).total_seconds() for row in rows]
    series=[("used_mib","GPU memory (MiB)","#175c73"),("utilization_pct","GPU utilization (%)","#976315"),
            ("power_w","Power (W)","#a24d4c"),("temperature_c","GPU temperature (°C)","#37754a")]
    fig,axes=plt.subplots(4,1,figsize=(10,7),sharex=True,layout="constrained")
    for ax,(key,label,color) in zip(axes,series):
        data=[]
        for row in rows:
            try:
                data.append(float(row[key]))
            except ValueError:
                data.append(float("nan"))
        ax.plot(times,data,color=color,lw=1.4)
        ax.grid(axis="y",alpha=.18)
        ax.set_ylabel(label)
    axes[-1].set_xlabel("Seconds since first GPU sample")
    axes[0].set_title("Device telemetry · "+args.csv.parent.name,loc="left",weight="bold")
    args.output.parent.mkdir(parents=True,exist_ok=True)
    for suffix in (".png",".svg"):
        fig.savefig(args.output.with_suffix(suffix),dpi=155)
    plt.close(fig)
if __name__=="__main__":
    main()
