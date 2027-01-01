#!/usr/bin/env python3
"""Deterministic native Forge ZIP from the exact tracked or verified source."""
import argparse,json,re,subprocess,zipfile
from pathlib import Path
COMPONENT="custom_components/ha_mcp_forge/"
API="api/"
BACKEND_NAMES=frozenset({"__init__.py","app.py","settings.py","risk_policy.py","persistence.py","service_admin.py","host_extension_client.py","renderer_relay.py","native_management.py","platform_management.py","maintenance_management.py","yaml_management.py","telemetry.py","forge_writes.py",
 "diagnostic_reads.py","image_reads.py","image_admin.py","image_access.py","render_profiles.py","forge-icon.png","forge-mascot.webp","matter_hub.py","mcp_bridge.py","mcp_protocol.py","mcp_verify.py", "recorder_clear_verify.py","mcp_write_guard.py","nodered.py","oauth_admin.py","oauth_bridge.py","access_store.py",
 "registry_diagnostics.py","response_paging.py","state_query.py","workflows.py","knowledge_store.py","asset_files.py","config_history.py","ha_stream.py","supervisor_apps.py","supervisor_management.py","z2m_logs.py"})
REQUIRED={"manifest.json","__init__.py","config_flow.py","native_server.py","native_gateway.py","client_networks.py", "live_logs.py", "runtime_inventory.py", "update.py", "diagnostics_entities.py","access_entities.py", "sensor.py", "settings_entities.py", "switch.py", "select.py", "button.py","native_backend_loader.py","admin_ws.py","admin_notify.py","restart_notice.py","tool_contract_notice.py","repairs.py","brand/icon.png","brand/icon@2x.png","brand/logo.png","brand/logo@2x.png","brand/dark_logo.png","brand/dark_logo@2x.png","frontend/forge-admin.js","frontend/forge-mascot.webp","translations/de.json","translations/en.json"}
RETIRED_COMPONENT_FILES=frozenset({"approvals.py","backend.py","callback.py","cloud_api.py","docker_admin.py","oauth_client.py","pending.py","runtime.py","frontend/forge-panel.js"})
def collect(root,*,tracked=False):
    root=Path(root).resolve();files={}
    if tracked:
        commit=subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True).strip()
        names=[]
        for entry in subprocess.check_output(["git","ls-tree","-rz",commit,COMPONENT,API],cwd=root).decode().split("\0"):
            if not entry:continue
            meta,name=entry.split("\t",1)
            if meta.split(" ",1)[0] not in {"100644","100755"}:raise RuntimeError("Unexpected non-regular tracked source")
            names.append(name)
        def read(name):return subprocess.check_output(["git","show",commit+":"+name],cwd=root)
    else:
        names=[]
        for base in (COMPONENT,API):
            for p in (root/base).rglob("*"):
                rel=p.relative_to(root)
                if p.is_symlink():raise RuntimeError("Unexpected symlink")
                if p.is_file() and not {"__pycache__","_backend"}.intersection(rel.parts):names.append(rel.as_posix())
        def read(name):return (root/name).read_bytes()
    for name in names:
        if name.startswith(COMPONENT):
            rel=name[len(COMPONENT):];p=Path(rel)
            if rel in RETIRED_COMPONENT_FILES:continue
            if not (len(p.parts)==1 and (p.suffix==".py" or p.name in {"manifest.json","strings.json"})
                    or len(p.parts)==2 and ((p.parts[0]=="translations" and p.suffix==".json") or (p.parts[0]=="frontend" and (p.suffix==".js" or p.name=="forge-mascot.webp")) or (p.parts[0]=="brand" and p.name in {"icon.png","icon@2x.png","logo.png","logo@2x.png","dark_logo.png","dark_logo@2x.png"}))):
                raise RuntimeError("Unexpected component file: "+rel)
            files[rel]=read(name)
        elif name.startswith(API) and name[len(API):] in BACKEND_NAMES:files["_backend/"+name[len(API):]]=read(name)
    if not REQUIRED<=files.keys() or {k.removeprefix("_backend/") for k in files if k.startswith("_backend/")}!=BACKEND_NAMES:
        raise RuntimeError("Incomplete native release")
    if RETIRED_COMPONENT_FILES & files.keys() or {"_backend/admin_control.py","_backend/migration.py"} & files.keys():
        raise RuntimeError("Retired standalone server files in native release")
    version=read("VERSION").decode().strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})",version):raise RuntimeError("Invalid bundle version")
    license_path=root/"LICENSE"
    if not license_path.is_file() or license_path.is_symlink():raise RuntimeError("Missing or unsafe public license")
    files["LICENSE"]=read("LICENSE")
    files["_backend/release.json"]=json.dumps({"version":version},separators=(",",":")).encode()
    if json.loads(files["manifest.json"])["domain"]!="ha_mcp_forge" or sum(map(len,files.values()))>4*1024*1024:
        raise RuntimeError("Invalid native bundle")
    return files

def build(root,target,*,tracked=False):
    files=collect(root,tracked=tracked)
    with zipfile.ZipFile(target,"x",compression=zipfile.ZIP_DEFLATED) as z:
        for name,value in sorted(files.items()):
            info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;info.external_attr=0o644<<16
            z.writestr(info,value)
    with zipfile.ZipFile(target) as z:
        if set(z.namelist())!=set(files) or any(z.read(k)!=v for k,v in files.items()):raise RuntimeError("ZIP verification failed")
    print(f"PASS: {len(files)} verified native Forge files")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("output",type=Path);p.add_argument("--source",type=Path);args=p.parse_args()
    build(args.source or Path(__file__).resolve().parents[1],args.output,tracked=not bool(args.source))
