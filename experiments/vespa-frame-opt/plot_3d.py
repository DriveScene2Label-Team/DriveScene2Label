"""Plot measured 3D replay stages and oriented box footprints in WORLD XY."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Polygon
from matplotlib.ticker import ScalarFormatter


STAGES = {
    "remove_ground": "LiDAR ground removal",
    "generate_segmentation_masks": "SAM, mask refinement and NMS",
    "reproject_lidar_to_segmentation": "LiDAR reprojection",
    "denoise_object_clusters": "Cluster denoising",
    "appearance_embed_mask_based": "DINOv2 appearance embeddings",
    "merge_multicamera_objects": "Multi-camera merge",
    "estimate_velocity_by_appearance_tracking": "Velocity stage (one frame)",
    "estimate_yaw_from_tracking_and_shape": "Yaw from shape",
    "inflate_bboxes_to_common_size": "Box dimension inflation",
    "filter_objects": "Object filtering",
    "assign_pseudo_class_labels_from_sam_label": "Class assignment",
    "get_scene_pseudo_annotations_by_mapping": "Map annotations",
}
COLORS = {"car":"#4477aa", "truck":"#228833", "bus":"#aa3377", "trailer":"#66ccee",
          "construction_vehicle":"#997700", "pedestrian":"#cc3311", "motorcycle":"#ee7733",
          "bicycle":"#8855aa", "barrier":"#447755", "traffic_cone":"#bb6644"}


def save_both(fig, output, stem):
    for suffix in ("png", "svg"):
        fig.savefig(output / f"{stem}.{suffix}", dpi=160, bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)


def stages_chart(row, out, name, count):
    stages = row["stage_seconds"]
    keys = list(stages)
    fig, ax = plt.subplots(figsize=(10,6.2), layout="constrained")
    seconds = [stages[key] for key in keys]
    bars = ax.barh(range(len(keys)), seconds, color="#26758a")
    labels = [f"{duration:.3g} s" for duration in seconds]
    ax.bar_label(bars, labels=labels, padding=5, fontsize=8)
    ax.set_yticks(range(len(keys)), [STAGES.get(key, key) for key in keys], fontsize=9)
    ax.invert_yaxis()
    ax.set_xlim(0,max(max(seconds,default=0),0.1)*1.2)
    ax.grid(axis="x",alpha=.2)
    ax.set_axisbelow(True)
    ax.set_xlabel("Elapsed seconds per stage (one execution)")
    ax.set_title(f"Single-frame 3D replay  |  {row['seconds']:.2f} s measured pipeline time\n"
                 f"{name}  ·  {count} detector record(s) use this output",loc="left",fontsize=13)
    save_both(fig,out,"stage-times")


def draw_bev(boxes, out, name, sample):
    fig, ax = plt.subplots(figsize=(9,7), layout="constrained")
    counts = Counter(box["detection_name"] for box in boxes)
    for box in boxes:
        x,y,_ = box["translation"]
        w,l,_ = box["size"]
        yaw = box["yaw_rad"]
        co,si = math.cos(yaw),math.sin(yaw)
        corners = [(x+a*l*co/2-b*w*si/2,y+a*l*si/2+b*w*co/2)
                   for a,b in [(1,1),(-1,1),(-1,-1),(1,-1)]]
        cls = box["detection_name"]
        color = COLORS.get(cls,"#666666")
        ax.add_patch(Polygon(corners,closed=True,facecolor=matplotlib.colors.to_rgba(color,0.14),edgecolor=color))
        ax.plot([x,x+co*l/2],[y,y+si*l/2],color=color,linewidth=.9)
    if boxes:
        ax.autoscale_view()
        ax.margins(.1)
        handles = [Line2D([],[],color=COLORS.get(cls,"#666666"),lw=2,label=f"{cls} ({n})") for cls,n in sorted(counts.items())]
        ax.legend(handles=handles,loc="upper left",bbox_to_anchor=(1.01,1),fontsize=8,frameon=False)
    else:
        ax.text(.5,.5,"No output boxes",ha="center",va="center",transform=ax.transAxes)
    ax.set_aspect("equal",adjustable="box")
    for axis in (ax.xaxis,ax.yaxis):
        formatter=ScalarFormatter(useOffset=False)
        formatter.set_scientific(False)
        axis.set_major_formatter(formatter)
    ax.set_xlabel("WORLD X (m)"); ax.set_ylabel("WORLD Y (m)")
    ax.grid(alpha=.2)
    ax.set_title(f"Output box footprints  |  {len(boxes)} boxes  |  {name}\n"
                 f"sample {sample}  ·  short lines show headings",loc="left",fontsize=11)
    save_both(fig,out,"world-boxes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary",type=Path)
    parser.add_argument("--out",type=Path,help="Defaults to graphs/ next to summary.json")
    args=parser.parse_args()
    summary=json.loads(args.summary.read_text(encoding="utf-8-sig"))
    runs=summary["runs"]
    out=args.out or args.summary.parent/"graphs"
    measured=[(name,row) for name,row in runs.items() if row["shared_with"] is None]
    for name,row in measured:
        if Path(name).name != name or name in {".",".."}:
            raise ValueError("Invalid run directory")
        run_out=out if len(measured)==1 else out/name
        run_out.mkdir(parents=True,exist_ok=True)
        boxes=json.loads((args.summary.parent/name/"boxes.json").read_text(encoding="utf-8-sig"))
        if len(boxes)!=row["box_count"]:
            raise ValueError(f"Box count mismatch for {name}")
        count=1+sum(record["shared_with"]==name for record in runs.values())
        stages_chart(row,run_out,name,count)
        draw_bev(boxes,run_out,name,summary["sample_token"])


if __name__=="__main__":
    main()