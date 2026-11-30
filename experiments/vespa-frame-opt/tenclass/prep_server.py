"""Launch a loopback-only Triton ensemble and exercise the real HTTP inference endpoint."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

import numpy as np

HERE=Path(__file__).resolve().parent
OUTPUT=Path("/out/prep-offload")
DIST=Path("/scratch/prep-packages/pytriton/tritonserver")
URL="http://127.0.0.1:18444"


class Client:
    def predict(self,jpegs):
        lengths=np.array([len(j) for j in jpegs],dtype="<i4")
        if len(lengths)!=6: raise ValueError("A frame requires six images")
        data=b"".join(int(n).to_bytes(4,"little")+j.tobytes() for n,j in zip(lengths,jpegs))
        header=json.dumps({"inputs":[{"name":"JPEG_FRAMES","shape":[6],"datatype":"BYTES",
                                    "parameters":{"binary_data_size":len(data)}}],
            "outputs":[{"name":"BOXES","parameters":{"binary_data":False}}]}).encode()
        request=Request(URL+"/v2/models/vespa_ensemble/infer",
                        data=header+data,
                        headers={"Content-Type":"application/octet-stream",
                                 "Inference-Header-Content-Length":str(len(header))})
        with urlopen(request,timeout=120) as resp:
            return json.loads(json.load(resp)["outputs"][0]["data"][0])


@contextmanager
def serve(label):
    out=OUTPUT/"server"
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vespa-models-") as d:
        repo=Path(d)/"repo"
        shutil.copytree(HERE/"ensemble",repo)
        (repo/"vespa_ensemble"/"1").mkdir(exist_ok=True)
        backends=Path(d)/"backends"
        python_backend=backends/"python"
        python_backend.mkdir(parents=True)
        for file in (DIST/"backends/python").iterdir():
            (python_backend/file.name).symlink_to(file)
        (python_backend/"triton_python_backend_stub").symlink_to(DIST/"python_backend_stubs/3.12/triton_python_backend_stub")
        env=os.environ.copy()
        env["PYTHONPATH"]=os.pathsep.join(dict.fromkeys([str(HERE),str(HERE.parent),*sys.path,env.get("PYTHONPATH","")]))
        env["VESPA_MODEL_PYTHON_PATH"]=env["PYTHONPATH"]
        env["LD_LIBRARY_PATH"]=os.pathsep.join(["/scratch/prep-packages/nvidia_pytriton.libs",
                                               "/usr/local/lib",env.get("LD_LIBRARY_PATH","")])
        args=[str(DIST/"bin/tritonserver"),"--model-repository="+str(repo),"--backend-directory="+str(backends),
              "--http-address=127.0.0.1","--http-port=18444","--allow-grpc=false","--allow-metrics=false",
              "--cuda-memory-pool-byte-size=0:536870912",
              "--model-control-mode=none","--disable-auto-complete-config","--exit-on-error=true",
              "--backend-config=python,shm-default-byte-size=16777216"]
        with (out/f"{label}-{time.time_ns()}.log").open("w") as log:
            process=subprocess.Popen(args,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(120):
                    if process.poll() is not None:
                        raise RuntimeError(f"Triton exited {process.returncode}, see {log.name}")
                    try:
                        with urlopen(URL+"/v2/models/vespa_ensemble/ready",timeout=1) as resp:
                            if resp.status==200: break
                    except OSError: pass
                    time.sleep(1)
                else: raise TimeoutError("Triton model readiness")
                with urlopen(URL+"/v2",timeout=5) as resp:
                    (out/"metadata.json").write_bytes(resp.read())
                yield
            finally:
                if process.poll() is None: process.terminate()
                try: process.wait(15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def bench():
    from prep_offload import encoded_views,record_case
    from trt_ten import config,load_views,save
    m=config()
    _,sensors=load_views(m)
    data=encoded_views([Path(m["dataset"])/s["file"] for s in sensors])
    client=Client()
    rows=[]
    for rep in range(4):
        started=time.perf_counter()
        boxes=client.predict(data)
        duration=time.perf_counter()-started
        row={"case":"triton","repeat":rep,"seconds":duration,"box_count":sum(map(len,boxes)),
             "cameras":[{"camera_index":i,"channel":s["channel"],"boxes":b,"count":len(b)}
                        for i,(s,b) in enumerate(zip(sensors,boxes))]}
        print("triton",rep,round(duration,4),row["box_count"],flush=True)
        if rep:
            rows.append(row)
            record_case("triton",rows)
        else: save(OUTPUT/"triton/warmup.json",row)


def load_curve():
    from prep_offload import encoded_views
    from trt_ten import config,save
    m=config()
    paths=[Path(m["dataset"])/s["file"] for s in m["sensors"] if s["channel"].startswith("CAM_")]
    images=encoded_views(paths)
    ref=json.loads((OUTPUT/"triton/events.jsonl").read_text().splitlines()[0])
    expected=[c["boxes"] for c in ref["cameras"]]
    client=Client()
    # The preceding warmup is outside all three windows. Each worker issues the
    # next request only after its previous response, including response parsing.
    assert client.predict(images)==expected
    def one(_):
        start=time.perf_counter()
        result=client.predict(images)
        stop=time.perf_counter()
        if result!=expected: raise ValueError("Load test returned a different detection")
        return stop-start
    curve=[]
    for concurrency in (1,2,4):
        count=12
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            start=time.perf_counter()
            seconds=list(pool.map(one,range(count)))
            wall=time.perf_counter()-start
        row={"concurrency":concurrency,"requests":count,"wall_seconds":wall,"completed_rps":count/wall,
             "p50_seconds":float(np.percentile(seconds,50)),"p95_seconds":float(np.percentile(seconds,95)),
             "request_seconds":seconds}
        curve.append(row)
        save(OUTPUT/"server/load.json",{"boundary":"Loopback JPEG input through ten-class 2D boxes; one GPU instance; identical frame; closed loop.",
                                        "rows":curve})
        print("Load",concurrency,row["completed_rps"],row["p50_seconds"],row["p95_seconds"],flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["bench","live","suite","load"])
    p.add_argument("--after",type=Path)
    args=p.parse_args()
    if args.after:
        deadline=time.monotonic()+900
        while time.monotonic()<deadline:
            try: rc=json.loads(args.after.read_text()).get("returncode")
            except (FileNotFoundError,json.JSONDecodeError): rc=None
            if rc==0: break
            if rc is not None: raise RuntimeError(f"Earlier validation exited {rc}")
            time.sleep(2)
        else: raise TimeoutError(str(args.after))
    with serve(args.action):
        if args.action=="bench": bench()
        elif args.action=="load": load_curve()
        elif args.action=="suite":
            from prep_checks import execute
            from prep_offload import live
            bench()
            execute("replay-triton","downstream.py","--root",str(OUTPUT),"--meta","/old/vision-final","--case","triton")
            live("triton")
            execute("ground-truth-all","gt_frame.py","--root",str(OUTPUT),"--out",str(OUTPUT/"gt"),
                    "--cases","reference","mask","dali","triton")
            load_curve()
        else:
            from prep_offload import live
            live("triton")
