#!/usr/bin/env python3
"""Fail release gate on credential-shaped source; never print matched values."""
from pathlib import Path
import ast, re, subprocess, sys
ROOT=Path(__file__).resolve().parents[1]
RULES={
    "private key":re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----\s+[A-Za-z0-9+/=]{32}"),
    "GitHub token":re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{35,}|github_pat_[A-Za-z0-9_]{40,})\b"),
    "JWT":re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{20,}\b"),
    "cloud API key":re.compile(rb"\b(?:AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|sk-(?:proj-)?[A-Za-z0-9_-]{30,}|AIza[A-Za-z0-9_-]{35})\b"),
    "Slack token":re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{25,}\b"),
}
def findings(data):
    return [name for name,pattern in RULES.items() if pattern.search(data)]
def unsafe_execution(data):
    prohibited={"eval","exec","os.system","os.popen","pickle.loads","pickle.load","yaml.load","marshal.loads"}
    found=[]
    for node in ast.walk(ast.parse(data)):
        if not isinstance(node,ast.Call):continue
        name=ast.unparse(node.func)
        if name in prohibited or (name.startswith("subprocess.") and any(k.arg=="shell" and isinstance(k.value,ast.Constant) and k.value.value is True for k in node.keywords)):
            found.append(name)
    return found
def main():
    names=subprocess.check_output(["git","ls-files","-z","--cached","--others","--exclude-standard"],cwd=ROOT).split(b"\0")
    count=0;bad=[]
    allowed={".py",".js",".json",".yaml",".yml",".env",".md",".sh",".toml",".txt",".ini",".conf",".html"}
    for raw in dict.fromkeys(names):
        if not raw:continue
        rel=Path(raw.decode());p=ROOT/rel
        if not p.is_file() or p.is_symlink():continue
        if rel.suffix.lower() not in allowed and not rel.name.startswith(".env"):continue
        if p.stat().st_size>4*1024*1024:continue
        count+=1
        data=p.read_bytes()
        for rule in findings(data):bad.append((rel.as_posix(),rule))
        if p.suffix==".py" and rel.parts[0] in {"api","custom_components","host-extension","haos"}:
            for call in unsafe_execution(data):bad.append((rel.as_posix(),"unsafe interpreter: "+call))
    if bad:
        for path,rule in bad:print("BLOCKED:",path,rule,file=sys.stderr)
        return 1
    print(f"PASS: {count} source files checked for credential-shaped values; no detected candidates")
    return 0
def history():
    """Scan all reachable textual git blobs; report paths/rules, never values."""
    rows=subprocess.check_output(["git","rev-list","--objects","--all"],cwd=ROOT).splitlines()
    objects={}
    for line in rows:
        parts=line.split(b" ",1)
        if len(parts)!=2:continue
        rel=Path(parts[1].decode(errors="replace"))
        if rel.suffix.lower() not in {".py",".js",".json",".yaml",".yml",".env",".md",".sh",".toml",".txt",".ini",".conf",".html",".key",".pem"} and not rel.name.startswith(".env"):continue
        objects[parts[0]]=rel.as_posix()
    proc=subprocess.Popen(["git","cat-file","--batch"],cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    checked=0;bad=set()
    try:
        for oid,path in objects.items():
            proc.stdin.write(oid+b"\n");proc.stdin.flush()
            header=proc.stdout.readline().split()
            if len(header)!=3:raise RuntimeError("Git history scan incomplete")
            size=int(header[-1])
            remaining=size
            data=bytearray()
            while remaining:
                chunk=proc.stdout.read(min(remaining,65536))
                if not chunk:raise RuntimeError("Git history scan truncated")
                remaining-=len(chunk)
                if size<=4*1024*1024:data.extend(chunk)
            if proc.stdout.read(1)!=b"\n":raise RuntimeError("Git history scan invalid")
            if header[1]!=b"blob" or size>4*1024*1024:continue
            checked+=1
            for rule in findings(data):bad.add((path,rule))
    finally:
        proc.stdin.close();proc.wait()
    if proc.returncode:raise RuntimeError("Git history scan unavailable")
    for path,rule in sorted(bad):print("HISTORY BLOCKED:",path,rule,file=sys.stderr)
    print(f"Checked {checked} historical text blobs; {len(bad)} candidate path/rule pairs")
    return int(bool(bad))
if __name__=="__main__":
    if sys.argv[1:]==["--history"]:sys.exit(history())
    if sys.argv[1:]:raise SystemExit("Unknown option")
    sys.exit(main())
