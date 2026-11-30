"""Compare the four archived live 3D outputs with nuScenes detection GT for their one sample."""
import argparse
import csv
from importlib.metadata import version
import json
import math
from pathlib import Path
from statistics import mean

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon, Patch
import numpy as np
from nuscenes import NuScenes
from nuscenes.eval.common.data_classes import EvalBoxes
from nuscenes.eval.common.loaders import add_center_dist, filter_eval_boxes, load_gt
from nuscenes.eval.common.utils import center_distance
from nuscenes.eval.detection.config import config_factory
from nuscenes.eval.detection.data_classes import DetectionBox
from nuscenes.utils.splits import create_splits_scenes
from pyquaternion import Quaternion


ROOT = Path("/out")
OUT = ROOT / "gt-preprocess"
CASES = ["backbone", "trt-fp32", "trt-split-fp32", "trt-split-fp16"]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_csv(path, rows):
    with path.open("w",encoding="utf-8",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def compare(truth, predictions, radius, classes):
    # Same confidence/descending-index tie order and strict XY threshold as
    # nuScenes detection.accumulate. Distances are measured in world meters.
    claimed = set()
    matches = {}
    order = sorted(range(len(predictions)),key=lambda i:(predictions[i].detection_score,i),reverse=True)
    for pi in order:
        pred = predictions[pi]
        candidates = ((center_distance(gt,pred),gi) for gi,gt in enumerate(truth)
                      if gt.detection_name==pred.detection_name and gi not in claimed)
        distance,gi = min(candidates, default=(math.inf,None))
        if distance < radius:
            matches[pi] = (gi,float(distance))
            claimed.add(gi)
    rows = []
    for name in classes:
        ng = sum(g.detection_name==name for g in truth)
        npred = sum(p.detection_name==name for p in predictions)
        hit = sum(predictions[i].detection_name==name for i in matches)
        rows.append({"class":name,"GT":ng,"predicted":npred,"TP":hit,"FP":npred-hit,"FN":ng-hit})
    n = len(matches)
    assert sum(v["TP"] for v in rows)==n==len(claimed)
    summary = {"GT":len(truth),"predicted":len(predictions),"TP":n,"FP":len(predictions)-n,"FN":len(truth)-n,
               "precision":n/len(predictions) if predictions else None,"recall":n/len(truth) if truth else None,
               "mean_matched_xy_m":mean(d for _, d in matches.values()) if n else None}
    return summary, rows, matches


def plot(truth,predictions,matches,ego,output,case):
    fig, ax = plt.subplots(figsize=(8,7),layout="constrained")
    selected = {j for j,_ in matches.values()}
    def box(b,color,style):
        width,length,_ = b.size
        polygon = np.array([[length/2,width/2],[length/2,-width/2],[-length/2,-width/2],[-length/2,width/2]])
        yaw = Quaternion(b.rotation).yaw_pitch_roll[0]
        s,c = math.sin(yaw),math.cos(yaw)
        points = polygon @ np.array([[c,s],[-s,c]]) + np.array(b.translation[:2]) - ego
        ax.add_patch(Polygon(points,closed=True,edgecolor=color,facecolor="none",linewidth=1.3,linestyle=style))
    for i,b in enumerate(truth):
        box(b,"#3559a4" if i in selected else "#a73346","solid")
    for i,b in enumerate(predictions):
        box(b,"#188773" if i in matches else "#c77512","dashed")
    ax.scatter([0],[0],marker="+",s=75,color="#303030")
    ax.autoscale_view()
    ax.set_aspect("equal")
    ax.set(xlabel="World X relative to ego (m)",ylabel="World Y relative to ego (m)",
           title=f"scene-0061 frame 0  /  {case} and nuScenes GT  /  2 m matching")
    ax.grid(alpha=.13)
    ax.legend(handles=[Patch(facecolor="none",edgecolor=c,linestyle=s,label=l) for c,s,l in
                       [("#3559a4","solid","Matched GT"),("#a73346","solid","Missed GT"),
                        ("#188773","dashed","Matched prediction"),("#c77512","dashed","Unmatched prediction")]],
              loc="best",fontsize=8)
    fig.savefig(output/"gt-vs-fp16.png",dpi=160)
    plt.close(fig)


def main(root=ROOT,output=OUT,cases=CASES):
    output.mkdir(parents=True,exist_ok=True)
    manifest = read(Path("/old/vision-final/manifest.json"))
    token = manifest["sample_token"]
    nusc = NuScenes(version="v1.0-mini",dataroot=manifest["dataset"],verbose=False)
    sample = nusc.get("sample",token)
    scene = nusc.get("scene",sample["scene_token"])
    assert scene["name"]==manifest["scene"] and scene["first_sample_token"]==token
    splits = create_splits_scenes()
    split, = [k for k in ("mini_train","mini_val") if scene["name"] in splits[k]]
    cfg = config_factory("detection_cvpr_2019")
    truth = EvalBoxes()
    truth.add_boxes(token,load_gt(nusc,split,DetectionBox,verbose=False)[token])
    gt_count = len(truth[token])
    def filtered(data):
        return filter_eval_boxes(nusc,add_center_dist(nusc,data),cfg.class_range,verbose=False)[token]
    gt = filtered(truth)
    payload = {"sample":token,"scene":scene["name"],"split":split,"nuscenes_devkit":version("nuscenes-devkit"),
               "matching":"Official detection filters and per-class confidence-ordered XY nearest unmatched GT, strict threshold.",
               "class_range_m":cfg.class_range,"all_annotation_count":len(sample["anns"]),
               "raw_detection_class_GT":gt_count,"filtered_GT":len(gt),"cases":{}}
    class_rows,match_rows,threshold_rows=[],[],[]
    for name in cases:
        raw = read(root/"integrated"/name/"boxes.json")
        assert all(v["sample_token"]==token for v in raw)
        preds = filtered(EvalBoxes.deserialize({token:raw},DetectionBox))
        result = {"raw_predictions":len(raw),"filtered_predictions":len(preds),"thresholds":{}}
        for threshold in cfg.dist_ths:
            metrics,rows,matches = compare(gt,preds,threshold,cfg.class_names)
            result["thresholds"][str(threshold)] = metrics
            threshold_rows.append({"case":name,"xy_threshold_m":threshold,**metrics})
            if threshold==2:
                class_rows.extend({"case":name,**row} for row in rows)
                for pi,(gi,distance) in matches.items():
                    match_rows.append({"case":name,"class":gt[gi].detection_name,"filtered_gt_index":gi,
                                       "filtered_pred_index":pi,"center_xy_m":distance})
                if name==cases[-1]:
                    lidar = nusc.get("sample_data",sample["data"]["LIDAR_TOP"])
                    ego = np.asarray(nusc.get("ego_pose",lidar["ego_pose_token"])["translation"][:2])
                    plot(gt,preds,matches,ego,output,name)
        payload["cases"][name]=result
    (output/"gt-summary.json").write_text(json.dumps(payload,indent=2,allow_nan=False)+"\n")
    write_csv(output/"gt-by-class-2m.csv",class_rows)
    write_csv(output/"gt-thresholds.csv",threshold_rows)
    if match_rows:
        write_csv(output/"gt-matches-2m.csv",match_rows)
    print(json.dumps(payload,indent=2))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root",type=Path,default=ROOT)
    cli.add_argument("--out",type=Path,default=OUT)
    cli.add_argument("--cases",nargs="+",default=CASES)
    args=cli.parse_args()
    main(args.root,args.out,args.cases)
