"""Private configuration of optional service adapters, using existing schemas."""
from __future__ import annotations
import ipaddress,json,os,socket,stat,threading,time
from pathlib import Path
from urllib.parse import urlsplit
if __package__:
    from . import nodered,matter_hub,supervisor_apps,host_extension_client,image_access
    from .persistence import _atomic_json
else:
    import nodered,matter_hub,supervisor_apps,host_extension_client,image_access
    from persistence import _atomic_json
LOCK=threading.RLock()
NAMES={"nodered":"nodered.json","matter_hub":"matter-hub.json","host_extension":"host-extension.json","go2rtc":"go2rtc.json"}
NETWORKS=tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","127.0.0.0/8","fc00::/7","::1/128"))
def _path(root,name):
    if name not in NAMES:raise ValueError("Invalid service")
    return Path(root).parent/NAMES[name]
def _read(path):
    try:fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return None
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_size>1024*1024:raise ValueError("Unsafe service config")
        return f.read()
def _old(root,name):
    if name=="matter_hub":return matter_hub.settings()
    if name=="host_extension":return host_extension_client.load(root)
    if name=="go2rtc":return image_access.load_go2rtc(Path(root).parent)
    raw=_read(_path(root,name))
    return nodered.validate_settings(json.loads(raw)) if raw else {}
def _local(url):
    p=urlsplit(url)
    if p.scheme not in {"http","https"} or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ValueError("Invalid local service address")
    records=socket.getaddrinfo(p.hostname,p.port or (443 if p.scheme=="https" else 80),type=socket.SOCK_STREAM)
    for record in records:
        addr=ipaddress.ip_address(record[4][0])
        if isinstance(addr,ipaddress.IPv6Address) and addr.ipv4_mapped:addr=addr.ipv4_mapped
        if not any(addr in net for net in NETWORKS):raise ValueError("Service is not private")
    if not records:raise ValueError("Service unavailable")
    return url.rstrip("/")
def renderer_status(root):
    """Safe user-facing status without returning local IPC keys or URLs."""
    result={"configured":False,"local_renderer_detected":False,"local_socket":False,"reachable":False,"dashboard_rendering_available":False}
    try:
        cfg=host_extension_client.load(root)
        if not cfg:
            candidate=host_extension_client.discover_local_renderer()
            if candidate:
                proof=host_extension_client.probe(candidate,timeout=1.5)
                result["dashboard_security_status"]=proof.get("dashboard_security_status","unverified")
                result["local_renderer_detected"]=proof.get("dashboard_rendering_available") is True and proof.get("dashboard_private_relay") is True and result["dashboard_security_status"]=="isolated"
            return result
        result.update(configured=True,local_socket=cfg.get("transport")=="local_socket",url="" if cfg.get("transport")=="local_socket" else cfg.get("url",""))
        proof=host_extension_client.probe(cfg)
        local_secure=not result["local_socket"] or (proof.get("dashboard_private_relay") is True and proof.get("dashboard_security_status")=="isolated")
        result.update(reachable=True,dashboard_security_status=proof.get("dashboard_security_status","unverified") if result["local_socket"] else None,dashboard_rendering_available=local_secure and proof.get("dashboard_rendering_available") is True and host_extension_client.secure_render_transport(cfg),dashboard_profiles=proof.get("dashboard_profiles") is True)
        result["local_renderer_detected"]=result["dashboard_rendering_available"] if result["local_socket"] else host_extension_client.local_renderer_available()
    except Exception:pass
    return result

def inventory(root,config_read,ws_read,config_root=None):
    result={}
    for name in NAMES:
        try:
            cfg=_old(root,name)
            result[name]={"configured":bool(cfg.get("url")),"url":cfg.get("url",""),
                "authentication":bool(cfg.get("username") or cfg.get("token")),"allow_write":name=="nodered" and cfg.get("allow_write") is True}
            if name=="host_extension":
                result[name].update(local_renderer_detected=host_extension_client.local_renderer_available(),local_socket=cfg.get("transport")=="local_socket")
            if name=="host_extension" and cfg.get("url"):
                try:
                    proof=host_extension_client.probe(cfg)
                    result[name].update(reachable=True,z2m_logs_available=proof.get("z2m_logs_available") is True,
                        dashboard_rendering_available=proof.get("dashboard_rendering_available") is True and host_extension_client.secure_render_transport(cfg))
                except Exception:result[name].update(reachable=False,z2m_logs_available=False,dashboard_rendering_available=False)
            if name=="nodered":
                result[name].update(runtime_control=cfg.get("allow_write") is True and cfg.get("allow_runtime_control") is True,
                    package_changes=cfg.get("allow_write") is True and cfg.get("allow_confirmed_package_changes") is True,
                    log_messages=cfg.get("allow_log_messages") is True,debug_payload=cfg.get("allow_debug_payload") is True)
        except Exception:result[name]={"configured":False,"url":"","authentication":False,"allow_write":False,"invalid":True}
    candidates=supervisor_apps.discover(config_read,ws_read)
    setup=supervisor_apps.setup_candidates(candidates["candidates"],ws_read)
    # A configured file log is not proof of an actively reporting device.
    z2m={"source":"supervisor" if any(r["service"]=="zigbee2mqtt" for r in setup) else "not_configured"}
    if z2m["source"]=="not_configured" and config_root is not None:
        try:
            if __package__:
                from .z2m_logs import configured_log_root
            else:
                from z2m_logs import configured_log_root
            log_root=configured_log_root(Path(config_root))
            if log_root.is_dir() and not log_root.is_symlink():z2m.update(source="file_log",location="docker_mount" if log_root==Path("/z2m-logs") else "ha_config")
        except Exception:pass
    if z2m["source"]=="not_configured" and result.get("host_extension",{}).get("z2m_logs_available"):
        z2m["source"]="host_extension"
    return {"connections":result,"supervisor_candidates":setup,"zigbee2mqtt":z2m}
def configure(root,name,fields):
    permitted={"url","username","password","token","keep_credentials","allow_write"}
    if name not in NAMES or not isinstance(fields,dict) or set(fields) not in (permitted,permitted|{"confirm_binding"}):
        raise ValueError("Invalid connection settings")
    # Older management panels send an affirmative flag. A save by the authenticated
    # administrator is sufficient; the flag does not prove service identity.
    if fields.get("confirm_binding",True) is not True or any(type(fields[k]) is not bool for k in ("keep_credentials","allow_write")):
        raise ValueError("Invalid connection settings")
    for key in ("url","username","password","token"):
        v=fields[key]
        if not isinstance(v,str) or len(v)>512 or any(ord(c)<32 or ord(c)==127 for c in v):raise ValueError("Invalid credentials or address")
    path=_path(root,name);deadline=time.monotonic()+25
    with LOCK:
        before=_read(path)
        try:old=_old(root,name)
        except Exception:
            if fields["keep_credentials"]:raise
            old={}
        url=_local(fields["url"])
        if fields["keep_credentials"]:
            if old.get("url")!=url or any(fields[k] for k in ("username","password","token")):raise ValueError("Credentials may be reused only at the exact same address")
            username,password,token=(old.get(k,"") for k in ("username","password","token"))
        else:username,password,token=(fields[k] for k in ("username","password","token"))
        if name=="host_extension":
            if username or password or fields["allow_write"]:raise ValueError("Host extension is read-only and uses only its access key")
            cfg=host_extension_client.validate(url,token)
            result=host_extension_client.probe(cfg)
        elif name=="go2rtc":
            if token or fields["allow_write"]:raise ValueError("go2rtc only provides approved still images")
            cfg=image_access.validate_go2rtc(url,username,password)
            result={"configured":True,"reachable":True,"stream_count":len(image_access.streams(cfg)),"read_only":True}
        elif name=="matter_hub":
            if token or fields["allow_write"]:raise ValueError("Matter Hub is read-only")
            cfg=matter_hub.validate_config(url,username,password)
            proof=matter_hub.probe(cfg)
            if proof.get("status")!="ok" or proof.get("ha_connected") is not True:raise ValueError("Matter Hub connection unavailable")
            result={"configured":True,"reachable":True,"bridge_count":proof["bridge_count"],"read_only":True}
        else:
            cfg=dict(old) if old.get("url")==url else {}
            cfg.update(url=url,username=username,password=password,token=token,allow_write=fields["allow_write"])
            if cfg.get("account_write") is False and cfg["allow_write"]:raise ValueError("Configured account is read-only")
            cfg=nodered.validate_settings(cfg)
            if nodered.has_admin_auth(cfg) and not (username or token):raise ValueError("Authentication required")
            state=nodered.snapshot(cfg)
            result={"configured":True,"reachable":True,"node_count":len(state["flows"]),"allow_write":fields["allow_write"]}
        if time.monotonic()>deadline or _read(path)!=before:raise ValueError("Connection test expired or configuration changed")
        if name=="go2rtc":
            with image_access.ADMIN_IMAGE_LOCK:
                if old.get("url")!=cfg["url"]:image_access.revoke_go2rtc(Path(root).parent)
                _atomic_json(path,cfg)
        else:_atomic_json(path,cfg)
        return result
def disconnect(root,name):
    path=_path(root,name)
    with LOCK:
        old=_read(path)
        if name=="matter_hub":_atomic_json(path,{"url":"","username":"","password":""})
        elif name=="go2rtc":
            with image_access.ADMIN_IMAGE_LOCK:
                image_access.revoke_go2rtc(Path(root).parent)
                path.unlink(missing_ok=True)
        elif old is not None:
            path.unlink()
            fd=os.open(path.parent,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
    return {"configured":False}


def pair_local_renderer(root):
    """Human-authorized pairing of the same-host optional app. No broad discovery."""
    path=_path(root,"host_extension")
    with LOCK:
        cfg=host_extension_client.discover_local_renderer()
        if not cfg:raise ValueError("No accessible local dashboard renderer")
        if _read(path) is not None:raise ValueError("Remove existing renderer connection before pairing")
        proof=host_extension_client.probe(cfg)
        if proof.get("dashboard_rendering_available") is not True or proof.get("dashboard_private_relay") is not True or proof.get("dashboard_security_status")!="isolated":raise ValueError("Local dashboard renderer security prerequisites unavailable")
        _atomic_json(path,cfg)
        return {"configured":True,"dashboard_rendering_available":True}
