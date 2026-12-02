"""Collect the Spring and AI CloudWatch events for selected frame, job and run IDs."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from uuid import UUID


def read(group, begin, end, profile):
    response = subprocess.run([
        "aws","logs","filter-log-events","--log-group-name","/drivescene/ds2l/"+group,
        "--start-time",str(begin),"--end-time",str(end),"--filter-pattern","%VESPA%",
        "--profile",profile,"--region","ap-northeast-2","--output","json","--no-cli-pager"],
        capture_output=True,check=True)
    return json.loads(response.stdout)["events"]


def matches(line, frame_ids, job_ids, run_ids):
    frame = re.search(r"\bframe=(\d+)\b",line)
    job = re.search(r"\bjob=(\d+)\b",line)
    run = re.search(r"\brun[= ]([a-f0-9-]{36})\b", line)
    return bool((frame and int(frame[1]) in frame_ids)
                or (job and int(job[1]) in job_ids) or (run and run[1] in run_ids))


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",required=True,help="ISO timestamp including UTC offset")
    parser.add_argument("--end",help="ISO timestamp including UTC offset")
    parser.add_argument("--frames",nargs="*",type=int,default=[])
    parser.add_argument("--jobs",nargs="*",type=int,default=[])
    parser.add_argument("--runs",nargs="*",type=UUID,default=[])
    parser.add_argument("--profile",default="ds2l-seoul")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    begin=datetime.fromisoformat(args.start)
    end=datetime.fromisoformat(args.end) if args.end else datetime.now(timezone.utc)
    run_ids = {str(run) for run in args.runs}
    if begin.tzinfo is None or end.tzinfo is None or end<=begin or not (args.frames or args.jobs or run_ids):
        parser.error("provide a time interval with offsets and at least one frame, job or run ID")
    events=[]
    for group in ("app","ai"):
        for event in read(group,int(begin.timestamp()*1000),int(end.timestamp()*1000),args.profile):
            text=event["message"]
            marker=re.search(r"\[VESPA(?:_FRAME|_STAGE|_NATIVE_SCENE)?\]|VESPA run ",text)
            if marker and matches(text,args.frames,args.jobs,run_ids):
                events.append(dict(at=datetime.fromtimestamp(event["timestamp"]/1000,timezone.utc).isoformat(),
                                   service=group,message=text[marker.start():].strip()))
    events.sort(key=lambda row:row["at"])
    args.output.write_text("".join(json.dumps(e,ensure_ascii=False)+"\n" for e in events),encoding="utf-8")
    print(f"Saved {len(events)} matching events")
