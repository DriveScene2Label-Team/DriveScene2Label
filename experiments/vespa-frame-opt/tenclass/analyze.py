"""Analyze repeated 10-prompt detections and independently replayed rigid 3D results."""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
from statistics import median
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Polygon
import numpy as np
from scipy.optimize import linear_sum_assignment

from downstream import SAMPLE, events, input_hash, payload, read, save
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay_3d import yaw
from vision_summary import pair_boxes

MATCH_GATE_M = 2.0


def footprint(box):
    x, y = box["translation"][:2]
    width, length = box["size"][:2]
    angle = yaw(box)
    c, s = math.cos(angle), math.sin(angle)
    return [(x + u*length*c/2 - v*width*s/2, y + u*length*s/2 + v*width*c/2)
            for u,v in [(1,1),(-1,1),(-1,-1),(1,-1)]]


def cross(a, b):
    return a[0]*b[1] - a[1]*b[0]


def intersections(a, b):
    """Clip two convex, counterclockwise footprints and compute their shared area."""
    if all(a[field] == b[field] for field in ("translation", "rotation", "size")):
        return 1.0, 1.0
    subject = np.array(footprint(a))
    origin = subject[0].copy()
    subject = list(subject - origin)
    clip = np.array(footprint(b)) - origin
    for c, d in zip(clip, np.roll(clip, -1, axis=0)):
        if not subject:
            break
        output = []
        p = subject[-1]
        for q in subject:
            dp = cross(d-c, p-c)
            dq = cross(d-c, q-c)
            if (dp >= 0) != (dq >= 0):
                output.append(p + dp/(dp-dq) * (q-p))
            if dq >= 0:
                output.append(q)
            p = q
        subject = output
    area = .5*abs(sum(cross(subject[i-1], p) for i,p in enumerate(subject)))
    aa, ab = (box["size"][0]*box["size"][1] for box in (a,b))
    area = min(aa, ab, area)
    za, zb = a["translation"][2], b["translation"][2]
    ha, hb = a["size"][2], b["size"][2]
    height = max(0., min(za+ha/2, zb+hb/2) - max(za-ha/2, zb-hb/2))
    vol = area * height
    return float(area / (aa+ab-area)), float(vol / (aa*ha+ab*hb-vol))


def indexed_3d(root, name, rows):
    index_path = root / "downstream" / name / "index.json"
    if not index_path.exists():
        return {}, {}
    index = read(index_path)
    if index["sample_token"] != SAMPLE or index["case"] != name:
        raise ValueError(f"Different case/sample in {index_path}")
    executions = {}
    by_repeat = {}
    for rep, row in rows.items():
        key = input_hash(payload(row))
        if index["repeats"].get(str(rep)) != key:
            raise ValueError(f"Independent replay does not correspond to detector input {name}/{rep}")
        if key not in executions:
            path = index_path.parent / index["runs"][key]["directory"]
            detail = read(path / "summary.json")
            boxes = read(path / "boxes.json")
            if detail["input_sha256"] != key or detail["box_count"] != len(boxes):
                raise ValueError(f"Corrupt 3D execution {path}")
            executions[key] = {"timing":detail, "boxes":boxes}
        by_repeat[rep] = executions[key]["boxes"]
    return by_repeat, executions


def zero_counts():
    return {"reference":0, "candidate":0, "matched":0, "missing":0, "extra":0}


def quality2d(reference, candidate, labels=()):
    pairs = []
    counts = {label:zero_counts() for label in labels}
    for idx, (left, right) in enumerate(zip(payload(reference), payload(candidate))):
        matched = pair_boxes(left, right)
        pairs.extend(dict(p, camera_index=idx) for p in matched)
        for label in {b["label"] for b in left+right}:
            row = counts.setdefault(label, zero_counts())
            a = sum(b["label"] == label for b in left)
            b = sum(v["label"] == label for v in right)
            m = sum(p["label"] == label for p in matched)
            for k,v in zip(row,(a,b,m,a-m,b-m)):
                row[k] += v
    return {"matched":len(pairs), "missing":sum(s["missing"] for s in counts.values()),
            "extra":sum(s["extra"] for s in counts.values()), "min_iou":min((p["iou"] for p in pairs),default=None),
            "max_score_delta":max((p["score_delta"] for p in pairs),default=None),
            "exact_in_order":payload(reference) == payload(candidate), "class_counts":counts,
            "reference_classes_present":sum(v["reference"]>0 for v in counts.values()),
            "candidate_classes_present":sum(v["candidate"]>0 for v in counts.values())}


def quality3d(left, right, labels=()):
    pairs = []
    classes = list(dict.fromkeys([*labels, *sorted({b["detection_name"] for b in left+right})]))
    counts = {}
    for label in classes:
        li = [i for i,b in enumerate(left) if b["detection_name"] == label]
        ri = [i for i,b in enumerate(right) if b["detection_name"] == label]
        m = 0
        if li and ri:
            dist = np.array([[math.dist(left[i]["translation"], right[j]["translation"]) for j in ri] for i in li])
            costs = np.where(dist <= MATCH_GATE_M, dist, (min(dist.shape)+1)*(MATCH_GATE_M+1))
            for x,y in zip(*linear_sum_assignment(costs)):
                if dist[x,y] > MATCH_GATE_M:
                    continue
                i,j = li[x], ri[y]
                a,b = left[i], right[j]
                size = [abs(u-v) for u,v in zip(a["size"],b["size"])]
                bev, volume = intersections(a,b)
                pairs.append({"class":label, "reference_index":i, "candidate_index":j,
                     "reference_track":a.get("track_id"), "candidate_track":b.get("track_id"),
                     "center_xy_m":math.dist(a["translation"][:2],b["translation"][:2]), "center_xyz_m":float(dist[x,y]),
                     "width_m":size[0], "length_m":size[1], "height_m":size[2], "size_delta_m":max(size),
                     "yaw_deg":abs(math.degrees(math.remainder(yaw(a)-yaw(b),2*math.pi))), "bev_iou":bev, "iou_3d":volume})
                m += 1
        counts[label] = {"reference":len(li), "candidate":len(ri), "matched":m, "missing":len(li)-m, "extra":len(ri)-m}
    missing = sorted(set(range(len(left))) - {p["reference_index"] for p in pairs})
    extra = sorted(set(range(len(right))) - {p["candidate_index"] for p in pairs})
    stats = {"matched":len(pairs), "missing":len(missing), "extra":len(extra), "class_counts":counts,
             "reference_classes_present":sum(v["reference"]>0 for v in counts.values()),
             "candidate_classes_present":sum(v["candidate"]>0 for v in counts.values()),
             "missing_indices":missing, "extra_indices":extra, "ordered_boxes_exact":left==right,
             "matched_track_ids_equal":all(p["reference_track"]==p["candidate_track"] for p in pairs) if pairs else None}
    for operation,key in [("max","center_xy_m"),("max","center_xyz_m"),("max","size_delta_m"),("max","yaw_deg"),
                          ("min","bev_iou"),("min","iou_3d")]:
        name = "min_3d_iou" if key=="iou_3d" else f"{operation}_{key}"
        stats[name] = (max if operation=="max" else min)((p[key] for p in pairs), default=None)
    return stats, pairs


def write_csv(path, fields, rows):
    with path.open("w",encoding="utf-8",newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def chart(fig, out, name):
    for ext in ("png","svg"):
        fig.savefig(out / f"{name}.{ext}", dpi=145, bbox_inches="tight")
    plt.close(fig)


def time_charts(out, cases):
    names = list(cases)
    fig, axes = plt.subplots(1,2,figsize=(11.5,max(3.2,.5*len(names)+1.8)),layout="constrained")
    for ax,field,title,color in zip(axes, ["detector_seconds","downstream_seconds"],
              ["2D detector · repeated six-camera input","Cold rigid downstream · independent executions"],["#287286","#97602b"]):
        for i,name in enumerate(names):
            vals = cases[name][field]
            if not vals:
                ax.text(.02,i,"unmeasured",transform=ax.get_yaxis_transform(),va="center",color="#6a6864")
                continue
            center = median(vals)
            ax.barh(i,center,color=color,alpha=.34)
            ax.scatter(vals,[i]*len(vals),s=22,color=color,zorder=2)
            ax.annotate(f"{center:.2f}s  (n={len(vals)})",(max(vals),i),xytext=(5,0),textcoords="offset points",va="center",fontsize=8)
        ax.set(yticks=range(len(names)),yticklabels=names,xlabel="Wall time (seconds)",title=title)
        ax.set_xlim(0,max((max(c[field],default=0) for c in cases.values()),default=1)*1.42 or 1)
        ax.invert_yaxis(); ax.grid(axis="x",alpha=.16)
    chart(fig,out,"latency")

    stage_labels = {"runtime_import":"Runner imports","dataset_load":"Load frame","ground_removal":"Remove ground",
        "image_detection_segmentation":"SAM masks incl. postprocessing","lidar_reprojection":"LiDAR reprojection",
        "cluster_denoising":"Denoise clusters","dinov2_features":"DINOv2 appearance incl. model get",
        "multicamera_merge":"Multicamera merge","rigid_cache_save":"Save rigid cache"}
    fig,ax=plt.subplots(figsize=(11.2,5.4),layout="constrained")
    x=np.arange(len(stage_labels)); width=.8/max(len(names),1)
    for i,name in enumerate(names):
        measured=cases[name]["stage_seconds_first"]
        ax.bar(x+(i-(len(names)-1)/2)*width,[measured.get(k,np.nan) for k in stage_labels],width,
               label=name if measured else name+" (unmeasured)")
    ax.set_xticks(x,stage_labels.values(),rotation=24,ha="right",fontsize=8)
    ax.set(ylabel="Wall time (s)",title="Selected non-overlapping rigid stages · first measured execution per case")
    ax.legend(fontsize=8); ax.grid(axis="y",alpha=.15)
    chart(fig,out,"downstream-stages")


def quality_charts(out, cases, reference_name, boxes, pairs_by_case, prompt_map):
    reference=boxes[reference_name].get(1)
    names=[n for n in cases if n!=reference_name] or [reference_name]
    fig,axes=plt.subplots(1,len(names),figsize=(max(6,4.9*len(names)),5.6),squeeze=False,sharex=True,sharey=True,layout="constrained")
    colors={"reference":"#27719b","candidate":"#de8636","missing":"#c63838","extra":"#822b93"}
    styles={"reference":"-","candidate":"--","missing":"-","extra":"-"}
    for ax,name in zip(axes[0],names):
        detail=cases[name]["quality_3d_by_repeat"].get("1")
        candidate=boxes[name].get(1)
        ax.set_title(name,fontsize=11)
        if detail is None or reference is None or candidate is None:
            ax.text(.5,.5,"3D unmeasured",ha="center",transform=ax.transAxes)
        else:
            for kind,collection,indices in [("reference",reference,detail["missing_indices"]),("candidate",candidate,detail["extra_indices"])]:
                for i,box in enumerate(collection):
                    group=("missing" if kind=="reference" else "extra") if i in indices else kind
                    ax.add_patch(Polygon(footprint(box),closed=True,fill=False,edgecolor=colors[group],
                                linestyle=styles[group],linewidth=2 if group in ("missing","extra") else 1.1))
            ax.autoscale_view()
            ax.set_title(f"{name}\n{detail['matched']} matched · {detail['missing']} missing · {detail['extra']} extra",fontsize=10)
        ax.set_aspect("equal",adjustable="box"); ax.grid(alpha=.15); ax.ticklabel_format(useOffset=False)
        ax.set_xlabel("WORLD X (m)")
    axes[0,0].set_ylabel("WORLD Y (m)")
    legend=[Line2D([0],[0],color=v,linestyle=styles[k],label=k) for k,v in colors.items()]
    fig.suptitle("World-space box footprints · first repeat · matched within class and 2 m")
    axes[0,0].legend(handles=legend,fontsize=8,loc="best")
    chart(fig,out,"world-overlays")

    fig,axes=plt.subplots(1,2,figsize=(11,4.3),layout="constrained")
    for ax,key,title in zip(axes, ["center_xyz_m","yaw_deg"],["Center distance (m)","Absolute wrapped yaw difference (degrees)"]):
        for i,n in enumerate(names):
            pairs=pairs_by_case.get((n,1),[])
            if pairs:
                vals=[p[key] for p in pairs]
                ax.scatter(np.linspace(i-.11,i+.11,len(vals)),vals,s=17,alpha=.7)
            else:
                ax.text(i,.5,"N/A",ha="center",transform=ax.get_xaxis_transform(),color="#777")
        ax.set(xticks=range(len(names)),xticklabels=names,ylabel=title); ax.grid(axis="y",alpha=.14)
        ax.tick_params(axis="x",labelrotation=22)
    fig.suptitle("Matched 3D boxes · one point per matched object in the first repeat")
    chart(fig,out,"geometry-deltas")

    fig,axes=plt.subplots(len(names),2,figsize=(13,max(3.4,2.3*len(names)+1.1)),squeeze=False,layout="constrained",sharex="col")
    x=np.arange(len(prompt_map))
    for row_index,name in enumerate(names):
        for j,(dimension,labels) in enumerate([("2d",list(prompt_map)),("3d",list(prompt_map.values()))]):
            ax=axes[row_index,j]
            detail=cases[name][f"quality_{dimension}_by_repeat"].get("1")
            if detail:
                for offset,field,color in [(-.27,"matched","#4c8598"),(0,"missing","#bc4742"),(.27,"extra","#97569b")]:
                    vals=[detail["class_counts"][l][field] for l in labels]
                    ax.bar(x+offset,vals,.26,label=field,color=color)
                ax.legend(fontsize=7,ncol=3)
                title=f"{dimension.upper()} · {detail['candidate_classes_present']}/{len(labels)} classes present"
            else:
                ax.text(.5,.5,"Unmeasured",ha="center",transform=ax.transAxes)
                title=dimension.upper()
            ax.set_title(f"{name} · {title}",fontsize=9)
            ax.set_ylabel("Boxes"); ax.grid(axis="y",alpha=.15)
            ax.set_xticks(x,[l.rstrip(".") for l in labels],rotation=30,ha="right",fontsize=8)
    fig.suptitle("All requested classes · same-camera 2D matches and world-space 3D matches · first repeat")
    chart(fig,out,"class-counts")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True,type=Path)
    p.add_argument("--reference",default="backbone")
    p.add_argument("--cases",nargs="+",required=True)
    args=p.parse_args()
    names=list(dict.fromkeys([args.reference,*args.cases]))
    root=args.root.resolve(); out=root/"analysis"; graphs=out/"graphs"; graphs.mkdir(parents=True,exist_ok=True)
    rows={}; boxes={}; executions={}
    for name in names:
        try: rows[name]=events(root,name)
        except FileNotFoundError: rows[name]={}
        boxes[name],executions[name]=indexed_3d(root,name,rows[name])
    if not rows[args.reference]:
        raise ValueError("Reference 2D measurements are missing")
    prompts=read(root/args.reference/"manifest.json")["classes"]
    if len(set(prompts))!=10:
        raise ValueError("Expected ten distinct canonical detector prompts")
    # Upstream mapping_sam translates the detector's excavator prompt to the nuScenes construction_vehicle class.
    prompt_map={p.rstrip(".")+".":("construction_vehicle" if p=="excavator" else p.replace(" ","_")) for p in prompts}
    pairs_by_case={}; cases={}; run_rows=[]; class_rows=[]; class_3d_rows=[]; match_rows=[]
    for name in names:
        case_rows=rows[name]; detail=list(executions[name].values())
        seconds=[case_rows[r]["seconds"] for r in sorted(case_rows)]
        case={"detector_seconds":seconds,"detector_median_seconds":median(seconds) if seconds else None,
              "downstream_executions":len(detail),"downstream_seconds":[d["timing"]["seconds"] for d in detail],
              "stage_seconds_first":detail[0]["timing"]["stage_seconds"] if detail else {},
              "box_counts_3d":[len(d["boxes"]) for d in detail],"quality_2d_by_repeat":{},"quality_3d_by_repeat":{}}
        cases[name]=case
        for rep,row in sorted(case_rows.items()):
            if rep not in rows[args.reference]:
                raise ValueError(f"No reference repeat {rep} for {name}")
            q2=quality2d(rows[args.reference][rep],row,prompt_map)
            case["quality_2d_by_repeat"][str(rep)]=q2
            for label,values in q2["class_counts"].items():
                class_rows.append({"case":name,"repeat":rep,"class":label,**values})
            q3={}
            if rep in boxes[name] and rep in boxes[args.reference]:
                q3,pairs=quality3d(boxes[args.reference][rep],boxes[name][rep],prompt_map.values())
                for label,values in q3["class_counts"].items():
                    class_3d_rows.append({"case":name,"repeat":rep,"class":label,**values})
                case["quality_3d_by_repeat"][str(rep)]=q3; pairs_by_case[name,rep]=pairs
                match_rows.extend({"case":name,"repeat":rep,**v} for v in pairs)
            run_rows.append({"case":name,"repeat":rep,"detector_seconds":row["seconds"],"boxes_2d":sum(map(len,payload(row))),
                "matched_2d":q2["matched"],"missing_2d":q2["missing"],"extra_2d":q2["extra"],"boxes_3d":len(boxes[name][rep]) if rep in boxes[name] else None,
                **{k+"_3d":q3.get(k) for k in ("matched","missing","extra")}})
    save(out/"summary.json",{"sample_token":SAMPLE,"reference":args.reference,"prompt_to_3d_class":prompt_map,"cases":cases,
        "notes":{"matching_2d":"Per camera/class, Hungarian match with IoU >= .5.","matching_3d":"Per class, Hungarian maximum cardinality within XYZ 2 m then minimum total distance. Yaw wraps at 360 degrees. BEV/3D IoU use upright world boxes.",
        "timing":"Detector median over recorded repeats. Cold rigid downstream runs once per distinct input per case; no cross-case reuse. Stage timings may be nested. These are separate timers; end-to-end API latency was not measured.",
        "accuracy":"Agreement with reference, one keyframe. Ground-truth accuracy and temporal ID stability unmeasured."}})
    write_csv(out/"runs.csv",list(run_rows[0]),run_rows)
    write_csv(out/"classes-2d.csv",["case","repeat","class","reference","candidate","matched","missing","extra"],class_rows)
    write_csv(out/"classes-3d.csv",["case","repeat","class","reference","candidate","matched","missing","extra"],class_3d_rows)
    write_csv(out/"matches-3d.csv",["case","repeat","class","reference_index","candidate_index","reference_track","candidate_track",
        "center_xy_m","center_xyz_m","width_m","length_m","height_m","size_delta_m","yaw_deg","bev_iou","iou_3d"],match_rows)
    time_charts(graphs,cases)
    quality_charts(graphs,cases,args.reference,boxes,pairs_by_case,prompt_map)
    print(out/"summary.json")


if __name__=="__main__":
    main()
