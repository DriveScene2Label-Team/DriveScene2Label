"""Per-image Grounding DINO optimizations for the serial VESPA detector."""
from contextlib import contextmanager
from functools import wraps
import hashlib
import json
from pathlib import Path

from grounding_probe import reuse_image_preprocessing


@contextmanager
def _detector_scope(detector, mode, class_names):
    """One serial VESPA detection call covers one camera image and all its prompts."""
    if mode == 'baseline' or (mode == 'backbone' and
            (detector.framework != 'pt' or detector.model.config.model_type != 'grounding-dino')):
        yield
        return

    with reuse_image_preprocessing(detector):
        if mode == 'reuse' or len(class_names) < 2:
            yield
            return
        model = detector.model
        backbone = getattr(getattr(model, 'model', None), 'backbone', None)
        if backbone is None or model.training or getattr(detector, '_batch_size', None) not in (None, 1):
            yield
            return

        # Each prompt receives the same pixels. Only the image backbone is independent of text.
        original = backbone.forward
        had_instance_override = 'forward' in vars(backbone)
        cached = None

        def image_forward(*args, **kwargs):
            nonlocal cached
            if cached is None:
                features, positions = original(*args, **kwargs)
                cached = tuple(features), tuple(positions)
            # The detector appends a scale to the position list on every forward.
            return list(cached[0]), list(cached[1])

        backbone.forward = image_forward
        try:
            yield
        finally:
            if had_instance_override:
                backbone.forward = original
            else:
                del backbone.forward


def configure_detection(module, mode, trace_path=None):
    if mode not in ('baseline', 'reuse', 'backbone'):
        raise ValueError('Unknown Grounding preprocessing mode')
    original = module._vlm_detection
    calls = 0
    trace = Path(trace_path) if trace_path else None
    if trace:
        trace.parent.mkdir(parents=True, exist_ok=True)
        trace.touch(exist_ok=False)

    @wraps(original)
    def detect(frame, vlm_detector, class_names, threshold):
        nonlocal calls
        with _detector_scope(vlm_detector, mode, class_names):
            result = original(frame, vlm_detector, class_names, threshold)
        calls += 1
        if trace:
            row = {'call':calls, 'mode':mode, 'image_sha256':hashlib.sha256(frame.tobytes()).hexdigest(),
                   'shape':list(frame.shape), 'classes':class_names, 'threshold':threshold, 'boxes':result}
            with trace.open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(row,allow_nan=False)+'\n')
        return result

    module._vlm_detection = detect
