"""Apply explicit FP16 to weighted Conv/Gemm/MatMul islands in one static FP32 ONNX graph."""
import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import time


def digest(path):
    fingerprint = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 << 20), b""):
            fingerprint.update(block)
    return fingerprint.hexdigest()


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def convert(folder, report):
    import numpy as np
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    source = folder / "model.onnx"
    model = onnx.load(source)
    graph = model.graph
    initializers = {value.name: value for value in graph.initializer}
    half_names = {}
    histogram = Counter()
    skipped = Counter()
    rewritten = []
    for index, node in enumerate(graph.node):
        # Every supported weighted op has invariant float types for its inputs and
        # single output. Constant second operands distinguish learnt weights from
        # activation-activation attention products, geometry and dynamic masks.
        if node.op_type not in ("Conv", "Gemm", "MatMul") or len(node.output) != 1:
            rewritten.append(node)
            continue
        weight = initializers.get(node.input[1])
        if weight is None or weight.data_type != TensorProto.FLOAT or "bbox_embed" in node.name.lower():
            skipped[node.op_type] += 1
            rewritten.append(node)
            continue
        local_constants = [initializers[name] for name in node.input if name in initializers]
        if any(val.data_type != TensorProto.FLOAT for val in local_constants):
            raise ValueError(f"Unexpected non-float constant in {node.name}")
        for val in local_constants:
            if val.name in half_names:
                continue
            data = numpy_helper.to_array(val).astype(np.float16)
            if not np.isfinite(data).all():
                raise ValueError(f"Non-finite half-precision parameter: {val.name}")
            half_names[val.name] = val.name + "__explicit_fp16"
            graph.initializer.append(numpy_helper.from_array(data, half_names[val.name]))
        for i, name in enumerate(node.input):
            if not name:
                continue
            if name in half_names:
                node.input[i] = half_names[name]
            else:
                half = f"vespa_fp16_in_{index}_{i}"
                rewritten.append(helper.make_node("Cast", [name], [half], name=half, to=TensorProto.FLOAT16))
                node.input[i] = half
        original_output = node.output[0]
        half_output = f"vespa_fp16_out_{index}"
        node.output[0] = half_output
        rewritten.append(node)
        rewritten.append(helper.make_node("Cast", [half_output], [original_output],
                                          name=f"vespa_restore_fp32_{index}", to=TensorProto.FLOAT))
        histogram[node.op_type] += 1
    if not histogram:
        raise ValueError("No weighted FP32 operations selected")
    del graph.node[:]
    graph.node.extend(rewritten)
    # Keep originals used elsewhere or exposed as graph inputs/outputs.
    used = {name for node in graph.node for name in node.input}
    used.update(value.name for value in list(graph.output) + list(graph.input))
    for index in reversed(range(len(graph.initializer))):
        if graph.initializer[index].name in half_names and graph.initializer[index].name not in used:
            del graph.initializer[index]
    target = folder / "model-fp16.onnx"
    onnx.save(model, target)
    onnx.checker.check_model(str(target))
    save(report / "conversion.json", {"fp32_source_sha256": digest(source),
         "mixed_onnx_sha256": digest(target), "weighted_ops_lowered": dict(histogram),
         "retained_dynamic_or_excluded_ops": dict(skipped), "half_initializers": len(half_names),
         "io": {v.name: v.type.tensor_type.elem_type for v in list(graph.input) + list(graph.output)}})
    print("converted", folder, dict(histogram), flush=True)


def build(folder, report, cache_dir):
    import tensorrt as trt

    log = trt.Logger(trt.Logger.WARNING)
    builder = trt.Builder(log)
    network = builder.create_network(0)
    parser = trt.OnnxParser(network, log)
    if not parser.parse_from_file(str(folder / "model-fp16.onnx")):
        raise ValueError([str(parser.get_error(i)) for i in range(parser.num_errors)])
    config = builder.create_builder_config()
    config.profiling_verbosity = trt.ProfilingVerbosity.DETAILED
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 4 << 30)
    if hasattr(trt.BuilderFlag, "TF32"):
        config.clear_flag(trt.BuilderFlag.TF32)
    cache_path = cache_dir / "timing-fp16.cache"
    previous = [cache_path, cache_dir / "fp32.timingcache", Path("/scratch/tenclass-fp32.timingcache")]
    seed = next((p for p in previous if p.is_file()), None)
    cache = config.create_timing_cache(seed.read_bytes() if seed else b"")
    if config.set_timing_cache(cache, False) is False:
        raise ValueError(f"TensorRT timing cache incompatible: {seed}")
    start = time.perf_counter()
    blob = builder.build_serialized_network(network, config)
    if blob is None:
        raise RuntimeError("TensorRT returned an empty mixed precision engine")
    seconds = time.perf_counter() - start
    engine_path = folder / "model-fp16.engine"
    with engine_path.open("wb") as handle:
        handle.write(blob)
    cache_path.write_bytes(bytes(config.get_timing_cache().serialize()))
    runtime = trt.Runtime(log)
    engine = runtime.deserialize_cuda_engine(blob)
    inspection = engine.create_engine_inspector().get_engine_information(trt.LayerInformationFormat.JSON)
    with gzip.open(report / "inspector.json.gz", "wt", encoding="utf-8") as handle:
        handle.write(inspection)
    layers_obj = json.loads(inspection)
    layers = layers_obj.get("Layers", []) if isinstance(layers_obj, dict) else layers_obj
    half = [layer.get("Name", "") for layer in layers if isinstance(layer, dict)
            and any("half" in str(binding).lower() or "fp16" in str(binding).lower()
                    for binding in layer.get("Inputs", []) + layer.get("Outputs", []))]
    save(report / "engine.json", {"sha256": digest(engine_path), "build_seconds": seconds,
         "size_bytes": engine_path.stat().st_size, "trt": trt.__version__, "layers": len(layers),
         "timing_cache_seed": str(seed) if seed else None,
         "layers_with_fp16_io": len(half), "fp16_examples": half[:5],
         "bindings": {engine.get_tensor_name(i): str(engine.get_tensor_dtype(engine.get_tensor_name(i)))
                      for i in range(engine.num_io_tensors)}})
    print("built", engine_path, seconds, "layers with FP16 I/O:", len(half), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("convert", "build", "both"))
    parser.add_argument("family", choices=("full", "split"))
    parser.add_argument("buckets", nargs="+", choices=("prefix", "len4", "len5", "len7"))
    args = parser.parse_args()
    root = Path("/scratch") if args.family == "full" else Path("/scratch/split")
    for bucket in args.buckets:
        folder = root / bucket
        report = Path("/out/precision") / args.family / bucket
        report.mkdir(parents=True, exist_ok=True)
        if args.phase in ("convert", "both"):
            convert(folder, report)
        if args.phase in ("build", "both"):
            build(folder, report, root)
