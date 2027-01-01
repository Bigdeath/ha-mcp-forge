"""A separate minimal read-only Forge host-log service for Docker deployments.

No HA token, no OAuth server, no Docker socket, and no caller-selected path.
"""
from __future__ import annotations
import os
import logging
from contextlib import nullcontext
from typing import Literal
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel,Field
from z2m_logs import Z2MLogRequest, read_z2m_logs, _log_files

TOKEN=os.environ.get("FORGE_HOST_EXTENSION_KEY","")
if not re.fullmatch(r"[a-fA-F0-9]{64}",TOKEN):
    raise RuntimeError("Set a 64-hexadecimal-character host extension key")
ROOT=Path("/z2m-logs")
app=FastAPI(title="Forge Host Extension",docs_url=None,redoc_url=None,openapi_url=None)

def authenticate(authorization: str | None=Header(default=None)):
    if not isinstance(authorization,str) or not authorization.isascii() or not secrets.compare_digest(authorization,"Bearer "+TOKEN):
        raise HTTPException(401,"Unauthorized")

# Bound the actual ASGI stream, not just the claimed Content-Length.
class BoundedRequest:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = scope.get("headers", [])
        auth = [v for k, v in headers if k.lower() == b"authorization"]
        if len(auth) != 1 or not secrets.compare_digest(auth[0], ("Bearer " + TOKEN).encode()):
            return await JSONResponse({"detail":"Unauthorized"},status_code=401)(scope,receive,send)
        if scope.get("method") != "POST":
            return await self.app(scope, receive, send)
        lengths = [v for k,v in headers if k.lower() == b"content-length"]
        limit = 320*1024 if scope["path"] == "/v1/dashboard/render" else 8192
        if (len(lengths) != 1 or not re.fullmatch(rb"[0-9]{1,9}",lengths[0])
                or int(lengths[0]) > limit or any(k.lower() == b"transfer-encoding" for k,v in headers)):
            return await JSONResponse({"detail":"Request exceeds the bounded size"},status_code=413)(scope,receive,send)
        length = int(lengths[0])
        body = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunk = msg.get("body", b"")
            if len(body) + len(chunk) > limit or len(body) + len(chunk) > length:
                return await JSONResponse({"detail":"Invalid request size"},status_code=413)(scope,receive,send)
            body.extend(chunk)
            if not msg.get("more_body",False):
                break
        if len(body) != length:
            return await JSONResponse({"detail":"Invalid request size"},status_code=400)(scope,receive,send)
        sent = False
        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type":"http.request","body":bytes(body),"more_body":False}
            return await receive()
        return await self.app(scope,replay,send)

app.add_middleware(BoundedRequest)

from fastapi.exceptions import RequestValidationError
@app.exception_handler(RequestValidationError)
async def safe_validation(request, exc):
    return JSONResponse({"detail":"Invalid request fields"},status_code=422)

@app.get("/v1/health",dependencies=[Depends(authenticate)])
def health():
    result={"protocol":"forge-host-logs-1","z2m_logs_available":bool(_log_files(ROOT))}
    if os.environ.get("FORGE_RENDER_LOCAL_IPC")=="1":
        status=os.environ.get("FORGE_RENDER_SECURITY_STATUS","unverified")
        if status not in {"isolated","network_isolation_unavailable","file_isolation_unavailable","sandbox_unavailable"}:status="unverified"
        result["dashboard_security_status"]=status

    if os.environ.get("FORGE_RENDERER_ENABLED")=="1" and (os.environ.get("FORGE_RENDER_LOCAL_IPC")!="1" or os.environ.get("FORGE_RENDER_SECURITY_STATUS")=="isolated") and os.environ.get("FORGE_RENDER_HA_ORIGIN") and Path(os.environ.get("FORGE_CHROMIUM_PATH","/usr/bin/chromium")).is_file():result.update(dashboard_rendering_available=True,dashboard_view_scope=True,dashboard_locale=True,dashboard_templates=True,dashboard_extended_templates=True,dashboard_display_name=True,dashboard_viewport_options=True,dashboard_profiles=True,dashboard_private_relay=os.environ.get("FORGE_RENDER_LOCAL_IPC")=="1")
    return result

@app.post("/v1/z2m/logs",dependencies=[Depends(authenticate)])
def logs(request:Z2MLogRequest):
    if request.app_slug is not None:raise HTTPException(422,"Unsupported log source")
    return read_z2m_logs(request,ROOT)


class RenderSelection(BaseModel):
    model_config={"strict":True,"extra":"forbid"}
    dashboard:str=Field(max_length=128)
    view:str|None=Field(default=None,max_length=128)
    access_token:str=Field(min_length=1,max_length=2048)
    viewport:Literal["desktop","tablet","mobile"]="desktop"
    language:str=Field(default="en",pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$",max_length=35)
    display_name:str=Field(default="HA MCP Forge",min_length=1,max_length=80)
    approved_templates:list[str]=Field(default_factory=list,max_length=128)
    width:int|None=Field(default=None,ge=320,le=2560)
    height:int|None=Field(default=None,ge=320,le=1440)
    quality:Literal["compact","standard","detail"]="standard"
    scroll_y:int=Field(default=0,ge=0,le=12000)
    include_sidebar:bool=False
    profile:dict|None=None
    relay:str|None=Field(default=None,pattern=r"^relay-[a-f0-9]{32}\.sock$")
    core_port:int|None=Field(default=None,ge=1,le=65535)
    core_scheme:Literal["http","https"]|None=None

@app.post("/v1/dashboard/render",dependencies=[Depends(authenticate)])
def render(selection:RenderSelection):
    if os.environ.get("FORGE_RENDERER_ENABLED")!="1" or not os.environ.get("FORGE_RENDER_HA_ORIGIN"):raise HTTPException(409,"Dashboard renderer not configured")
    origin=os.environ["FORGE_RENDER_HA_ORIGIN"]
    local=os.environ.get("FORGE_RENDER_LOCAL_IPC")=="1"
    if local and os.environ.get("FORGE_RENDER_SECURITY_STATUS")!="isolated":raise HTTPException(409,"Renderer security prerequisites unavailable")
    if local and selection.relay is None:raise HTTPException(422,"Private capture relay required")
    if (selection.relay is not None and not local) or selection.core_port is not None or selection.core_scheme is not None:
        raise HTTPException(422,"Direct Core listener selection is no longer supported")
    meta={}
    try:
        from dashboard_renderer import browser_capture
        if selection.relay is not None:
            from renderer_loopback import loopback_relay
            transport=loopback_relay(selection.relay)
        else:transport=nullcontext(origin)
        with transport as capture_origin:
            raw=browser_capture(capture_origin,selection.dashboard,selection.access_token,selection.view,selection.viewport,language=selection.language,display_name=selection.display_name,approved_templates=tuple(selection.approved_templates),width=selection.width,height=selection.height,quality=selection.quality,scroll_y=selection.scroll_y,include_sidebar=selection.include_sidebar,capture_meta=meta,profile=selection.profile)
    except Exception as exc:
        # Fixed stage names only, never raw browser errors, URL or tokens.
        stage=getattr(exc,"stage","validation")
        if not isinstance(stage,str) or stage not in {"validation","browser_start","browser_context","page_load","authenticated_user","dashboard_visible","dashboard_selection","capture","cleanup","map_tiles"}:stage="validation"
        logging.getLogger("forge.renderer").warning("Dashboard render failed at stage=%s",stage)
        raise HTTPException(502,{"message":"Dashboard rendering unavailable or timed out","stage":stage}) from None
    return Response(content=raw,media_type="image/jpeg",headers={"Cache-Control":"no-store",**{"X-Forge-"+key.replace("_","-"):str(value) for key,value in meta.items() if value is not None}})
