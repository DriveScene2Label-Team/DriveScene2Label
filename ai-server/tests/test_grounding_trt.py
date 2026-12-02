from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
import grounding_trt as trt


def frame(channels):
    return SimpleNamespace(is_sample=True, camera_imgs={name: SimpleNamespace(shape=(900, 1600, 3)) for name in channels})


def test_single_camera_and_other_prompts_use_existing_detector():
    config = dict(detector=trt.MODEL, class_names=["car"])
    assert trt.fallback_reason([frame(["CAM_FRONT"])], config) == "camera_layout"
    assert trt.fallback_reason([frame(trt.CHANNELS)], {**config, "class_names": ["custom"]}) == "detector_or_prompts"
    assert trt.fallback_reason([frame(trt.CHANNELS)], config) is None


def test_all_frames_detected_before_sam_and_callbacks_restored(tmp_path, monkeypatch):
    class Model:
        def __init__(self, root, classes):
            self.runtime = SimpleNamespace(metadata={"engines": {}})
        def predict(self, images, threshold):
            order.append("detector")
            return [[id(im)] for im in images]

    order = []
    monkeypatch.setattr(trt, "Detector", Model)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=SimpleNamespace(empty_cache=lambda: None)))
    (tmp_path / "manifest.json").touch()
    original = lambda *args: None
    sam = SimpleNamespace(_vlm_detection=original, _VlmDetectorSingleton=SimpleNamespace(get_model_instance=original))
    config = dict(detector=trt.MODEL, class_names=["car"], det_threshold=0.3)

    def segment(scene, config, directory):
        for f in scene.frames:
            for im in f.camera_imgs.values():
                assert sam._vlm_detection(im, None, config["class_names"], config["det_threshold"]) == [id(im)]
                order.append("sam")
        return scene

    from contextlib import nullcontext
    module = SimpleNamespace(generate_segmentation_masks=segment)
    trt.configure(module, sam, tmp_path, SimpleNamespace(emit=Mock(), stage=lambda _: nullcontext()))
    scene = SimpleNamespace(name="test", frames=[frame(trt.CHANNELS), frame(trt.CHANNELS)])
    assert module.generate_segmentation_masks(scene, config, tmp_path) is scene
    assert order == ["detector"] * 2 + ["sam"] * 12
    assert sam._vlm_detection is original and sam._VlmDetectorSingleton.get_model_instance is original
