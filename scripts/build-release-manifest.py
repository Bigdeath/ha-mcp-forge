#!/usr/bin/env python3
"""Create a reproducible manifest of the exact built release files (no secrets).

This manifest is not a GitHub build attestation. When configured, CI signs it
using the same reviewed release-signing procedure as the packages.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

def build(root, output, assets):
    version=(root/"VERSION").read_text().strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})",version):
        raise ValueError("Invalid release version")
    commit=subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip()
    if not re.fullmatch(r"[a-f0-9]{40,64}",commit):
        raise ValueError("Invalid source revision")
    if len(assets)!=len(set(assets)) or not assets:
        raise ValueError("Provide unique release asset names")
    output=Path(output)
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("Manifest must be a new regular-file path")
    records=[]
    for name in sorted(assets):
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}",name) or name in {".",".."}:
            raise ValueError("Invalid asset filename")
        path=root/name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing or nonregular artifact: "+name)
        with path.open("rb") as f:digest=hashlib.file_digest(f,"sha256").hexdigest()
        records.append({"name":name,"size":path.stat().st_size,"sha256":digest})
    by_name={r["name"]:r for r in records}
    for name,r in by_name.items():
        if name.endswith(".sha256"):
            checked=name.removesuffix(".sha256")
            line=(root/name).read_text().strip()
            if checked not in by_name or not re.fullmatch(r"[a-f0-9]{64}  "+re.escape(checked),line) or line.split()[0]!=by_name[checked]["sha256"]:
                raise ValueError("Invalid package checksum: "+name)
        elif name.endswith((".tar.gz",".zip")) and name+".sha256" not in by_name:
            raise ValueError("Missing checksum: "+name)
    with output.open("x",encoding="utf-8") as f:
        json.dump({"schema":1,"product":"HA MCP Forge","version":version,"source_commit":commit,
                   "assets":records,"provenance":"manifest; verify package checksums and optional signature"},f,indent=2,sort_keys=True)
        f.write("\n")
    print(f"PASS: release manifest, {len(records)} verified assets")

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("output",type=Path);p.add_argument("assets",nargs="+")
    a=p.parse_args();build(Path.cwd(),a.output,a.assets)
