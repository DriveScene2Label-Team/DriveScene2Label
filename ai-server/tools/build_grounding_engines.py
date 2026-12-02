"""Build the four exported mixed-FP16 Grounding DINO graphs on the serving GPU."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
from gpu_lock import device_lock

MODEL = "IDEA-Research/grounding-dino-base"
REVISION = "12bdfa3120f3e7ec7b434d90674b3396eccf88eb"
TRT_VERSION = "11.4.0.106"
GRAPHS = {
    "prefix": "79c62a9e859b33af23545a81924ba96d0aa6ec48812fd1e524aa45ce510ad9f5",
    "len4": "a1ab1078cbabedaf9bed607c84944a653a9d9175d68ddeabdde2092e433504dc",
    "len5": "c4c6c51d24934c5c1501e136e9989e4cef9253aff79f2897cc3a95f97d57e284",
    "len7": "d19e39de71bd90efad0c23fe121b1b8df86cd90022c806bae24a5c07ecc39128",
}


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def build_part(trt, logger, source, target, cache_file):
    begin = time.monotonic()
    builder = trt.Builder(logger)
    network = builder.create_network(0)
    parser = trt.OnnxParser(network, logger)
    if not parser.parse_from_file(str(source)):
        raise ValueError([str(parser.get_error(i)) for i in range(parser.num_errors)])
    config = builder.create_builder_config()
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 4 << 30)
    if hasattr(trt.BuilderFlag, "TF32"):
        config.clear_flag(trt.BuilderFlag.TF32)
    cache = config.create_timing_cache(cache_file.read_bytes() if cache_file.exists() else b"")
    if not config.set_timing_cache(cache, False):
        raise ValueError("Incompatible build timing cache")
    blob = builder.build_serialized_network(network, config)
    if blob is None:
        raise RuntimeError(f"Failed to compile {source}")
    runtime = trt.Runtime(logger)
    engine = runtime.deserialize_cuda_engine(blob)
    if engine is None:
        raise RuntimeError(f"Cannot load {target} on this GPU")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".partial")
    with partial.open("wb") as handle:
        handle.write(blob)
    partial.replace(target)
    cache_file.write_bytes(bytes(config.get_timing_cache().serialize()))
    return dict(sha256=digest(target), bytes=target.stat().st_size,
                build_seconds=round(time.monotonic() - begin, 3))


def main():
    import tensorrt as trt
    import torch
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("graphs", type=Path)
    args.add_argument("output", type=Path, help="New directory for this build")
    args.add_argument("--reuse", action="store_true", help="Verify the installed engines and skip a completed build")
    options = args.parse_args()
    with device_lock():
        if trt.__version__ != TRT_VERSION:
            raise RuntimeError(f"Expected {TRT_VERSION}, found {trt.__version__}")
        options.output.mkdir(parents=True, exist_ok=True)
        manifest = options.output / "manifest.json"
        if manifest.exists():
            if options.reuse:
                saved = json.loads(manifest.read_text())
                if (saved["revision"] == REVISION and saved["tensorrt"] == trt.__version__
                        and saved["gpu"] == torch.cuda.get_device_name()
                        and saved["sm"] == list(torch.cuda.get_device_capability())
                        and all(saved["parts"][name]["graph_sha256"] == sha
                                and digest(options.output / name / "model-fp16.engine") == saved["parts"][name]["sha256"]
                                for name, sha in GRAPHS.items())):
                    print("Reusing verified TensorRT engines", manifest, flush=True)
                    return
            raise FileExistsError(f"Use a fresh build directory: {manifest}")
        metadata = dict(model=MODEL, revision=REVISION, tensorrt=trt.__version__,
                        gpu=torch.cuda.get_device_name(), sm=list(torch.cuda.get_device_capability()),
                        torch_cuda=torch.version.cuda, parts={})
        for name, checksum in GRAPHS.items():
            source = options.graphs / (name + ".onnx")
            if digest(source) != checksum:
                raise ValueError(f"Wrong ONNX checksum: {name}")
            print("Building", name, flush=True)
            row = build_part(trt, trt.Logger(trt.Logger.WARNING), source,
                             options.output / name / "model-fp16.engine", options.output / "timing.cache")
            metadata["parts"][name] = dict(graph_sha256=checksum, **row)
            print(name, json.dumps(row), flush=True)
        partial = manifest.with_suffix(".partial")
        partial.write_text(json.dumps(metadata, indent=2) + "\n")
        partial.replace(manifest)


if __name__ == "__main__":
    main()
