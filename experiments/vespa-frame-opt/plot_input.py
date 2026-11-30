"""Draw the six original views and keyframe LiDAR points on sensor-local axes."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    meta=args.root/"v1.0-mini"
    scenes=json.loads((meta/"scene.json").read_text())
    scene,=[s for s in scenes if s["name"]=="scene-0061"]
    token=scene["first_sample_token"]
    assets={Path(row["filename"]).parent.name:args.root/row["filename"] for row in
            json.loads((meta/"sample_data.json").read_text()) if row["is_key_frame"] and row["sample_token"]==token}
    channels=["CAM_FRONT_LEFT","CAM_FRONT","CAM_FRONT_RIGHT","CAM_BACK_LEFT","CAM_BACK","CAM_BACK_RIGHT"]
    cloud=np.fromfile(assets["LIDAR_TOP"],dtype="<f4").reshape(-1,5)
    fig=plt.figure(figsize=(13.5,7.3),constrained_layout=True)
    gs=fig.add_gridspec(2,4,width_ratios=[1,1,1,1.6])
    for i,name in enumerate(channels):
        ax=fig.add_subplot(gs[i//3,i%3])
        with Image.open(assets[name]) as camera:
            camera.thumbnail((640,360))
            ax.imshow(camera)
        ax.set_title(name.replace("CAM_","").replace("_"," ").title(),fontsize=11)
        ax.set_axis_off()
    ax=fig.add_subplot(gs[:,3])
    extent=55
    mask=(np.abs(cloud[:,0])<=extent)&(np.abs(cloud[:,1])<=extent)
    ax.scatter(cloud[mask,0],cloud[mask,1],s=.22,color="#27607b",rasterized=True)
    ax.scatter([0],[0],c="#bc4528",marker="+",s=80)
    ax.set(xlim=(-extent,extent),ylim=(-extent,extent),aspect="equal",
           xlabel="Sensor x (m)",ylabel="Sensor y (m)",title=f"Top LiDAR · {len(cloud):,} points")
    fig.suptitle("nuScenes · scene-0061 · first keyframe",fontsize=17,fontweight="bold")
    args.output.mkdir(parents=True,exist_ok=True)
    fig.savefig(args.output/"sensor-input.png",dpi=160)
    plt.close(fig)
    (args.output/"sensor-input.json").write_text(json.dumps({"scene":scene["name"],"sample_token":token,
        "cameras":channels,"lidar_rows":len(cloud),"plot_range_m":extent,"lidar_rows_in_plot":int(mask.sum())},indent=2))
if __name__=="__main__":
    main()
