"""Compare detector/SAM scheduling on one full nuScenes scene with the selected TRT engine."""
import argparse
from collections import Counter
from contextlib import ExitStack
import gc
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

import cv2
import numpy as np
import torch
import yaml

from integrated import DEFAULT_CASE, trt_predictor
from scene_mask_projection import check_against_opencv, pack_masks, reproject_scene
from trt_ten import OUT, config, processors, read, save, split_image_batch


def sam_inputs(processor, image, detections):
    coords = [[d["box"][k] for k in ("xmin", "ymin", "xmax", "ymax")] for d in detections]
    return processor(images=cv2.cvtColor(image, cv2.COLOR_BGR2RGB),
                     input_boxes=[coords], return_tensors="pt")


@torch.inference_mode()
def sam_from_inputs(inputs, model, processor):
    # Match upstream interpolation, threshold, channel reduction and final mask dtype.
    outputs = model(**inputs)
    masks = processor.post_process_masks(outputs.pred_masks.cpu(), inputs.original_sizes.cpu(),
                                         inputs.reshaped_input_sizes.cpu())[0].float()
    masks = (masks.permute(0, 2, 3, 1).mean(axis=-1) > 0).numpy().astype(np.uint8)
    return list(masks)


class SceneSchedule:
    def __init__(self, mode, manifest, reprojection):
        self.mode = mode
        self.manifest = manifest
        self.reprojection = reprojection
        self.channels = [s["channel"] for s in manifest["sensors"] if s["channel"].startswith("CAM_")]
        self.predict = None
        self.detector_inputs = {}
        self.detector_input_bytes = 0
        self.staged_detector_frames = 0
        self.boxes = {}
        self.by_image = {}
        self.sam_cache = {}
        self.gpu_masks = {}
        self.mask_bytes = 0
        self.cache_bytes = 0
        self.staged_views = 0
        self.detected = 0
        self.consumed = set()
        self.sam_hashes = {}
        self.times = Counter()

    def prepare_detector(self, frames):
        start = time.perf_counter()
        runtime, self.predict = trt_predictor(DEFAULT_CASE, self.manifest)
        _, processor = processors(self.manifest)
        shape = runtime.prefix.inputs["pixel_values"][0]
        budget = max(0, torch.cuda.mem_get_info()[0] - 2 * 1024**3)
        for frame in frames:
            views = [frame.camera_imgs[c] for c in self.channels]
            images, unpadded = split_image_batch(processor, views, shape)
            size = sum(t.numel() * t.element_size() for t in images.values())
            if self.detector_input_bytes + size > budget:
                break
            self.detector_inputs[frame.sample_token] = ({k: v.cuda() for k, v in images.items()}, unpadded)
            self.detector_input_bytes += size
        # All uploads must finish before SplitRuntime's separate inference stream reads the pixels.
        torch.cuda.synchronize()
        self.staged_detector_frames = len(self.detector_inputs)
        self.times["stage_detector_inputs_and_initialize"] = time.perf_counter() - start
        print(f"Resident detector batches: {self.staged_detector_frames}/39, "
              f"{self.detector_input_bytes/2**20:.1f} MiB", flush=True)

    def detect(self, frame):
        start = time.perf_counter()
        if self.predict is None:
            _, self.predict = trt_predictor(DEFAULT_CASE, self.manifest)
        results = self.predict([frame.camera_imgs[c] for c in self.channels],
                               prepared=self.detector_inputs.pop(frame.sample_token, None))
        token = frame.sample_token
        if len(results) != len(self.channels) or token in self.boxes:
            raise ValueError(f"Unexpected detector output for {token}")
        self.boxes[token] = dict(zip(self.channels, results))
        self.detected += 1
        self.times["detect_including_initialization"] += time.perf_counter() - start
        print(f"detector {self.detected}/39 {token}", flush=True)

    def lookup(self, image, model, classes, threshold):
        if classes != self.manifest["classes"] or threshold != self.manifest["threshold"]:
            raise ValueError("Detector configuration differs from the selected engine")
        frame, channel = self.by_image[id(image)]
        key = (frame.sample_token, channel)
        if key in self.consumed:
            raise ValueError(f"Repeated camera callback {key}")
        if frame.sample_token not in self.boxes:
            if self.mode != "interleaved":
                raise RuntimeError("Scene detector pass was incomplete")
            self.detect(frame)
        self.consumed.add(key)
        return self.boxes[frame.sample_token][channel]

    def prepare_sam(self, frames, sam_config):
        from transformers import AutoProcessor
        start = time.perf_counter()
        processor = AutoProcessor.from_pretrained(sam_config["segmentator"], local_files_only=True)
        # Leave room for SAM weights, feature maps and crowded images. Overflow uses
        # the original camera pixels already owned by the scene and is prepared on demand.
        budget = max(0, torch.cuda.mem_get_info()[0] - 4 * 1024**3)
        for frame in frames:
            for channel in self.channels:
                image = frame.camera_imgs[channel]
                boxes = [d for d in self.boxes[frame.sample_token][channel]
                         if d["label"].split(".")[0] in sam_config["class_names"]]
                if not boxes:
                    continue
                inputs = sam_inputs(processor, image, boxes)
                size = sum(t.numel() * t.element_size() for t in inputs.values())
                if self.cache_bytes + size > budget:
                    continue
                self.sam_cache[id(image)] = inputs.to("cuda")
                self.cache_bytes += size
                self.staged_views += 1
        torch.cuda.synchronize()
        self.times["prepare_scene_sam_inputs"] = time.perf_counter() - start
        print(f"SAM inputs resident: {self.staged_views} cameras, {self.cache_bytes / 2**20:.1f} MiB", flush=True)

    def segment(self, original, scene, sam_config, out_dir):
        if scene.name != self.manifest["scene"]:
            raise ValueError(scene.name)
        frames = [frame for frame in scene.frames if frame.is_sample]
        if len(frames) != 39 or len({f.sample_token for f in frames}) != 39:
            raise ValueError("Expected all 39 distinct keyframes of scene-0061")
        for frame in frames:
            if set(frame.camera_imgs) != set(self.channels):
                raise ValueError(frame.sample_token)
            for channel, image in frame.camera_imgs.items():
                self.by_image[id(image)] = (frame, channel)
        if len(self.by_image) != 234:
            raise ValueError("Camera images alias across the scene")
        import src.image.grounding_sam as sam
        # vespa_runner has already wrapped these functions with its stage timer.
        with ExitStack() as scope:
            if self.mode == "staged":
                self.prepare_detector(frames)
                for frame in frames:
                    self.detect(frame)
                torch.cuda.synchronize()
                self.predict = None
                gc.collect()
                torch.cuda.empty_cache()
                self.prepare_sam(frames, sam_config)

                original_predict = sam._predict_image
                def predict_and_pack(image, *args, **kwargs):
                    objects = original_predict(image, *args, **kwargs)
                    if objects:
                        frame, channel = self.by_image[id(image)]
                        packed = pack_masks(objects, self.reprojection["erosion_kernel_size"],
                                            self.reprojection["erosion_iterations"])
                        self.gpu_masks[(frame.sample_token, channel)] = packed
                        self.mask_bytes += packed.numel() * packed.element_size()
                    return objects
                scope.enter_context(patch.object(sam, "_predict_image", predict_and_pack))
            result = original(scene, sam_config, out_dir)
        if len(self.consumed) != 234 or self.sam_cache or self.detected != 39:
            raise RuntimeError("Incomplete detector or SAM camera traversal")
        for frame in result.frames:
            self.sam_hashes[frame.sample_token] = {
                channel: [(str(d.label), float(d.score), hashlib.sha256(np.ascontiguousarray(d.mask)).hexdigest()) for d in detections]
                for channel, detections in frame.camera_segmentations.items()}
        self.by_image.clear()
        self.predict = None
        return result


def run(mode, directory):
    sys.path[:0] = ["/project/services", "/opt/vespa"]
    os.chdir("/opt/vespa")
    for key, value in {"bool": np.bool_, "int": int, "concat": np.concatenate, "atan2": np.arctan2}.items():
        np.__dict__.setdefault(key, value)
    import main_pseudo_vlm as vlm
    import src.image.grounding_sam as sam
    import vespa_runner
    m = config()
    cfg_file = Path("/opt/vespa/configs/vlm/p_final.yaml")
    if hashlib.sha256(cfg_file.read_bytes()).hexdigest() != m["config_sha256"]:
        raise ValueError("Grounding/SAM configuration differs from benchmark")
    schedule = SceneSchedule(mode, m, yaml.safe_load(cfg_file.read_text())["reprojection"])
    if mode == "staged":
        check_against_opencv(schedule.reprojection["erosion_kernel_size"], schedule.reprojection["erosion_iterations"])
        print("CUDA erosion, bit packing and point lookups agree with OpenCV", flush=True)
    original = vlm.generate_segmentation_masks
    def segment(scene, cfg, out_dir):
        return schedule.segment(original, scene, cfg, out_dir)
    with tempfile.TemporaryDirectory(prefix="vespa-schedule-") as tmp:
        work = Path(tmp)
        args = [vespa_runner.__file__, "--repo", "/opt/vespa", "--config", str(cfg_file),
                "--scene", m["scene"], "--output-root", str(work), "--data-root", m["dataset"],
                "--dataset-version", "v1.0-mini", "--class-mode", "8", "--rigid",
                "--experiment-seed", "42", "--grounding-preprocess", "baseline"]
        torch.cuda.reset_peak_memory_stats()
        start = time.perf_counter()
        try:
            with ExitStack() as scope:
                scope.enter_context(patch.object(sys, "argv", args))
                scope.enter_context(patch.object(vlm, "generate_segmentation_masks", segment))
                scope.enter_context(patch.object(sam._VlmDetectorSingleton, "get_model_instance", staticmethod(lambda *_: None)))
                scope.enter_context(patch.object(sam, "_vlm_detection", schedule.lookup))
                if mode == "staged":
                    def project(scene, cfg, out_dir):
                        return reproject_scene(scene, cfg, out_dir, schedule.gpu_masks)
                    original_sam = sam._sam_segmentation
                    def segment_camera(image, detections, model, processor):
                        inputs = schedule.sam_cache.pop(id(image), None)
                        if inputs is None:
                            return original_sam(image, detections, model, processor)
                        return sam_from_inputs(inputs, model, processor)
                    scope.enter_context(patch.object(vlm, "reproject_lidar_to_segmentation", project))
                    scope.enter_context(patch.object(sam, "_sam_segmentation", segment_camera))
                vespa_runner.main()
            torch.cuda.synchronize()
            seconds = time.perf_counter() - start
            labels, = (work / "outs").glob("**/#out_labels/*.json")
            payload = read(labels)
            if set(payload["results"]) != set(schedule.boxes) or len(payload["track_frames"]) != 39:
                raise RuntimeError("Incomplete 3D scene")
            shutil.copyfile(labels, directory / "labels.json")
            save(directory / "detections.json", schedule.boxes)
            save(directory / "mask-hashes.json", schedule.sam_hashes)
            save(directory / "summary.json", dict(mode=mode, detector=DEFAULT_CASE, scene=m["scene"],
                 seconds=seconds, frames=39, views=len(schedule.consumed),
                 boxes_3d=sum(map(len, payload["results"].values())), stage_seconds=dict(schedule.times),
                 torch_peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20,
                 scene_detector_inputs_mib=schedule.detector_input_bytes/2**20,
                 staged_detector_frames=schedule.staged_detector_frames,
                 scene_sam_inputs_mib=schedule.cache_bytes/2**20, staged_cameras=schedule.staged_views,
                 packed_gpu_masks_mib=schedule.mask_bytes/2**20,
                 image=os.environ.get("BENCH_IMAGE_ID")))
        except Exception:
            # Preserve completed, inexpensive evidence even if a downstream stage fails.
            save(directory / "partial-detections.json", schedule.boxes)
            save(directory / "partial-mask-hashes.json", schedule.sam_hashes)
            raise
        finally:
            log = work / "stage-events.jsonl"
            if log.exists():
                shutil.copyfile(log, directory / "stage-events.jsonl")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("interleaved", "staged"), nargs="?", default="staged",
                        help="Scene scheduling mode (default: staged)")
    parser.add_argument("run_name", help="Fresh result subdirectory under scene-schedule")
    args = parser.parse_args()
    if Path(args.run_name).name != args.run_name or args.run_name in (".", ".."):
        parser.error("Use a single new directory name")
    directory = OUT / "scene-schedule" / args.run_name
    directory.mkdir(parents=True, exist_ok=False)
    run(args.mode, directory)
