#!/usr/bin/env python3
"""Exact installed dependency closure of Forge, including HA-provided libraries."""
import ast
import importlib.metadata as md
import json
from pathlib import Path
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
root=Path(__file__).resolve().parents[1]
manifest=json.loads((root/"custom_components/ha_mcp_forge/manifest.json").read_text())
# Libraries used directly by the bundled backend and supplied by HA itself.
roots=manifest["requirements"]+["httpx","Jinja2","pydantic","aiohttp","cryptography","packaging"]
# Do not silently drop Pillow from the audit if a future runtime uses it again.
for source in (*root.joinpath("api").glob("*.py"), *root.joinpath("custom_components","ha_mcp_forge").glob("*.py")):
    for node in ast.walk(ast.parse(source.read_bytes(), filename=str(source))):
        modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                   else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
        if any(module.split(".")[0] == "PIL" for module in modules):
            roots.append("Pillow")
            break
todo=[Requirement(x) for x in roots];seen={}
while todo:
    req=todo.pop()
    if req.marker and not req.marker.evaluate({"extra":""}):continue
    name=canonicalize_name(req.name)
    dist=md.distribution(name)
    if req.specifier and not req.specifier.contains(dist.version,prereleases=True):raise RuntimeError("Dependency differs from required range: "+name)
    if name in seen:continue
    seen[name]=dist.version
    todo.extend(Requirement(r) for r in dist.requires or [])
for name,version in sorted(seen.items()):print(f"{name}=={version}")
