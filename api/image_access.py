"""Additional per-view and explicitly configured go2rtc image permissions.

The legacy exact image decoder/policy is deliberately unchanged. This second
private policy grants only named dashboard views and registered go2rtc stills.
Nothing is approved by discovery, and no caller URL or arbitrary source string
is passed to the streaming gateway.
"""
from __future__ import annotations
import hashlib,ipaddress,json,re,socket,time
from pathlib import Path
from urllib.parse import urlsplit
if __package__:
    from .image_reads import ImageReadError,DASHBOARD,MAX_POLICY,MAX_INPUT,SLOTS,_bounded_file,normalize,dashboard_sources,SNAPSHOT_MAX_AGE
    from .image_admin import ADMIN_IMAGE_LOCK,_atomic_private_json
else:
    from image_reads import ImageReadError,DASHBOARD,MAX_POLICY,MAX_INPUT,SLOTS,_bounded_file,normalize,dashboard_sources,SNAPSHOT_MAX_AGE
    from image_admin import ADMIN_IMAGE_LOCK,_atomic_private_json

VIEW = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
STREAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,127}")
HEX = re.compile(r"[a-f0-9]{64}")
PRIVATE=tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","127.0.0.0/8","fc00::/7","::1/128"))
CATEGORIES=("dashboard_views","screenshot_views","go2rtc_streams")


def view_key(target):
    if not isinstance(target,str) or target.count("/")!=1:return False
    dashboard,view=target.split("/")
    return bool(DASHBOARD.fullmatch(dashboard) and VIEW.fullmatch(view) and not view.isdecimal())


def empty_scope():return {**{k:[] for k in CATEGORIES},"go2rtc_origin":""}

def _unique(pairs):
    obj={}
    for key,value in pairs:
        if key in obj:raise ValueError("Duplicate image access key")
        obj[key]=value
    return obj


def read_scope(folder):
    path=Path(folder)/"image-scopes.json"
    try:raw=_bounded_file(path.parent,[path.name],MAX_POLICY,private=True)
    except FileNotFoundError:return empty_scope()
    except OSError:raise ImageReadError(403,"Unsafe image scope file") from None
    try:
        data=json.loads(raw,object_pairs_hook=_unique)
        if not isinstance(data,dict) or set(data)!=set(empty_scope()):raise ValueError
        for k in CATEGORIES:
            vals=data[k];valid=(lambda v:isinstance(v,str) and STREAM.fullmatch(v)) if k=="go2rtc_streams" else view_key
            if not isinstance(vals,list) or len(vals)>256 or any(not valid(x) for x in vals) or len(set(vals))!=len(vals):raise ValueError
        origin=data["go2rtc_origin"]
        if not isinstance(origin,str) or (origin and not HEX.fullmatch(origin)) or (data["go2rtc_streams"] and not origin):raise ValueError
        return data
    except (ValueError,TypeError,RecursionError):raise ImageReadError(503,"Invalid image scope policy") from None


def _scope_write(folder,data):
    if len(json.dumps(data).encode())>MAX_POLICY:raise ImageReadError(413,"Image scope policy exceeds limit")
    _atomic_private_json(Path(folder)/"image-scopes.json",data)


def clear_scope(folder):
    with ADMIN_IMAGE_LOCK:
        _scope_write(folder,empty_scope())
        base=Path(folder)/"dashboard-view-snapshots"
        if base.is_dir() and not base.is_symlink():remove_dashboard_views(folder,[d.name for d in base.iterdir() if DASHBOARD.fullmatch(d.name)])

def revoke_go2rtc(folder):
    with ADMIN_IMAGE_LOCK:
        data=read_scope(folder)
        if data["go2rtc_streams"] or data["go2rtc_origin"]:
            data.update(go2rtc_streams=[],go2rtc_origin="");_scope_write(folder,data)


def _origin_binding(cfg):return hashlib.sha256(cfg["url"].encode()).hexdigest() if cfg else ""


def visible_scope(scope,cfg):
    return {k:list(scope[k]) if k!="go2rtc_streams" or scope["go2rtc_origin"]==_origin_binding(cfg) else [] for k in CATEGORIES}


def set_scope(folder,category,target,enabled,cfg=None,aliases=()):
    if category not in CATEGORIES or type(enabled) is not bool:raise ImageReadError(422,"Invalid image scope")
    if category=="go2rtc_streams":
        if not isinstance(target,str) or not STREAM.fullmatch(target):raise ImageReadError(422,"Invalid go2rtc stream")
        if enabled and (not cfg or target not in streams(cfg)):raise ImageReadError(404,"Configured go2rtc stream not found")
        targets={target}
    else:
        if not view_key(target):raise ImageReadError(422,"Exact named dashboard view required")
        d,v=target.split("/");targets={target,*[a+"/"+v for a in aliases]}
    with ADMIN_IMAGE_LOCK:
        if category=="go2rtc_streams" and enabled and load_go2rtc(folder)!=cfg:raise ImageReadError(409,"go2rtc connection changed; refresh")
        before=read_scope(folder);data={**before}
        if category=="go2rtc_streams" and enabled and before["go2rtc_origin"]!=_origin_binding(cfg):
            data[category]=[];data["go2rtc_origin"]=_origin_binding(cfg)
        vals=set(data[category]);vals.add(target) if enabled else vals.difference_update(targets)
        if len(vals)>256:raise ImageReadError(413,"Too many image approvals")
        data[category]=sorted(vals)
        if read_scope(folder)!=before:raise ImageReadError(409,"Image scope changed; refresh")
        _scope_write(folder,data)
        if category=="screenshot_views" and not enabled:
            for k in targets:_remove_view_snapshot(folder,k)
        return data


def view_rows(document):
    views=document.get("views",[]) if isinstance(document,dict) else []
    if not isinstance(views,list):return []
    paths=[v.get("path") for v in views if isinstance(v,dict) and isinstance(v.get("path"),str)]
    out=[]
    for i,v in enumerate(views[:256]):
        if not isinstance(v,dict):continue
        p=v.get("path");safe=bool(isinstance(p,str) and VIEW.fullmatch(p) and not p.isdecimal() and paths.count(p)==1)
        title=v.get("title") or (p if isinstance(p,str) else None) or f"#{i+1}"
        out.append({"path":p if safe else None,"index":i,"title":str(title)[:120],"subview":v.get("subview") is True,"scopable":safe,"visible_users":[row["user"] for row in v["visible"] if isinstance(row,dict) and isinstance(row.get("user"),str)] if isinstance(v.get("visible"),list) else None,"hidden":v.get("visible") is False})
    return out


def exact_view(document,view):
    row=next((v for v in view_rows(document) if v["scopable"] and v["path"]==view),None)
    if row is None:raise ImageReadError(404,"Named dashboard view unavailable or ambiguous")
    return row


def approved_render_templates(document,view=None,*,extended=False):
    """Only exact template strings from the approved whole dashboard or view."""
    if not isinstance(document,dict):return []
    scope=document
    if view is not None:
        views=document.get("views",[])
        if view.isdecimal():
            row=next((v for i,v in enumerate(views) if isinstance(v,dict) and (str(i)==view or v.get("path")==view)),None)
        else:row=views[exact_view(document,view)["index"]]
        if row is None:return []
        scope=row
    count,per_item,budget=(128,16*1024,192*1024) if extended else (32,2048,4000)
    found=[];seen=set();stack=[scope];scanned=0;used=2
    # Follow the actual dashboard order: the first visible view is rendered first.
    while stack and scanned<20000 and len(found)<count:
        value=stack.pop();scanned+=1
        if isinstance(value,dict):stack.extend(reversed(tuple(value.values())))
        elif isinstance(value,list):stack.extend(reversed(value))
        elif isinstance(value,str) and ("{{" in value or "{%" in value) and value not in seen and len(value)<=per_item:
            size=len(json.dumps(value,ensure_ascii=True).encode())+(2 if found else 0)
            if (not extended or len(value.encode())<=per_item) and used+size<=budget:
                found.append(value);seen.add(value);used+=size
    return found

def scoped_allowed(policy,scope,category,aliases,view=None):
    if any(d in policy[category] for d in aliases):return True
    if view is None:return False
    key="dashboard_views" if category=="dashboards" else "screenshot_views"
    return any(d+"/"+view in scope[key] for d in aliases)


def sources_for_view(document,policy,view):
    row=exact_view(document,view);index=row["index"]
    result=dashboard_sources({"views":[document["views"][index]]},policy)
    for item in result["sources"]:item["pointer"]=item["pointer"].replace("/views/0",f"/views/{index}",1)
    return result


def _view_snapshot_path(folder,target):
    if not view_key(target):raise ImageReadError(422,"Invalid view screenshot target")
    dashboard,view=target.split("/");return Path(folder)/"dashboard-view-snapshots"/dashboard/(view+".json")


def _remove_view_snapshot(folder,target):
    path=_view_snapshot_path(folder,target)
    if path.parent.parent.is_symlink() or path.parent.is_symlink():return
    path.unlink(missing_ok=True)


def remove_dashboard_views(folder,dashboards):
    base=Path(folder)/"dashboard-view-snapshots"
    if base.is_symlink():return
    for d in dashboards:
        if not DASHBOARD.fullmatch(d):continue
        directory=base/d
        if directory.is_symlink() or not directory.is_dir():continue
        for path in directory.iterdir():
            if path.name.endswith(".json") and view_key(d+"/"+path.name[:-5]):path.unlink(missing_ok=True)


def store_view_snapshot(folder,target,encoded,mime,allowed,still_allowed):
    import base64
    if not view_key(target) or not isinstance(encoded,str) or len(encoded)>950000 or mime not in ("image/jpeg","image/png"):raise ImageReadError(422,"Invalid view screenshot")
    if not SLOTS.acquire(blocking=False):raise ImageReadError(429,"Image processing busy")
    try:
        with ADMIN_IMAGE_LOCK:
            if not allowed():raise ImageReadError(403,"View screenshot not approved")
            try:raw=base64.b64decode(encoded,validate=True)
            except (ValueError,TypeError):raise ImageReadError(422,"Invalid screenshot encoding") from None
            normalized=normalize(raw,mime)
            path=_view_snapshot_path(folder,target)
            for directory in (path.parent.parent,path.parent):
                directory.mkdir(mode=0o700,exist_ok=True)
                if directory.is_symlink() or not directory.is_dir() or directory.stat().st_mode&0o077:raise ImageReadError(403,"Unsafe screenshot directory")
            if not still_allowed():raise ImageReadError(409,"Image permission changed")
            stamp=int(time.time());_atomic_private_json(path,{"target":target,"imported_at":stamp,"mime_type":normalized["mime_type"],"data":normalized["data"]})
            return {"target":target,"imported_at":stamp,"bytes":normalized["bytes"],"capture_timestamp_known":False}
    finally:SLOTS.release()


def view_snapshot(folder,target):
    import base64
    try:
        if not view_key(target):raise ImageReadError(422,"Invalid view screenshot target")
        dashboard,view=target.split("/");raw=_bounded_file(Path(folder),["dashboard-view-snapshots",dashboard,view+".json"],MAX_INPUT*2,private=True);record=json.loads(raw)
        if set(record)!={"target","imported_at","mime_type","data"} or record["target"]!=target or type(record["imported_at"]) is not int or not 0<=time.time()-record["imported_at"]<=SNAPSHOT_MAX_AGE:raise ImageReadError(409,"View screenshot absent or expired")
        return normalize(base64.b64decode(record["data"],validate=True),record["mime_type"]),record["imported_at"]
    except FileNotFoundError:raise ImageReadError(404,"No imported view screenshot") from None
    except (OSError,ValueError,TypeError,RecursionError) as exc:
        if isinstance(exc,ImageReadError):raise
        raise ImageReadError(403,"Invalid private view screenshot") from None


def validate_go2rtc(url,username="",password=""):
    try:
        if not all(isinstance(v,str) and len(v)<=512 and not any(ord(c)<32 or ord(c)==127 for c in v) for v in (url,username,password)):raise ValueError
        p=urlsplit(url)
        if p.scheme not in {"http","https"} or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in {"","/"} or not 1<= (p.port or (443 if p.scheme=="https" else 80))<=65535 or bool(username)!=bool(password) or ":" in username:raise ValueError
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+",p.hostname):raise ValueError
        return {"url":url.rstrip("/"),"username":username,"password":password}
    except (ValueError,TypeError):raise ValueError("Invalid private go2rtc address or credentials") from None


def load_go2rtc(folder):
    path=Path(folder)/"go2rtc.json"
    try:raw=_bounded_file(path.parent,[path.name],8192,private=True)
    except FileNotFoundError:return {}
    except OSError:raise ImageReadError(403,"Unsafe go2rtc configuration") from None
    try:
        cfg=json.loads(raw)
        if not isinstance(cfg,dict) or set(cfg)!={"url","username","password"}:raise ValueError
        return validate_go2rtc(**cfg)
    except (ValueError,TypeError,RecursionError):raise ImageReadError(503,"Invalid go2rtc configuration") from None


def _pinned_origin(cfg):
    p=urlsplit(cfg["url"]);port=p.port or (443 if p.scheme=="https" else 80)
    try:addresses=[ipaddress.ip_address(x[4][0]) for x in socket.getaddrinfo(p.hostname,port,type=socket.SOCK_STREAM)]
    except OSError:raise ImageReadError(503,"go2rtc is not reachable") from None
    if not addresses or any(not any((a.ipv4_mapped if isinstance(a,ipaddress.IPv6Address) and a.ipv4_mapped else a) in n for n in PRIVATE) for a in addresses):raise ImageReadError(403,"go2rtc must use a private address")
    address=str(addresses[0]);host=f"[{address}]" if ":" in address else address
    return f"{p.scheme}://{host}:{port}",p.netloc,p.hostname


def _get(cfg,path,params=None,pinned=None):
    import httpx
    if path not in {"/api/streams","/api/frame.jpeg"}:raise ImageReadError(403,"Unsupported go2rtc operation")
    origin,host,sni=pinned or _pinned_origin(cfg);deadline=time.monotonic()+12;limit=MAX_INPUT if path=="/api/frame.jpeg" else 1024*1024
    try:
        auth=(cfg["username"],cfg["password"]) if cfg["username"] else None
        with httpx.Client(timeout=5,follow_redirects=False,trust_env=False,auth=auth) as client:
            with client.stream("GET",origin+path,params=params,headers={"Host":host,"Accept":"image/jpeg" if path=="/api/frame.jpeg" else "application/json","Accept-Encoding":"identity"},extensions={"sni_hostname":sni}) as response:
                if response.status_code!=200:raise ImageReadError(503,"go2rtc authentication, stream or JPEG snapshot unavailable")
                if response.headers.get("content-encoding","identity").lower() not in {"","identity"}:raise ImageReadError(415,"Encoded go2rtc response unavailable")
                mime=response.headers.get("content-type","").split(";",1)[0].strip().lower()
                if mime!=("image/jpeg" if path=="/api/frame.jpeg" else "application/json"):raise ImageReadError(415,"go2rtc response type unsupported")
                body=bytearray()
                for chunk in response.iter_raw(65536):
                    if len(body)+len(chunk)>limit or time.monotonic()>deadline:raise ImageReadError(413,"go2rtc response exceeded read budget")
                    body.extend(chunk)
                return bytes(body)
    except (httpx.HTTPError,ValueError,RecursionError) as exc:
        if isinstance(exc,ImageReadError):raise
        raise ImageReadError(502,"go2rtc request failed") from None


def streams(cfg,pinned=None):
    if not cfg:return []
    try:data=json.loads(_get(cfg,"/api/streams",pinned=pinned),object_pairs_hook=_unique)
    except ValueError as exc:
        if isinstance(exc,ImageReadError):raise
        raise ImageReadError(502,"go2rtc stream inventory unavailable") from None
    if not isinstance(data,dict) or len(data)>1024:raise ImageReadError(502,"Invalid go2rtc stream inventory")
    # Never retain or return producers, URLs, credentials or consumer details.
    return sorted(k for k in data if isinstance(k,str) and STREAM.fullmatch(k))[:256]


def capture_go2rtc(cfg,stream):
    # go2rtc can accept raw URLs as src. Never allow that or unregistered aliases.
    if not cfg or not isinstance(stream,str) or not STREAM.fullmatch(stream):raise ImageReadError(404,"Approved go2rtc stream not registered")
    pinned=_pinned_origin(cfg)
    if stream not in streams(cfg,pinned):raise ImageReadError(404,"Approved go2rtc stream not registered")
    return normalize(_get(cfg,"/api/frame.jpeg",{"src":stream},pinned=pinned),"image/jpeg")


def candidate_cards(document):
    """Only literal known camera-card fields, no automatic network requests."""
    result=[];stack=[document];visited=0
    while stack and len(result)<128 and visited<10000:
        v=stack.pop();visited+=1
        if isinstance(v,list):stack.extend(v[:max(0,10000-visited-len(stack))]);continue
        if not isinstance(v,dict):continue
        if v.get("type")=="custom:advanced-camera-card" and isinstance(v.get("cameras"),list):
            for camera in v["cameras"][:128]:
                g=camera.get("go2rtc") if isinstance(camera,dict) else None
                if not isinstance(g,dict) or not isinstance(g.get("stream"),str) or not STREAM.fullmatch(g["stream"]):continue
                try:url=validate_go2rtc(g.get("url"))["url"]
                except ValueError:continue
                result.append({"url":url,"stream":g["stream"],"title":str(camera.get("title") or g["stream"])[:120]})
                if len(result)>=128:break
        for k in ("views","sections","cards","card"):
            if isinstance(v.get(k),(list,dict)):stack.append(v[k])
    return result
