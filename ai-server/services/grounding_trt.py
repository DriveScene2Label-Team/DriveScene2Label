"""Select the six-camera Grounding DINO engine before VESPA runs SAM and 3D labeling."""
from contextlib import ExitStack
import json
from pathlib import Path
from unittest.mock import patch

MODEL = "IDEA-Research/grounding-dino-base"
REVISION = "12bdfa3120f3e7ec7b434d90674b3396eccf88eb"
CLASSES = {"car", "truck", "bus", "trailer", "excavator", "pedestrian",
           "motorcycle", "bicycle", "barrier", "traffic cone"}
CHANNELS = {"CAM_FRONT", "CAM_FRONT_LEFT", "CAM_FRONT_RIGHT", "CAM_BACK",
            "CAM_BACK_LEFT", "CAM_BACK_RIGHT"}


def fallback_reason(frames, config):
    if config["detector"] != MODEL or not config["class_names"] or not set(config["class_names"]) <= CLASSES:
        return "detector_or_prompts"
    for frame in frames:
        if set(frame.camera_imgs) != CHANNELS:
            return "camera_layout"
        if any(image.shape != (900, 1600, 3) for image in frame.camera_imgs.values()):
            return "camera_resolution"
    return None


class Detector:
    def __init__(self, directory, classes):
        import tensorrt
        import torch
        from grounding_trt_runtime import SplitRuntime
        from transformers import AutoImageProcessor, AutoTokenizer
        from transformers.pipelines.zero_shot_object_detection import ZeroShotObjectDetectionPipeline

        metadata = json.loads((directory / "manifest.json").read_text())
        if (metadata["model"] != MODEL or metadata["revision"] != REVISION
                or metadata["tensorrt"] != tensorrt.__version__
                or metadata["sm"] != list(torch.cuda.get_device_capability())
                or metadata["gpu"] != torch.cuda.get_device_name()):
            raise ValueError("TensorRT engine manifest is incompatible with this detector or GPU")
        options = dict(revision=REVISION, local_files_only=True)
        tokenizer = AutoTokenizer.from_pretrained(MODEL, **options)
        self.processor = AutoImageProcessor.from_pretrained(MODEL, **options)
        self.prompts = {}
        for label in classes:
            token = tokenizer(label + ".", return_tensors="pt")
            self.prompts[label + "."] = {k: token[k].repeat(6, 1).contiguous()
                                         for k in ("input_ids", "token_type_ids", "attention_mask")}
        lengths = {tokens["input_ids"].shape[1] for tokens in self.prompts.values()}
        self.runtime = SplitRuntime(sorted(lengths), "fp16", directory)
        for key, info in self.runtime.metadata["engines"].items():
            part = key if key == "prefix" else "len" + key
            if info["sha256"] != metadata["parts"][part]["sha256"]:
                raise ValueError(f"Wrong TensorRT engine checksum for {part}")
        self.post = ZeroShotObjectDetectionPipeline.__new__(ZeroShotObjectDetectionPipeline)
        self.post.framework = "pt"
        self.post.image_processor = self.processor

    def predict(self, views, threshold):
        import cv2
        from PIL import Image
        import torch
        images = [Image.fromarray(cv2.cvtColor(view, cv2.COLOR_BGR2RGB)) for view in views]
        # For six identical source sizes the HF processor pads to that batch's own maximum.
        with torch.inference_mode():
            processor = self.processor
            unpadded = (type(processor).__name__ == "GroundingDinoImageProcessor" and processor.do_pad
                        and getattr(processor, "pad_size", None) is None)
            if unpadded:
                batch = processor(images, do_pad=False, return_tensors="pt")
                unpadded = tuple(batch["pixel_values"].shape) == self.runtime.prefix.inputs["pixel_values"][0]
            if not unpadded:
                batch = processor(images, return_tensors="pt")
            self.runtime.begin({"pixel_values": batch["pixel_values"]} if unpadded else batch, unpadded=unpadded)
            raw = [(label, self.runtime.predict(tokens["input_ids"].shape[1], tokens))
                   for label, tokens in self.prompts.items()]
            output = []
            for idx, view in enumerate(views):
                size = torch.tensor([view.shape[:2]], dtype=torch.int32)
                chunks = [{"candidate_label": label, "target_size": size, "is_last": j == len(raw) - 1,
                           **{name: value[idx:idx + 1] for name, value in tensors.items()}}
                          for j, (label, tensors) in enumerate(raw)]
                output.append(self.post.postprocess(chunks, threshold=threshold))
            return output


def configure(module, grounding_sam, directory, timer, trace=None):
    original = module.generate_segmentation_masks

    def segment(scene, config, out_dir):
        frames = [f for idx, f in enumerate(scene.frames) if f.is_sample
                  and not (out_dir / f"{scene.name}_{idx}.npz").exists()]
        if not frames:
            timer.emit("grounding_backend", "selected", backend="segmentation_cache")
            return original(scene, config, out_dir)
        reason = fallback_reason(frames, config)
        if reason:
            timer.emit("grounding_backend", "selected", backend="pytorch", reason=reason)
            return original(scene, config, out_dir)
        if not (Path(directory) / "manifest.json").is_file():
            timer.emit("grounding_backend", "selected", backend="pytorch", reason="engine_build_pending")
            return original(scene, config, out_dir)
        with timer.stage("tensorrt_engine_load"):
            detector = Detector(Path(directory), config["class_names"])
        timer.emit("grounding_backend", "selected", backend="tensorrt_split_fp16", batch=6,
                   schedule="detect_all_then_sam", frames=len(frames),
                   engines={key: value["sha256"] for key, value in detector.runtime.metadata["engines"].items()})
        boxes = {}
        for frame in frames:
            views = list(frame.camera_imgs.values())
            with timer.stage("grounding_tensorrt_batch"):
                results = detector.predict(views, config["det_threshold"])
            if len(views) != len(results):
                raise RuntimeError("Incomplete six-camera detection batch")
            for view, detections in zip(views, results):
                if id(view) in boxes:
                    raise RuntimeError("Camera image reused across keyframes")
                boxes[id(view)] = detections
        # Release TensorRT's workspace before SAM allocates activations.
        del detector
        import torch
        torch.cuda.empty_cache()

        def lookup(image, _model, classes, threshold):
            if classes != config["class_names"] or threshold != config["det_threshold"]:
                raise ValueError("Grounding prompts changed after batch inference")
            detections = boxes.pop(id(image))
            if trace is not None:
                import hashlib
                with trace.open("a", encoding="utf-8") as stream:
                    print(json.dumps(dict(mode="tensorrt_split_fp16", image_sha256=hashlib.sha256(image.tobytes()).hexdigest(),
                                          classes=classes, threshold=threshold, boxes=detections)), file=stream)
            return detections

        with ExitStack() as scope:
            scope.enter_context(patch.object(grounding_sam._VlmDetectorSingleton, "get_model_instance",
                                             staticmethod(lambda _name: None)))
            scope.enter_context(patch.object(grounding_sam, "_vlm_detection", lookup))
            result = original(scene, config, out_dir)
        if boxes:
            raise RuntimeError("VESPA did not consume all cached camera detections")
        return result

    module.generate_segmentation_masks = segment
