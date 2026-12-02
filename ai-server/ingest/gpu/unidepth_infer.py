"""UniDepth V2 metric depth for a list of images. Runs in the UniDepth environment (see README.md).

  python unidepth_infer.py --list frames.json --out DEPTH_DIR [--model unidepth-v2-vitl14]

frames.json: [{"id", "image", "K", "width", "height", ...}]. Writes DEPTH_DIR/<id>.npz with depth (float16, metres,
image size) and conf when the model returns one. The calibration K is passed to the model so the metric scale
follows the real camera. UniDepth is CC BY-NC 4.0: academic use only.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image


def load_model(name):
    from unidepth.models import UniDepthV2
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError
    revision = os.environ.get("UNIDEPTH_MODEL_REVISION")
    repository = f"lpiccinelli/{name}"
    started = time.monotonic()
    try:
        snapshot = snapshot_download(repository, revision=revision, local_files_only=True)
        if not any((Path(snapshot) / filename).is_file() for filename in ("model.safetensors", "pytorch_model.bin")):
            raise FileNotFoundError("Partial model cache")
        model = UniDepthV2.from_pretrained(snapshot)
        source = "local_snapshot"
    except (LocalEntryNotFoundError, FileNotFoundError):
        model = UniDepthV2.from_pretrained(repository, **({"revision": revision} if revision else {}))
        source = "hub"
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if device.type != "cuda":
        print("warning: CUDA not available, running on CPU (very slow)", file=sys.stderr, flush=True)
    model = model.to(device).eval()
    if device.type == "cuda":
        torch.cuda.synchronize()
    print(f"[UNIDEPTH_MODEL] source={source} load_seconds={time.monotonic()-started:.3f}", file=sys.stderr, flush=True)
    return model, device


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


def infer_batch(model, device, listing, out):
    frames = json.loads(Path(listing).read_text())
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    for i, f in enumerate(frames, 1):
        depth, conf = infer(model, device, f["image"], f["K"])
        if depth.shape != (f["height"], f["width"]):
            raise ValueError(f"{f['id']}: depth {depth.shape} != image {f['height']}x{f['width']}")
        arrays = {"depth": depth.astype(np.float16)}
        if conf is not None:
            arrays["conf"] = conf.astype(np.float16)
        tmp = out / f"{f['id']}.tmp.npz"
        np.savez(tmp, **arrays)
        tmp.replace(out / f"{f['id']}.npz")  # complete files only, so a rerun can resume
        if i % 20 == 0 or i == len(frames):
            print(f"[{i}/{len(frames)}] {time.time() - started:.0f} s", flush=True)


def serve(name):
    # Reserve the original stdout for replies. Third-party model code writes startup and progress logs to stdout.
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1) as replies:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        model = None
        for line in sys.stdin:
            try:
                batch = json.loads(line)
                if model is None:
                    if not torch.cuda.is_available():
                        raise RuntimeError("UniDepth GPU worker cannot access CUDA")
                    model, device = load_model(name)
                    print(f"Loaded {name} on {device}, pid={os.getpid()}", flush=True)
                infer_batch(model, device, batch["list"], batch["out"])
                print(json.dumps({"ok": True}), file=replies, flush=True)
            except Exception as exc:
                print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=replies, flush=True)
                return  # Release CUDA after an invalid batch or model failure.


def main():
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list")
    mode.add_argument("--worker", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--model", default="unidepth-v2-vitl14")
    a = ap.parse_args()
    if a.worker:
        serve(a.model)
    elif a.out:
        model, device = load_model(a.model)
        infer_batch(model, device, a.list, a.out)
    else:
        ap.error("--list requires --out")


if __name__ == "__main__":
    main()
