"""Draw the measured six-camera predictions on the original sample."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from PIL import Image

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("vision",type=Path)
    p.add_argument("data_root",type=Path)
    a=p.parse_args()
    manifest=json.loads((a.vision/"manifest.json").read_text())
    rows=[json.loads(s) for s in (a.vision/"events.jsonl").read_text().splitlines()]
    row,=[r for r in rows if r["case"]=="backbone_reuse" and r["repeat"]==1]
    assets=[x for x in manifest["sensors"] if x["channel"].startswith("CAM_")]
    colors=dict(zip(manifest["classes"],plt.get_cmap("tab10").colors))
    views={s["channel"]:(s,c) for s,c in zip(assets,row["cameras"])}
    order=["CAM_FRONT_LEFT","CAM_FRONT","CAM_FRONT_RIGHT","CAM_BACK_LEFT","CAM_BACK","CAM_BACK_RIGHT"]
    fig,axes=plt.subplots(2,3,figsize=(15,6.5),layout="constrained")
    for ax,ch in zip(axes.flat,order):
        source,camera=views[ch]
        with Image.open(a.data_root/source["file"]) as image:
            width,height=image.size
            image.thumbnail((720,405))
            ax.imshow(image,extent=(0,width,height,0))
        for det in camera["boxes"]:
            label=det["label"].rstrip(".")
            color=colors[label]
            box=det["box"]
            x,y=box["xmin"],box["ymin"]
            ax.add_patch(Rectangle((x,y),box["xmax"]-x,box["ymax"]-y,fill=False,ec=color,lw=1.15))
            ax.text(x,y,label,fontsize=5.5,color="white",clip_on=True,
                    bbox={"fc":color,"alpha":.9,"ec":"none","pad":.55})
        ax.set(xlim=(0,width),ylim=(height,0),title=f"{ch}  ·  {len(camera['boxes'])} detections")
        ax.set_axis_off()
    fig.suptitle(f"scene-0061  ·  first keyframe  ·  {row['box_count']} model detections before SAM",fontsize=15)
    (a.vision/"graphs").mkdir(exist_ok=True)
    fig.savefig(a.vision/"graphs"/"detections-six-cameras.png",dpi=155)
    plt.close(fig)
if __name__=="__main__":
    main()
