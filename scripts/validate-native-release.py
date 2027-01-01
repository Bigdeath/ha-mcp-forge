#!/usr/bin/env python3
"""Fast source-only validation of the HA integration release."""
import ast,json,re,runpy,subprocess,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
version=(ROOT/"VERSION").read_text().strip()
assert re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})",version)
component=ROOT/"custom_components"/"ha_mcp_forge"
assert json.loads((component/"manifest.json").read_text())["version"]==version
assert next(x for x in (ROOT/"CHANGELOG.md").read_text().splitlines() if x.startswith("## ["))==f"## [{version}]"
assert re.search(r'^ASSET_VERSION = "'+re.escape(version)+r'"$',(component/"panel.py").read_text(),re.M)
builder=runpy.run_path(str(ROOT/"scripts/build-native-integration.py"))
files=builder["collect"](ROOT,tracked=False)
for name,value in files.items():
    if name.endswith(".py"):ast.parse(value,filename=name)
    if name.endswith(".json"):json.loads(value)
assert json.loads(files["_backend/release.json"])["version"]==version
subprocess.run([sys.executable,str(ROOT/"scripts/render-readme-badges.py"),"--check"],check=True)
for path in ("README.md","docs/README.en.md","docs/forge-user-guide-de.md","docs/forge-user-guide-en.md","docs/connections-de.md","docs/connections-en.md"):
    page=ROOT/path
    for link in re.findall(r'\]\(([^ )]+)\)|(?:src|href)="([^"]+)"',page.read_text()):
        value=next(v for v in link if v)
        if value.startswith(("https://","http://","#","mailto:","/")):continue
        assert (page.parent/value.split("#",1)[0]).is_file(),f"Broken link in {path}"
with tempfile.TemporaryDirectory() as work:
    builder["build"](ROOT,Path(work)/"ha_mcp_forge.zip")
print(f"PASS v{version}: native integration bundle, syntax, version, documentation and source checks")
