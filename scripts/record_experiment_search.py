"""Record local CLIP index progress and verify one actual search per registered archive."""
import argparse
import datetime
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path


def monitor(args):
    url=f"http://127.0.0.1:{args.port}"
    def get(path):
        with urllib.request.urlopen(url+"/api"+path,timeout=180) as response:
            return json.load(response)
    previous={}
    verified=set()
    if args.log.exists():
        for line in args.log.read_text(encoding="utf-8").splitlines():
            row=json.loads(line)
            if row["event"]=="search_verified": verified.add(row["archive"])
    with args.log.open("a",encoding="utf-8") as out:
        def record(name,event,**fields):
            row={"utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"scope":"local_cpu_clip",
                 "archive":name,"event":event,**fields}
            print(json.dumps(row),file=out,flush=True)
            if event!="index_status" or fields["status"] in ("FAILED","COMPLETED"):
                print(name,event,fields,flush=True)
        while len(verified)<args.expected:
            for entry in get("/datasets/library"):
                name=entry["name"]
                if name in verified: continue
                did=entry["id"]
                idx=get(f"/datasets/{did}/search-index")
                state=(idx["status"],idx["indexedImages"],idx["totalImages"])
                if previous.get(did)!=state:
                    record(name,"index_status",status=state[0],indexed=state[1],total=state[2])
                    previous[did]=state
                if state[0]=="FAILED":
                    raise RuntimeError(f"{name}: {idx['errorMessage']}")
                if state[0]!="COMPLETED" or state[1]!=state[2] or not state[2]: continue
                query="street with buildings"
                start=time.monotonic()
                native=not entry["version"].startswith("v1.0-")
                if native:
                    results=get(f"/datasets/{did}/camera-frames/search?"+urllib.parse.urlencode({"q":query,"limit":1}))
                    hit=results[0]["imagePath"]
                    href=f"/datasets/{did}/frames"
                else:
                    results=get("/search/scenes?"+urllib.parse.urlencode({"q":query,"datasetId":did,"k":1}))["scenes"]
                    hit=results[0].get("sceneName",results[0].get("name"))
                    href=f"/scenes?dataset={did}"
                if not hit: raise ValueError(f"{name}: empty search result")
                record(name,"search_verified",indexed=state[1],query=query,first_result=hit,
                       response_seconds=round(time.monotonic()-start,3),url=url+href)
                verified.add(name)
            if len(verified)<args.expected: time.sleep(15)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log",type=Path)
    parser.add_argument("--port",type=int,default=18468)
    parser.add_argument("--expected",type=int,default=6)
    monitor(parser.parse_args())
