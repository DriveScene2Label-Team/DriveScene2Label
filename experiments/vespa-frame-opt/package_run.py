"""Package one run, including the plotting sources and the raw evidence."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("run",type=Path)
    args=p.parse_args()
    root=args.run.resolve()
    bench=Path(__file__).resolve().parent
    archive_name="scene-0061-frame0-logs-and-graphs.zip"
    extensions={".md",".json",".jsonl",".csv",".log",".png",".svg",".py",".npz",".yaml",".txt",".ps1",".gz"}
    sources={("scripts/"+path.name):path for path in sorted(bench.glob("*.py"))}
    reference=bench.parent.parent/"DriveScene2Label"/"ai-server"
    for name in ("services/grounding_probe.py","services/grounding_runtime.py","services/vespa_runner.py","services/vespa_service.py","tools/probe_grounding_runtime.py"):
        sources["scripts/project-reference/"+name]=reference/name
    for file in ("tests/test_grounding_runtime.py","tests/test_vespa_wrapper.py"):
        sources["scripts/project-reference/"+file]=reference/file
    for file in ("compose.yml","compose.hybrid.yml",".env.hybrid.example"):
        sources["scripts/project-reference/config/"+file]=reference.parent/file
    manifest=json.loads((root/"vision-final"/"manifest.json").read_text())
    for display,path in {"run_vision.py":bench/"run_vision.py","vision_case.py":bench/"vision_case.py","grounding_probe.py":reference/"services/grounding_probe.py"}.items():
        if digest(path)!=manifest["source_sha256"][display]:
            raise ValueError("Recorded source differs: "+display)
    serving=json.loads((root/"serving-smoke"/"summary.json").read_text())["source_hashes"]
    for filename,expected in serving.items():
        if digest(reference/"services"/filename)!=expected:
            raise ValueError("Serving source differs from GPU verification: "+filename)
    evidence={path.relative_to(root).as_posix():path for path in sorted(root.rglob("*"))
              if path.is_file() and path.suffix.lower() in extensions and path.name!="checksums.json"}
    if "report.md" not in evidence or "vision-final/summary.json" not in evidence:
        raise ValueError("Final report and detector summary must exist")
    bfiles={**evidence,**sources}
    hashes={key:{"bytes":file.stat().st_size,"sha256":digest(file)} for key,file in bfiles.items()}
    listing=root/"checksums.json"
    listing.write_text(json.dumps(hashes,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    tmp=root/(archive_name+".tmp")
    with ZipFile(tmp,"w",ZIP_DEFLATED,compresslevel=5,allowZip64=True) as archive:
        for key,file in bfiles.items():
            archive.write(file,key)
        archive.write(listing,"checksums.json")
    with ZipFile(tmp) as archive:
        if archive.testzip() is not None or set(archive.namelist())!=set(hashes)|{"checksums.json"}:
            raise ValueError("ZIP consistency check failed")
        for key,info in hashes.items():
            with archive.open(key) as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=info["sha256"]:
                    raise ValueError(key)
    final=root/archive_name
    tmp.replace(final)
    print(f"{len(bfiles)} files plus checksums | {final.stat().st_size:,} bytes | SHA256 {digest(final)}")
if __name__=="__main__":
    main()
