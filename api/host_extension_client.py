"""Optional fixed-route, read-only host-log connection. No MCP or HA credential."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import stat
import secrets
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from fastapi import HTTPException

KEY = re.compile(r"[a-fA-F0-9]{64}")
PRIVATE = tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","127.0.0.0/8","fc00::/7","::1/128"))
MAX_RESPONSE = 1024*1024
PREFIX = "host:"
# Fixed same-host IPC endpoint. This is intentionally not an arbitrary path.
RENDER_SOCKET = Path("/share/ha_mcp_forge_renderer/render.sock")
RENDER_KEY = RENDER_SOCKET.with_name("key")
LOCAL_RENDER_URL = "http://renderer.local"
def _discover_local():
    """Fixed shared HAOS path or fixed native Container configuration path."""
    candidates=[RENDER_SOCKET]
    try:
        if __package__:
            from .settings import settings
        else:from settings import settings
        root=settings.get("CONFIG_ROOT","")
        if root and Path(root).is_absolute():candidates.append(Path(root)/".storage/ha_mcp_forge_renderer/render.sock")
    except (ImportError,ValueError,TypeError):pass
    discovered=[]
    for endpoint in dict.fromkeys(candidates):
        try:
            directory=endpoint.parent.lstat()
            if not stat.S_ISDIR(directory.st_mode) or directory.st_mode&0o077:raise ValueError
            socket_info=endpoint.lstat()
            if not stat.S_ISSOCK(socket_info.st_mode) or socket_info.st_mode&0o077 or socket_info.st_uid!=directory.st_uid:raise ValueError
            key_path=RENDER_KEY if endpoint==RENDER_SOCKET else endpoint.with_name("key")
            fd=os.open(key_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"r") as f:
                info=os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_uid!=directory.st_uid or info.st_size>80:raise ValueError
                key=f.read(81).strip()
            if not KEY.fullmatch(key):raise ValueError
            discovered.append(({"url":LOCAL_RENDER_URL,"token":key,"transport":"local_socket"},endpoint))
        except (OSError,ValueError):continue
    return discovered[0] if len(discovered)==1 else ({},None)

def discover_local_renderer():return _discover_local()[0]

def local_renderer_available():
    cfg=discover_local_renderer()
    if not cfg:return False
    try:
        proof=probe(cfg,timeout=1.5)
        return proof.get("dashboard_rendering_available") is True and proof.get("dashboard_private_relay") is True and proof.get("dashboard_security_status")=="isolated"
    except (HTTPException,OSError,ValueError,TypeError):return False

def local_configured(cfg):
    return cfg.get("transport")=="local_socket" and cfg.get("url")==LOCAL_RENDER_URL and KEY.fullmatch(cfg.get("token","")) is not None
def _client(cfg,timeout):
    if cfg.get("transport")=="local_socket":
        actual,endpoint=_discover_local()
        if not actual or not secrets.compare_digest(actual["token"],cfg["token"]):raise HTTPException(503,"Local dashboard renderer unavailable or pairing changed")
        return httpx.Client(timeout=timeout,follow_redirects=False,trust_env=False,transport=httpx.HTTPTransport(uds=str(endpoint)))
    return httpx.Client(timeout=timeout,follow_redirects=False,trust_env=False)



def validate(url, token):
    try:
        if not isinstance(url,str) or len(url)>512 or not isinstance(token,str) or not KEY.fullmatch(token):
            raise ValueError
        p=urlsplit(url)
        if p.scheme not in ("http","https") or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ("","/"):
            raise ValueError
        port=p.port or (443 if p.scheme=="https" else 80)
        if not 1<=port<=65535:raise ValueError
        return {"url":url.rstrip("/"),"token":token}
    except (ValueError,TypeError):
        raise ValueError("Invalid local extension URL or access key") from None


def load(root):
    path=Path(root).parent/"host-extension.json"
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return {}
    try:
        with os.fdopen(fd,"rb") as f:
            info=os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_size>8192:raise ValueError
            row=json.load(f)
        if not row:return {}
        if isinstance(row,dict) and set(row)=={"url","token","transport"} and local_configured(row):return row
        if not isinstance(row,dict) or set(row)!={"url","token"}:raise ValueError
        return validate(row["url"],row["token"])
    except (OSError,ValueError,TypeError):raise HTTPException(503,"Host extension configuration invalid") from None


def _origin(cfg):
    if local_configured(cfg):return LOCAL_RENDER_URL,{}
    p=urlsplit(cfg["url"]);port=p.port or (443 if p.scheme=="https" else 80)
    try:addresses=[ipaddress.ip_address(x[4][0]) for x in socket.getaddrinfo(p.hostname,port,type=socket.SOCK_STREAM)]
    except OSError:raise HTTPException(503,"Host extension is not reachable") from None
    if not addresses or any(not any((a.ipv4_mapped if isinstance(a,ipaddress.IPv6Address) and a.ipv4_mapped else a) in n for n in PRIVATE) for a in addresses):
        raise HTTPException(503,"Host extension must use a private address")
    if p.scheme=="https":
        # TLS verifies the configured server name with the normal trust store.
        return cfg["url"],{}
    # HTTP deliberately pins the verified private destination and retains the
    # configured Host. Never give a bearer key to a DNS-rebound public address.
    address=str(addresses[0]);host=f"[{address}]" if ":" in address else address
    return f"http://{host}:{port}",{"Host":p.netloc}


def _request(cfg,method,path,body=None,*,timeout=12):
    if (method,path) not in {("GET","/v1/health"),("POST","/v1/z2m/logs")}:
        raise ValueError("Unknown host extension operation")
    origin,host=_origin(cfg)
    try:
        with _client(cfg,timeout) as client:
            with client.stream(method,origin+path,json=body,headers={**host,"Authorization":"Bearer "+cfg["token"],"Accept":"application/json"}) as response:
                if response.status_code!=200:
                    if response.status_code==409:raise HTTPException(409,"Host extension log cursor is no longer available")
                    raise HTTPException(503,"Host extension authentication or endpoint unavailable")
                if "application/json" not in response.headers.get("content-type","").lower():raise HTTPException(502,"Unexpected host extension response")
                raw=bytearray()
                for chunk in response.iter_bytes():
                    if len(raw)+len(chunk)>MAX_RESPONSE:raise HTTPException(502,"Host extension response exceeded its limit")
                    raw.extend(chunk)
                return json.loads(raw)
    except (httpx.HTTPError,ValueError,RecursionError):raise HTTPException(502,"Host extension request failed") from None


def probe(cfg,*,timeout=12):
    row=_request(cfg,"GET","/v1/health",timeout=timeout)
    if not isinstance(row,dict) or row.get("protocol")!="forge-host-logs-1" or type(row.get("z2m_logs_available")) is not bool:
        raise HTTPException(502,"Unrecognized host extension")
    result={"configured":True,"reachable":True,"z2m_logs_available":row["z2m_logs_available"],"read_only":True}
    status=row.get("dashboard_security_status")
    if status in {"isolated","network_isolation_unavailable","file_isolation_unavailable","sandbox_unavailable","unverified"}:result["dashboard_security_status"]=status
    if row.get("dashboard_rendering_available") is True:result.update(dashboard_rendering_available=True,dashboard_view_scope=row.get("dashboard_view_scope") is True,dashboard_locale=row.get("dashboard_locale") is True,dashboard_templates=row.get("dashboard_templates") is True,dashboard_extended_templates=row.get("dashboard_extended_templates") is True,dashboard_display_name=row.get("dashboard_display_name") is True,dashboard_viewport_options=row.get("dashboard_viewport_options") is True,dashboard_profiles=row.get("dashboard_profiles") is True,dashboard_private_relay=row.get("dashboard_private_relay") is True)
    return result


def read_logs(cfg,request):
    payload=request.model_dump(exclude_none=True)
    if "app_slug" in payload:raise HTTPException(422,"Host extension cannot read Supervisor apps")
    cursor=payload.get("cursor")
    if cursor:
        if not cursor.startswith(PREFIX):raise HTTPException(409,"Host extension cursor must use the original source")
        payload["cursor"]=cursor[len(PREFIX):]
    row=_request(cfg,"POST","/v1/z2m/logs",payload)
    if not isinstance(row,dict) or row.get("status") not in {"ok","not_installed"} or not isinstance(row.get("lines"),list) or any(not isinstance(x,str) for x in row["lines"]):
        raise HTTPException(502,"Invalid host log response")
    saved={k:row[k] for k in ("status","lines","returned","scanned_bytes","truncated_window","max_window_bytes","availability","installation_verified") if k in row}
    next_cursor=row.get("next_cursor")
    if next_cursor is not None and (not isinstance(next_cursor,str) or len(next_cursor)>128):raise HTTPException(502,"Invalid host log cursor")
    saved["lines"]=[v.replace(cfg["token"],"[REDACTED]") for v in saved["lines"]]
    saved.update(source="forge-host-extension",next_cursor=PREFIX+next_cursor if next_cursor else None)
    return saved


def secure_render_transport(cfg):
    if local_configured(cfg):return bool(discover_local_renderer())
    origin,_=_origin(cfg);p=urlsplit(origin)
    if p.scheme=="https":return True
    try:return ipaddress.ip_address(p.hostname).is_loopback
    except ValueError:return False


def render_dashboard(cfg,dashboard,view,access_token,viewport="desktop",*,ha_origin=None,language=None,display_name=None,approved_templates=None,render_options=None,with_meta=False):
    """Send only a freshly minted read-only token to the configured renderer.

    Never send any HA credential over unencrypted non-loopback HTTP.
    """
    origin,host=_origin(cfg);p=urlsplit(origin)
    if not local_configured(cfg) and p.scheme!="https" and not ipaddress.ip_address(p.hostname).is_loopback:raise HTTPException(409,"Dashboard renderer requires verified HTTPS or loopback HTTP")
    payload={"dashboard":dashboard,"view":view,"access_token":access_token,"viewport":viewport}
    if language is not None:payload["language"]=language
    if display_name is not None:payload["display_name"]=display_name
    if approved_templates:payload["approved_templates"]=approved_templates
    if render_options:payload.update(render_options)
    if local_configured(cfg):
        base=urlsplit(ha_origin or "")
        if base.scheme not in {"http","https"} or not base.hostname:raise HTTPException(503,"Native HA listener unavailable")
        # New local renderer is only reachable through a per-capture, read-only relay.
        proof=probe(cfg,timeout=2)
        if not proof.get("dashboard_private_relay") or proof.get("dashboard_security_status")!="isolated":
            raise HTTPException(409,"Update the local dashboard renderer before capture")
    try:
        with ExitStack() as stack:
            if local_configured(cfg):
                actual,endpoint=_discover_local()
                if not actual or not endpoint or not secrets.compare_digest(actual["token"],cfg["token"]):raise HTTPException(503,"Local renderer pairing changed")
                if __package__:
                    from .renderer_relay import private_relay
                else:from renderer_relay import private_relay
                payload["relay"]=stack.enter_context(private_relay(endpoint.parent,ha_origin,dashboard,access_token,approved_templates or (),payload.get("profile"),display_name or "HA MCP Forge"))
            client=stack.enter_context(_client(cfg,55))
            with client.stream("POST",origin+"/v1/dashboard/render",json=payload,headers={**host,"Authorization":"Bearer "+cfg["token"],"Accept":"image/jpeg","Accept-Encoding":"identity"}) as response:
                if response.status_code!=200:
                    stage=None
                    if response.status_code==502 and "application/json" in response.headers.get("content-type",""):
                        details=bytearray()
                        for chunk in response.iter_bytes():
                            if len(details)+len(chunk)>1024:break
                            details.extend(chunk)
                        try:
                            detail=json.loads(details).get("detail",{})
                            if isinstance(detail,dict) and detail.get("stage") in {"validation","browser_start","browser_context","page_load","authenticated_user","dashboard_visible","dashboard_selection","capture","cleanup","map_tiles"}:stage=detail["stage"]
                        except (ValueError,TypeError,AttributeError):pass
                    raise HTTPException(502,"Dashboard renderer failed at "+stage if stage else "Dashboard renderer unavailable")
                if response.headers.get("content-type","").split(";",1)[0].lower()!="image/jpeg" or response.headers.get("content-encoding","identity").lower() not in ("","identity"):raise HTTPException(502,"Invalid dashboard renderer response")
                raw=bytearray()
                for chunk in response.iter_raw(16384):
                    if len(raw)+len(chunk)>700*1024:raise HTTPException(502,"Dashboard screenshot exceeds limit")
                    raw.extend(chunk)
                if with_meta:
                    meta={}
                    for key in ("scroll_y","next_scroll_y","viewport_width","viewport_height","pending_indicators","map_tiles_incomplete","templates_denied","templates_pending","history_requests","history_failed","history_pending","history_upstream_requests","history_peak_inflight","history_queued","history_deduplicated","history_http_coalesced","renderer_cpu_time_ms","renderer_cpu_avg_millicores","renderer_cpu_peak_millicores","blocked_command_types","capture_elapsed_ms","sampled_peak_current_mib","sampled_peak_working_set_mib","sampled_peak_anon_mib"):
                        value=response.headers.get("X-Forge-"+key.replace("_","-"),"")
                        if re.fullmatch(r"[0-9]{1,5}",value):meta[key]=int(value)
                    return bytes(raw),meta
                return bytes(raw)
    except (httpx.HTTPError,httpx.StreamError,ValueError):raise HTTPException(502,"Dashboard rendering failed") from None
