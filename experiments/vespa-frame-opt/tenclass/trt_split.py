"""Partition the static Grounding DINO graph at the three outputs of its Swin backbone."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

SCRATCH = Path("/scratch")
SPLIT = SCRATCH / "split"
AUDIT = Path("/out/split-build")


def record(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    temp.replace(path)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def trace(outputs, producers, stop=()):
    pending = list(outputs)
    values, nodes = set(), set()
    while pending:
        value = pending.pop()
        if not value or value in values:
            continue
        values.add(value)
        if value in stop or value not in producers:
            continue
        index, node = producers[value]
        nodes.add(index)
        pending.extend(node.input)
    return values, nodes


def signature(graph, ids, weights, original, boundary):
    """Hash topology, operation attributes and actual weights without exporter-generated names."""
    import onnx
    lookup = {"pixel_values": b"pixel_values", "": b""}
    tensors = {t.name: t for t in graph.initializer}
    for name in weights:
        t = tensors[name]
        data = t.raw_data if t.HasField("raw_data") else onnx.numpy_helper.to_array(t, base_dir=str(original.parent)).tobytes()
        h = hashlib.sha256(str((t.data_type, tuple(t.dims))).encode())
        h.update(data)
        lookup[name] = h.digest()
    for i in sorted(ids):
        n = graph.node[i]
        h = hashlib.sha256((n.domain+"/"+n.op_type).encode())
        for attr in sorted(n.attribute, key=lambda a: a.name):
            h.update(hashlib.sha256(attr.SerializeToString()).digest())
        for x in n.input:
            h.update(lookup[x])
        for j, y in enumerate(n.output):
            lookup[y] = hashlib.sha256(h.digest()+str(j).encode()).digest()
    return hashlib.sha256(b"".join(lookup[x] for x in boundary)).hexdigest()


def export_graph(original, nodes, inputs, outputs, weights, aliases, target, expose=None):
    import onnx
    from onnx import helper
    graph = helper.make_graph([], target.parent.name, inputs, outputs)
    for i in sorted(nodes):
        n = graph.node.add()
        n.CopyFrom(original.graph.node[i])
        for j, old in enumerate(n.input):
            if old in aliases:
                n.input[j] = aliases[old]
    for t in original.graph.initializer:
        if t.name in weights:
            graph.initializer.append(t)
    for source, name in (expose or {}).items():
        graph.node.append(helper.make_node("Identity", [source], [name]))
    model = helper.make_model(graph, opset_imports=list(original.opset_import), producer_name="vespa-swin-partition")
    model.ir_version = original.ir_version
    model.functions.extend(original.functions)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="partition-", dir=target.parent) as tmp:
        tmp = Path(tmp)
        out = tmp / target.name
        onnx.save_model(model, str(out), save_as_external_data=True, all_tensors_to_one_file=True,
                        location="weights.bin", size_threshold=1024)
        onnx.checker.check_model(str(out))
        if (tmp/"weights.bin").exists():
            os.replace(tmp/"weights.bin", target.parent/"weights.bin")
        os.replace(out, target)


def split(length, original=None, dry=False):
    import onnx
    from onnx import helper, TensorProto
    start = time.perf_counter()
    original = original or SCRATCH / f"len{length}" / "model.onnx"
    model = onnx.load(str(original),load_external_data=True)
    graph = model.graph
    producers = {y:(i,n) for i,n in enumerate(graph.node) for y in n.output}
    ws = {w.name:w for w in graph.initializer}
    images = next(v for v in graph.input if v.name=="pixel_values")
    dims = [d.dim_value for d in images.type.tensor_type.shape.dim]
    batch,channels,height,width = dims
    if channels != 3 or not all(dims):
        raise ValueError(f"Non-static input image shape {dims}")
    features = {}
    for n in graph.node:
        if n.op_type == "Conv" and (m:=re.search(r"/input_proj_vision\.(\d+)/", n.name)):
            level = int(m[1])
            features[level] = (n.input[0], ws[n.input[1]].dims[1])
    if set(features)!=set(range(4)) or features[2][0]!=features[3][0]:
        raise ValueError(f"Unexpected Grounding DINO vision projection inputs: {features}")
    sources = [features[i][0] for i in range(3)]
    if len(set(sources))!=3:
        raise ValueError("Expected three distinct Swin feature maps.")
    aliases = {name:f"swin_stage{i+2}" for i,name in enumerate(sources)}
    boundaries = []
    for i,name in enumerate(sources):
        stride = 8 << i
        dimensions = [batch, int(features[i][1]), (height+stride-1)//stride, (width+stride-1)//stride]
        boundaries.append(helper.make_tensor_value_info(aliases[name],TensorProto.FLOAT,dimensions))
    prefix_values,prefix = trace(sources,producers)
    suffix_values,suffix = trace([x.name for x in graph.output],producers,set(sources))
    prefix_w, suffix_w = set(ws)&prefix_values, set(ws)&suffix_values
    pinputs = [v for v in graph.input if v.name in prefix_values]
    sinputs = [v for v in graph.input if v.name in suffix_values]
    if {x.name for x in pinputs}!={"pixel_values"} or {x.name for x in sinputs}!={"pixel_mask","input_ids","attention_mask","token_type_ids"}:
        raise ValueError("Partition retained unexpected model inputs")
    if prefix&suffix or prefix_w&suffix_w:
        raise ValueError("Detected recomputation or shared weights across the split")
    fp = signature(graph,prefix,prefix_w,original,sources)
    summary = dict(length=length, image_shape=dims, source_onnx_sha256=digest(original), prefix_fingerprint=fp,
                   boundary=[dict(tensor=b.name,source=s,dtype="float32",shape=[d.dim_value for d in b.type.tensor_type.shape.dim]) for s,b in zip(sources,boundaries)],
                   prefix_nodes=len(prefix), suffix_nodes=len(suffix), shared_nodes=0,shared_initializers=0,
                   prefix_initializers=len(prefix_w),suffix_initializers=len(suffix_w),
                   prefix_model_inputs=[x.name for x in pinputs],suffix_model_inputs=[x.name for x in sinputs],
                   prefix_ops=dict(Counter(graph.node[i].op_type for i in prefix)),
                   suffix_ops=dict(Counter(graph.node[i].op_type for i in suffix)))
    if dry:
        print(json.dumps(summary))
        return
    if batch!=6: raise ValueError(f"Expected six cameras, got {batch}")
    prefix_meta=SPLIT/"prefix"/"partition.json"
    if prefix_meta.exists():
        old=json.loads(prefix_meta.read_text())
        if (old["prefix_fingerprint"]!=fp or [b["shape"] for b in old["boundary"]]!=[b["shape"] for b in summary["boundary"]]):
            raise ValueError("Prefix differs across the prompt lengths; cannot share features")
    else:
        # Expose canonical output binding names without renaming Swin's internal values.
        export_graph(model,prefix,pinputs,boundaries,prefix_w,{},SPLIT/"prefix"/"model.onnx", expose=aliases)
        record(prefix_meta, summary)
    export_graph(model,suffix,[*sinputs,*boundaries],list(graph.output),suffix_w,aliases,SPLIT/f"len{length}"/"model.onnx")
    summary["split_elapsed_seconds"]=time.perf_counter()-start
    record(AUDIT/f"split-len{length}.json",summary)
    print("Partition",length,"prefix:",len(prefix),"suffix:",len(suffix), "fingerprint:",fp,flush=True)


def build(part, precision):
    import tensorrt as trt
    d=SPLIT/part
    stem="model" if precision=="fp32" else "model-fp16"
    logger=trt.Logger(trt.Logger.WARNING)
    builder=trt.Builder(logger)
    network=builder.create_network(0)
    parser=trt.OnnxParser(network,logger)
    if not parser.parse_from_file(str(d/(stem+".onnx"))):
        raise RuntimeError([str(parser.get_error(i)) for i in range(parser.num_errors)])
    config=builder.create_builder_config()
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 4 << 30)
    if hasattr(trt.BuilderFlag,"TF32"):
        config.clear_flag(trt.BuilderFlag.TF32)
    config.profiling_verbosity=trt.ProfilingVerbosity.DETAILED
    cache_path=SPLIT/f"{precision}.timingcache"
    seed=cache_path if cache_path.exists() else SCRATCH/f"tenclass-{precision}.timingcache"
    initial=seed.read_bytes() if seed.exists() else b""
    cache=config.create_timing_cache(initial)
    if not config.set_timing_cache(cache,False):
        raise RuntimeError("Could not set calibrated timing cache")
    start=time.perf_counter()
    blob=builder.build_serialized_network(network,config)
    if blob is None: raise RuntimeError(f"Failed to build {part} {precision}")
    elapsed=time.perf_counter()-start
    cache_path.write_bytes(bytes(config.get_timing_cache().serialize()))
    temp=d/(stem+".engine.tmp")
    with temp.open("wb") as f: f.write(blob)
    p=d/(stem+".engine"); temp.replace(p)
    record(AUDIT/f"build-{part}-{precision}.json",dict(part=part,precision=precision,workspace_bytes=4<<30,
           build_seconds=elapsed,onnx_sha256=digest(d/(stem+".onnx")),engine_sha256=digest(p),bytes=p.stat().st_size,
           input_timing_cache_bytes=len(initial),output_timing_cache_bytes=cache_path.stat().st_size,
           source_weight_file_sha256=digest(d/"weights.bin") if (d/"weights.bin").exists() else None))
    print("Engine",part,precision,elapsed,flush=True)


def SplitRuntime(lengths, precision):
    import sys
    services = Path("/project/services")
    if not services.is_dir():
        services = Path(__file__).resolve().parents[3] / "ai-server" / "services"
    sys.path.insert(0, str(services))
    from grounding_trt_runtime import SplitRuntime as ServingRuntime
    runtime = ServingRuntime(lengths, precision, SPLIT)
    record(AUDIT / f"runtime-{precision}.json", runtime.metadata)
    return runtime


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="phase",required=True)
    p=sub.add_parser("split")
    p.add_argument("length",type=int,choices=(4,5,7))
    p.add_argument("--source",type=Path)
    p.add_argument("--dry",action="store_true")
    p=sub.add_parser("build")
    p.add_argument("part",nargs="+",choices=("prefix","len4","len5","len7"))
    p.add_argument("--precision",choices=("fp32","fp16"),default="fp32")
    a=parser.parse_args()
    if a.phase=="split": split(a.length,a.source,a.dry)
    else:
        for part in a.part: build(part,a.precision)

