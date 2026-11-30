"""Audit the token and padding domains and within-bucket prompt identity on saved detector tensors."""
import argparse
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path

import numpy as np


def counts(arr):
    return {"total":int(arr.size),"finite":int(np.isfinite(arr).sum()),"nan":int(np.isnan(arr).sum()),
            "positive_infinity":int(np.isposinf(arr).sum()),"negative_infinity":int(np.isneginf(arr).sum())}


def finite_max(arr):
    good=arr[np.isfinite(arr)]
    return float(good.max()) if good.size else None


def add(totals,values):
    for key,val in values.items():
        totals[key]=totals.get(key,0)+val


def audit_case(directory):
    m=json.loads((directory/"manifest.json").read_text())
    warm=json.loads((directory/"warmup.json").read_text())
    events=[warm]+[json.loads(l) for l in (directory/"events.jsonl").read_text().splitlines() if l]
    if [r["repeat"] for r in events]!=[0,1,2,3]:
        raise ValueError("Expected one complete warm-up and three measured passes.")
    groups={}
    for label in m["prompts"]:
        n=m["tokenization"][label]["length"]
        ids=m["tokenization"][label]["ids"]
        assert len(ids)==n
        groups.setdefault(n,[]).append(label)
    if len(m["prompts"])!=10 or sorted(map(len,groups.values()))!=[1,1,8]:
        raise ValueError(f"Unexpected prompt set: {groups}")
    for labels in groups.values():
        ids=[tuple(m["tokenization"][c]["ids"]) for c in labels]
        if len(ids)!=len(set(ids)):
            raise ValueError(f"Duplicate prompt input IDs in {labels}")
    results=[]
    passed=True
    for r in events:
        valid={}
        boxes={}
        raw_counts={}
        hashes_match=True
        per_prompt={}
        for idx,label in enumerate(m["prompts"]):
            n=m["tokenization"][label]["length"]
            name=f"{idx:02d}-{label.replace(' ','_')}.npz"
            with np.load(directory/r["raw_directory"]/name) as data:
                logits=data["logits"]
                coords=data["pred_boxes"]
                if logits.shape!=(6,900,256) or coords.shape!=(6,900,4):
                    raise ValueError(f"Unexpected output shapes: {name}")
                hashes_match &= all(hashlib.sha256(a.tobytes()).hexdigest()==r["raw_sha256"][label+"."][key]
                                    for key,a in [("logits",logits),("pred_boxes",coords)])
                # No input is padded within its static token bucket. The model reserves 256 output slots.
                valid[label]=np.ascontiguousarray(logits[...,:n])
                boxes[label]=coords
                active=counts(valid[label])
                tail=counts(logits[...,n:])
                rawbox=counts(coords)
                coords_good=rawbox["finite"]==rawbox["total"] and ((coords>=0)&(coords<=1)).all()
                okay=(active["finite"]==active["total"] and tail["negative_infinity"]==tail["total"] and coords_good)
                passed &= bool(okay)
                per_prompt[label]={"active":active,"padding":tail,"raw_boxes":rawbox,
                    "box_values_outside_unit_interval":int(((coords<0)|(coords>1)).sum())}
                # Compute a count without sigmoid to retain the exact raw threshold semantics.
                threshold=float(m["threshold"])
                raw_counts[label]=[int(x) for x in (np.max(valid[label],axis=-1)>math.log(threshold/(1-threshold))).sum(axis=1)]
        pairs=[]
        for length,labels in groups.items():
            for left,right in combinations(labels,2):
                ldiff=np.abs(valid[left].astype(np.float64)-valid[right].astype(np.float64))
                bdiff=np.abs(boxes[left].astype(np.float64)-boxes[right].astype(np.float64))
                lx=[finite_max(v) for v in ldiff]
                bx=[finite_max(v) for v in bdiff]
                pairs.append({"length":length,"left":left,"right":right,"max_active_logit_delta_per_camera":lx,
                              "max_raw_box_delta_per_camera":bx})
                passed &= all(x is not None and x>0 for x in lx) and all(x is not None and x>0 for x in bx)
        invalid=[]
        count_mismatches=[]
        final_count=0
        for camera in r["cameras"]:
            i=camera["camera_index"]
            per_label={label:0 for label in m["prompts"]}
            for box in camera["boxes"]:
                label=box["label"].removesuffix(".")
                nums=[box["score"],*box["box"].values()]
                if not all(math.isfinite(float(x)) for x in nums) or label not in per_label or not m["threshold"]<box["score"]<=1:
                    invalid.append({"camera_index":i,"label":label})
                    continue
                per_label[label]+=1
                final_count+=1
            for label,count in per_label.items():
                if count!=raw_counts[label][i]:
                    count_mismatches.append({"label":label,"camera_index":i,"event_count":count,"raw_count":raw_counts[label][i]})
        passed &= hashes_match and not invalid and not count_mismatches and final_count==r["box_count"]
        totals={key:{} for key in ("active","padding","raw_boxes")}
        for item in per_prompt.values():
            for key in totals:
                add(totals[key],item[key])
        results.append({"repeat":r["repeat"],"raw_sha256_verified":hashes_match,"totals":totals,
                        "same_length_prompt_pairs":len(pairs),"pair_camera_checks":6*len(pairs),
                        "pair_differences":pairs,"per_prompt":per_prompt,"finite_final_boxes":final_count,
                        "invalid_final_boxes":invalid,"threshold_count_mismatches":count_mismatches})
    return {"case":m["case"],"passed":bool(passed),"sample_token":m["sample_token"],"buckets":groups,
            "meaning":"Active columns [0, length) must be finite. The unused Grounding DINO output slots [length,256) must be negative infinity. Every within-bucket pair is compared separately on each of the six cameras.",
            "repeats":results}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("case",type=Path)
    a=p.parse_args()
    report=audit_case(a.case)
    dest=a.case/"raw-audit.json"
    dest.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    last=report["repeats"][-1]
    print(report["case"],report["passed"],last["totals"],"pairs",last["same_length_prompt_pairs"],
          "final_boxes",last["finite_final_boxes"])
    if not report["passed"]:
        raise SystemExit(1)
