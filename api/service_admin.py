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

# Individually selected, read-only log files. The MCP side gets an opaque ID,
# never a path expansion or permission to select another file.
LOG_LIMIT=32
LOG_BYTES=128*1024

def _log_config(root):
    path=Path(root).parent/"external-logs.json"
    raw=_read(path)
    rows=json.loads(raw) if raw else {}
    import re
    if not isinstance(rows,dict) or len(rows)>LOG_LIMIT or any(
        not re.fullmatch(r"[a-f0-9]{20}",key) or not isinstance(row,dict) or set(row) not in ({"name","path"},{"name","path","enabled"}) or type(row.get("enabled",True)) is not bool or
        not isinstance(row["name"],str) or not isinstance(row["path"],str) for key,row in rows.items()
    ):raise ValueError("Invalid log sources")
    return path,rows

def _open_log(value):
    import re
    if not isinstance(value,str) or len(value)>1024 or any(ord(c)<32 for c in value) or not value.startswith("/"):
        raise ValueError("Absolute log file path required")
    parts=value.split("/")[1:]
    if not parts or any(not part or part.startswith(".") for part in parts) or parts[0] in {"proc","sys","dev","run"}:
        raise ValueError("Unsafe log path")
    name=parts[-1]
    if not (re.fullmatch(r".+\.(?:log|txt)(?:\.[0-9]+)?",name,re.I) or name in {"syslog","messages","authlog"}):
        raise ValueError("Select an individual text log file")
    if any(re.search(r"(?i)(?:password|passwd|secret|credential|private[_-]?key|token|shadow|authorized_keys)",part) for part in parts):
        raise ValueError("Sensitive file is not a log source")
    fd=os.open("/",os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd);fd=child
        result=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
        info=os.fstat(result)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            os.close(result);raise ValueError("Regular log file required")
        return result
    finally:os.close(fd)

def log_candidates(root,config_root,share_root=Path("/share")):
    """List safe file names only for the local administrator on demand."""
    import re
    approved={row["path"] for row in log_sources(root,admin=True)}
    found=[];seen=set();remaining=4000;deadline=time.monotonic()+1.5;truncated=False
    deny_dirs={"ssh","secrets","credentials","backups","backup","custom_components","www","deps","blueprints","tts","media"}
    def walk(fd,parent,depth):
        nonlocal remaining,truncated
        if remaining<=0 or len(found)>=100 or time.monotonic()>deadline:
            truncated=True;return
        children=[]
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    remaining-=1
                    if remaining<0 or len(found)>=100 or time.monotonic()>deadline:
                        truncated=True;break
                    name=entry.name;path=str(parent/name)
                    if name.startswith(".") or name.casefold() in deny_dirs or re.search(r"(?i)(?:password|passwd|secret|credential|private[_-]?key|token|shadow|authorized_keys)",name):continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth<5:children.append(name)
                            else:truncated=True
                        elif entry.is_file(follow_symlinks=False) and (re.fullmatch(r".+\.log(?:\.[0-9]+)?",name,re.I) or re.fullmatch(r"log\.txt(?:\.[0-9]+)?",name,re.I) or name in {"syslog","messages","authlog"} or ("forge-logs" in parent.parts and re.fullmatch(r".+\.txt(?:\.[0-9]+)?",name,re.I))):
                            if path in approved or path in seen:continue
                            log_fd=_open_log(path);os.close(log_fd)
                            seen.add(path);found.append({"path":path,"name":name})
                    except (OSError,ValueError):continue
            # Prefer files in the current directory before descending.
            for name in sorted(children,key=lambda x:(x not in {"forge-logs","zigbee2mqtt","nodered","log","logs"},x.casefold())):
                if remaining<=0 or len(found)>=100 or time.monotonic()>deadline:
                    truncated=True;break
                try:
                    child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    try:walk(child,parent/name,depth+1)
                    finally:os.close(child)
                except OSError:continue
        except OSError:pass
    for base in dict.fromkeys((Path(config_root),Path(share_root),Path("/z2m-logs"))):
        # Traverse each parent without symlinks, including the scan root.
        try:
            if not base.is_absolute() or base==Path("/"):continue
            fd=os.open("/",os.O_RDONLY|os.O_DIRECTORY)
            try:
                for part in base.parts[1:]:
                    child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    os.close(fd);fd=child
                walk(fd,base,0)
            finally:os.close(fd)
        except OSError:continue
    return {"files":sorted(found,key=lambda row:row["path"].casefold()),"truncated":truncated}


def z2m_log_policy(root):
    # Missing policy preserves existing installations. Invalid policy fails closed.
    try:
        raw=_read(Path(root).parent/"z2m-log-policy.json")
        value=json.loads(raw) if raw is not None else {"history":True,"live":True}
        if set(value)!={"history","live"} or any(type(v) is not bool for v in value.values()):raise ValueError
        return value
    except (OSError,ValueError,TypeError,AttributeError):return {"history":False,"live":False}


def z2m_log_set(root,source,enabled):
    if source not in {"history","live"} or type(enabled) is not bool:raise ValueError("Invalid log setting")
    with LOCK:
        value=z2m_log_policy(root);value[source]=enabled
        _atomic_json(Path(root).parent/"z2m-log-policy.json",value)
        return value


def log_sources(root,*,admin=False):
    with LOCK:
        _,rows=_log_config(root)
        result=[]
        for ident,row in sorted(rows.items()):
            if not admin and not row.get("enabled",True):continue
            available=False
            try:
                fd=_open_log(row["path"]);os.close(fd);available=True
            except (OSError,ValueError):pass
            result.append({"id":ident,"name":row["name"],"available":available,**({"path":row["path"],"enabled":row.get("enabled",True)} if admin else {})})
        return result

def log_change(root,action,ident,name,path):
    import secrets
    with LOCK:
        file,rows=_log_config(root)
        if action=="add":
            if ident or not isinstance(name,str) or not 1<=len(name.strip())<=80 or any(ord(c)<32 for c in name) or len(rows)>=LOG_LIMIT:
                raise ValueError("Invalid log source")
            fd=_open_log(path)
            os.close(fd)
            if any(row["path"]==path for row in rows.values()):raise ValueError("Log source already approved")
            ident=secrets.token_hex(10)
            rows[ident]={"name":name.strip(),"path":path,"enabled":True}
        elif action in {"enable","disable"}:
            if name or path or ident not in rows:raise ValueError("Unknown log source")
            rows[ident]["enabled"]=action=="enable"
        elif action=="remove":
            if name or path or ident not in rows:raise ValueError("Unknown log source")
            del rows[ident]
        else:raise ValueError("Invalid log operation")
        _atomic_json(file,rows)
        return {"id":ident,"operation":action}

def log_tail(root,payload,redact,secret_marker):
    if not isinstance(payload,dict) or set(payload)-{"id","lines","search"}:
        raise ValueError("Invalid log request")
    ident=payload.get("id")
    lines=payload.get("lines",30);needle=payload.get("search","")
    if not isinstance(ident,str) or type(lines) is not int or not 1<=lines<=200 or not isinstance(needle,str) or len(needle)>256:
        raise ValueError("Invalid log request")
    with LOCK:
        _,rows=_log_config(root)
        if ident not in rows or not rows[ident].get("enabled",True):raise PermissionError("Log source not approved")
        row=rows[ident]
        with os.fdopen(_open_log(row["path"]),"rb") as stream:
            size=os.fstat(stream.fileno()).st_size
            stream.seek(max(0,size-LOG_BYTES))
            raw=stream.read(LOG_BYTES)
        if b"\x00" in raw:raise ValueError("Binary log file not supported")
        data=raw.decode("utf-8",errors="replace").splitlines()
        if size>LOG_BYTES and data:data=data[1:]
        matched=[line for line in data if needle.casefold() in line.casefold()]
        selected=matched[-lines:]
        # Drop credential-looking lines rather than guessing which fragments
        # of an arbitrary text format are safe. Limit individual line size.
        clean=["[REDACTED]" if secret_marker.search(line) else redact(line[:1200]) for line in selected]
        return {"id":ident,"name":row["name"],"lines":clean,"count":len(clean),
                "truncated":size>LOG_BYTES or len(matched)>lines or any(len(line)>1200 for line in selected)}
