#!/usr/bin/env python3
"""Stage optional HAOS rendering app from the selected local source or release checkout."""
import argparse
from pathlib import Path
import shutil
import tempfile
ROOT=Path(__file__).resolve().parents[1]
def build(source,output):
    source=Path(source).resolve();output=Path(output).absolute()
    if output.exists() or output.is_symlink():raise ValueError("Output must be new")
    app=output/"ha_mcp_forge_dashboard_renderer"
    targets={
        "start.py":"haos/ha_mcp_forge_dashboard_renderer/start.py",
        "apparmor.txt":"haos/ha_mcp_forge_dashboard_renderer/apparmor.txt",
        "config.yaml":"haos/ha_mcp_forge_dashboard_renderer/config.yaml",
        "README.md":"haos/ha_mcp_forge_dashboard_renderer/README.md",
        "icon.png":"custom_components/ha_mcp_forge/brand/icon.png",
        "logo.png":"custom_components/ha_mcp_forge/brand/logo.png",
        "requirements.txt":"host-extension/requirements.txt",
        "requirements-renderer.txt":"host-extension/requirements-renderer.txt",
        "host_extension.py":"host-extension/host_extension.py",
        "dashboard_renderer.py":"host-extension/dashboard_renderer.py",
        "renderer_loopback.py":"host-extension/renderer_loopback.py",
        "renderer_safety.py":"host-extension/renderer_safety.py",
        "z2m_logs.py":"api/z2m_logs.py","response_paging.py":"api/response_paging.py","settings.py":"api/settings.py",
    }
    license_path=source/"LICENSE"
    if license_path.exists() or license_path.is_symlink():targets["LICENSE"]="LICENSE"
    for path in targets.values():
        p=source/path
        if not p.is_file() or p.is_symlink():raise ValueError("Missing or unsafe source")
    docker=(source/"host-extension/Dockerfile.renderer").read_text()
    docker=docker.replace("COPY host-extension/","COPY ").replace(" host-extension/"," ").replace("COPY api/","COPY ").replace(" api/"," ")
    docker=docker.replace("haos/ha_mcp_forge_dashboard_renderer/","")
    if "LICENSE" in targets and "COPY --chmod=0644 LICENSE ./" not in docker:
        anchor="RUN chmod 0755 /app"
        if docker.count(anchor)!=1:raise ValueError("Missing renderer license insertion anchor")
        docker=docker.replace(anchor,"COPY --chmod=0644 LICENSE ./\n"+anchor,1)
    if "0.0.0.0" in docker or "USER 65534:65534" in docker or "COPY --chmod=0644 start.py" not in docker:raise ValueError("Unsupported renderer Dockerfile")
    app.mkdir(parents=True)
    (output/"repository.yaml").write_text("name: HA MCP Forge optional apps\n")
    for dest,path in targets.items():shutil.copyfile(source/path,app/dest)
    (app/"Dockerfile").write_text(docker)
    return app
def sync_repository(source, *, write=False):
    """Publish the exact locally-built App Store source inside the same repository.

    Update only the deterministic app files, never remove unrelated files. The
    HAOS app store searches nested config.yaml paths, so use the existing app
    directory rather than creating a second slug.
    """
    source=Path(source).resolve()
    license_path=source/"LICENSE"
    if not license_path.is_file() or license_path.is_symlink():raise ValueError("Public app repository requires a reviewed license")
    destination=source/"haos/ha_mcp_forge_dashboard_renderer"
    if destination.is_symlink() or destination.parent.is_symlink():raise ValueError("Unsafe app repository directory")
    with tempfile.TemporaryDirectory(prefix="forge-app-source-") as temp:
        generated=Path(temp)/"expected"
        app=build(source,generated)
        expected={p.name for p in app.iterdir()}
        unexpected={p.name for p in destination.iterdir() if p.name!="__pycache__"}-expected
        if unexpected:raise ValueError("Unexpected files in HAOS app repository: "+", ".join(sorted(unexpected)))
        pairs=[(generated/"repository.yaml",source/"repository.yaml")]+[(p,destination/p.name) for p in sorted(app.iterdir())]
        for original,target in pairs:
            if target.is_symlink() or (target.exists() and not target.is_file()):raise ValueError("Unsafe app repository file: "+target.name)
            if target.is_file() and target.read_bytes()==original.read_bytes():continue
            if not write:raise ValueError("App repository differs from generated source: "+target.name)
            shutil.copyfile(original,target)
        if not (destination/"Dockerfile").is_file():raise ValueError("Missing complete app build context")
        print(f"PASS: exact HAOS App Store repository ({len(expected)} app files plus repository.yaml)")

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("output",type=Path,nargs="?");p.add_argument("--source",type=Path,default=ROOT)
    options=p.add_mutually_exclusive_group();options.add_argument("--sync-repository",action="store_true");options.add_argument("--verify-repository",action="store_true")
    a=p.parse_args()
    if a.sync_repository or a.verify_repository:
        if a.output is not None:p.error("Repository mode does not take an output directory")
        sync_repository(a.source,write=a.sync_repository)
    elif a.output is None:p.error("Provide an output directory or repository mode")
    else:print(build(a.source,a.output))
