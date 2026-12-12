"""Refresh the reviewed Windows wheel hashes using CPython 3.12 x64 and pip's platform tags."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import struct
import sys
import urllib.request

from pip._vendor.packaging.tags import sys_tags
from pip._vendor.packaging.utils import parse_wheel_filename

ROOT=Path(__file__).resolve().parents[1]
TAGS={tag:i for i,tag in enumerate(sys_tags())}


def resolve(line):
    name,version=line.split("==")
    api=f"https://pypi.org/pypi/{name}/{version}/json"
    with urllib.request.urlopen(api,timeout=30) as resp:
        entry=json.load(resp)
    choices=[]
    for item in entry["urls"]:
        if item["packagetype"]!="bdist_wheel" or item["yanked"]:
            continue
        tags=parse_wheel_filename(item["filename"])[-1]
        valid=TAGS.keys() & tags
        if valid:
            choices.append((min(TAGS[t] for t in valid),item["filename"],item))
    if not choices:
        raise ValueError("没有兼容 wheel: "+line)
    row=min(choices)[2]
    return dict(name=name,version=version,filename=row["filename"],url=row["url"],size=row["size"],
                sha256=row["digests"]["sha256"],release=api,license_expression=entry["info"].get("license_expression"))


if __name__=="__main__":
    if sys.platform!="win32" or sys.version_info[:2]!=(3,12) or struct.calcsize("P")!=8:
        raise SystemExit("需要 Windows x64 CPython 3.12")
    lines=[r.strip() for r in (ROOT/"requirements-win.lock").read_text().splitlines() if r.strip() and not r.startswith("#")]
    with ThreadPoolExecutor(max_workers=5) as jobs:
        wheels=list(jobs.map(resolve,lines))
    (ROOT/"tools/portable-wheels.json").write_text(json.dumps(wheels,indent=2)+"\n",encoding="utf8")
    for w in wheels:
        print(w["filename"], w["size"], w["sha256"])
