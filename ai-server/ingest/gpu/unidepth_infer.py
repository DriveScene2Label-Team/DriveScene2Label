"""UniDepth V2 metric depth for a list of images. Runs in the UniDepth environment (see README.md).

  python unidepth_infer.py --list frames.json --out DEPTH_DIR [--model unidepth-v2-vitl14]

frames.json: [{"id", "image", "K", "width", "height", ...}]. Writes DEPTH_DIR/<id>.npz with depth (float16, metres,
image size) and conf when the model returns one. The calibration K is passed to the model so the metric scale
follows the real camera. UniDepth is CC BY-NC 4.0: academic use only.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image


def load_model(name):
    from unidepth.models import UniDepthV2
    model = UniDepthV2.from_pretrained(f"lpiccinelli/{name}")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if device.type != "cuda":
        print("warning: CUDA not available, running on CPU (very slow)", file=sys.stderr, flush=True)
    return model.to(device).eval(), device


def infer(model, device, image_path, K):
    rgb = torch.from_numpy(np.array(Image.open(image_path).convert("RGB"))).permute(2, 0, 1).to(device)
    k = torch.from_numpy(np.asarray(K, dtype=np.float32)).to(device)
    with torch.inference_mode():
        try:
            pred = model.infer(rgb, k)
        except (TypeError, AttributeError):
            # Newer UniDepth versions take a camera object instead of a bare K.
            from unidepth.utils.camera import Pinhole
            pred = model.infer(rgb, Pinhole(K=k.unsqueeze(0)))
    depth = pred["depth"].squeeze().float().cpu().numpy()
    conf = pred.get("confidence")
    return depth, (conf.squeeze().float().cpu().numpy() if conf is not None else None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="unidepth-v2-vitl14")
    a = ap.parse_args()
    frames = json.loads(Path(a.list).read_text())
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    model, device = load_model(a.model)
    started = time.time()
    for i, f in enumerate(frames, 1):
        depth, conf = infer(model, device, f["image"], f["K"])
        if depth.shape != (f["height"], f["width"]):
            raise SystemExit(f"{f['id']}: depth {depth.shape} != image {f['height']}x{f['width']}")
        arrays = {"depth": depth.astype(np.float16)}
        if conf is not None:
            arrays["conf"] = conf.astype(np.float16)
        tmp = out / f"{f['id']}.tmp.npz"
        np.savez(tmp, **arrays)
        tmp.replace(out / f"{f['id']}.npz")  # complete files only, so a rerun can resume
        if i % 20 == 0 or i == len(frames):
            print(f"[{i}/{len(frames)}] {time.time() - started:.0f} s", flush=True)


if __name__ == "__main__":
    main()
