"""Release security gates must fail closed; no real credentials or reports."""
import json,runpy,subprocess,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
scanner=runpy.run_path(str(ROOT/"scripts/security-source-scan.py"));rules=scanner["findings"]
assert scanner["unsafe_execution"](b"eval(input())")==["eval"]
assert scanner["unsafe_execution"](b"subprocess.run(args, shell=True)")==["subprocess.run"]
assert scanner["unsafe_execution"](b"subprocess.run(args, shell=False)")==[]
assert rules(b"gh"+b"p_"+b"X"*36)==["GitHub token"]
assert rules(b"-----BEGIN "+b"PRIVATE KEY-----\n"+b"X"*40)==["private key"]
assert rules(b"environment variable reference only")==[]
with tempfile.TemporaryDirectory() as d:
    p=Path(d)/"report.json"
    def run(rows):
        p.write_text(json.dumps({"Results":rows}))
        return subprocess.run([sys.executable,str(ROOT/"scripts/security-cve-gate.py"),str(p)],capture_output=True,text=True)
    assert run([{"Class":"os-pkgs","Vulnerabilities":[]}]).returncode==0
    assert run([{"Class":"lang-pkgs","Vulnerabilities":[]}]).returncode!=0
    sample={"VulnerabilityID":"CVE-fixture","PkgName":"package","InstalledVersion":"1","Severity":"HIGH"}
    blocked=run([{"Class":"os-pkgs","Vulnerabilities":[sample]}])
    assert blocked.returncode!=0 and "including unfixed" in blocked.stderr
    low=run([{"Class":"os-pkgs","Vulnerabilities":[{**sample,"Severity":"LOW"}]}])
    assert low.returncode==0 and "CVE-fixture" in low.stdout
print("PASS: credential-shaped fixtures detected without secrets; OS inventory required; unfixed high CVE blocks, low remains visible")
