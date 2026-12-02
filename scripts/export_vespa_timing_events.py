"""Export stage timings or the final 8class prediction JSON for one completed VESPA run."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import time
from uuid import UUID


def export(args):
    def aws(*cmd):
        raw=subprocess.check_output(["aws","ssm",*cmd,"--profile",args.profile,"--region","ap-northeast-2",
                                     "--output","json","--no-cli-pager"])
        return json.loads(raw)
    # Only the validated run UUID enters the on-instance path. No image or dataset payload is exported.
    setup=f"""from pathlib import Path
import json,base64,gzip,hashlib
run=Path('/results')/'{args.run}'
source=run/'stage-events.jsonl'
if '{args.kind}' == 'predictions':
    source, = run.glob('outs/vlm/*/#out_labels/*_8class.json')
raw=source.read_bytes()
packed=gzip.compress(raw,compresslevel=3,mtime=0)
"""
    def request(emit):
        command='set -eu\nai=$(docker ps -q --filter label=com.amazonaws.ecs.container-name=ai)\ntest -n "$ai"\ndocker exec -i "$ai" python - <<\'EVENTS\'\n'+setup+emit+'\nEVENTS'
        response=aws("send-command","--instance-ids",args.instance,"--document-name","AWS-RunShellScript",
                     "--comment","Export VESPA stage timings","--parameters",json.dumps({"commands":[command]}))
        cid=response["Command"]["CommandId"]
        for _ in range(35):
            time.sleep(2)
            response=aws("get-command-invocation","--instance-id",args.instance,"--command-id",cid)
            if response["Status"]=="Success":
                return response["StandardOutputContent"].strip()
            if response["Status"] not in ("Pending","InProgress","Delayed"):
                raise RuntimeError(response["Status"]+" "+response["StandardErrorContent"][-400:])
        raise TimeoutError(cid)
    digest,length=json.loads(request('print(json.dumps([hashlib.sha256(raw).hexdigest(),len(packed)]))'))
    chunk=12500
    def piece(offset):
        return base64.b64decode(request(f'print(base64.b64encode(packed[{offset}:{offset+chunk}]).decode())'),validate=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        raw=gzip.decompress(b"".join(pool.map(piece,range(0,length,chunk))))
    if hashlib.sha256(raw).hexdigest()!=digest:
        raise ValueError("Stage log checksum mismatch")
    if args.kind == "stages":
        rows=[json.loads(line) for line in raw.splitlines()]
        if not rows or any(r.get("run_id")!=str(args.run) for r in rows):
            raise ValueError("Stage log run identity mismatch")
        counts = {"rows": len(rows)}
    else:
        payload = json.loads(raw)
        frames = payload["results"]
        if payload["mapping_name"] != "8class" or not frames or any(
                box["sample_token"] != token for token, boxes in frames.items() for box in boxes):
            raise ValueError("Invalid final predictions")
        counts = {"frames": len(frames), "boxes": sum(map(len, frames.values()))}
    args.out.write_bytes(raw)
    print(json.dumps({"run_id":str(args.run), **counts, "bytes":len(raw),"sha256":digest}))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance",required=True)
    parser.add_argument("--profile",default="ds2l-seoul")
    parser.add_argument("--run",type=UUID,required=True)
    parser.add_argument("--kind",choices=("stages", "predictions"),default="stages")
    parser.add_argument("--out",type=Path,required=True)
    export(parser.parse_args())
