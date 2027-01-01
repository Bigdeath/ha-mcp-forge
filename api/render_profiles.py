"""Exact local administrator grants for profile-specific dashboard rendering.

This policy never confers a HA identity or a token. The renderer gets the
selected read-only projection of an explicitly authorized dashboard.
"""
from __future__ import annotations
import json,re,secrets
from pathlib import Path
if __package__:
    from .image_reads import DASHBOARD,MAX_POLICY,ImageReadError,_bounded_file
    from .image_admin import ADMIN_IMAGE_LOCK,_atomic_private_json
else:
    from image_reads import DASHBOARD,MAX_POLICY,ImageReadError,_bounded_file
    from image_admin import ADMIN_IMAGE_LOCK,_atomic_private_json
PROFILE=re.compile(r"[a-f0-9]{32}")
MODES={"block","confirm","allow"}
REV=re.compile(r"[a-f0-9]{32}")

def valid(profile,dashboard,view):
    return isinstance(profile,str) and PROFILE.fullmatch(profile) and isinstance(dashboard,str) and DASHBOARD.fullmatch(dashboard) and (view is None or isinstance(view,str) and DASHBOARD.fullmatch(view))

def key(profile,dashboard,view):
    if not valid(profile,dashboard,view):raise ImageReadError(422,"Exact profile and dashboard required")
    return profile+"/"+dashboard+("/"+view if view is not None else "")

def load(folder):
    p=Path(folder)/"image-profiles.json"
    try:raw=_bounded_file(p.parent,[p.name],MAX_POLICY,private=True)
    except FileNotFoundError:return {}
    except OSError:raise ImageReadError(403,"Unsafe dashboard profile policy") from None
    try:
        data=json.loads(raw)
        if not isinstance(data,dict) or len(data)>256:raise ValueError
        for k,r in data.items():
            parts=k.split("/")
            if len(parts) not in (2,3) or not valid(parts[0],parts[1],parts[2] if len(parts)==3 else None):raise ValueError
            if not isinstance(r,dict) or set(r)!={"mode","sidebar","revision"} or r["mode"] not in MODES or type(r["sidebar"]) is not bool or not isinstance(r["revision"],str) or not REV.fullmatch(r["revision"]):raise ValueError
        return data
    except (ValueError,TypeError,AttributeError):raise ImageReadError(503,"Invalid dashboard profile policy") from None

def rule(folder,profile,dashboard,view):
    policy=load(folder);exact=key(profile,dashboard,view)
    r=policy.get(exact)
    if r is None and view is not None:r=policy.get(key(profile,dashboard,None))
    return r or {"mode":"block","sidebar":False,"revision":""}

def set_rule(folder,profile,dashboard,view,mode,sidebar):
    k=key(profile,dashboard,view)
    if mode not in MODES or type(sidebar) is not bool:raise ImageReadError(422,"Invalid profile permission")
    with ADMIN_IMAGE_LOCK:
        p=load(folder);p[k]={"mode":mode,"sidebar":sidebar if mode!="block" else False,"revision":secrets.token_hex(16)}
        if len(p)>256 or len(json.dumps(p).encode())>MAX_POLICY:raise ImageReadError(413,"Dashboard profile policy exceeds limit")
        _atomic_private_json(Path(folder)/"image-profiles.json",p)
        return p

def approvals_mode(folder,changes):
    """Called by the existing local approval ledger, including decision/claim."""
    if not changes or any(c.get("kind")!="dashboard_profile_render" for c in changes):return "block"
    for c in changes:
        r=rule(folder,c.get("profile_id"),c.get("dashboard"),c.get("view"))
        if r["revision"]!=c.get("policy_revision") or r["mode"]!="confirm" or c.get("include_sidebar") and not r["sidebar"]:return "block"
    return "confirm"

def visible(view,profile_id):
    visibility=view.get("visible",True) if isinstance(view,dict) else False
    if visibility is False:return False
    if isinstance(visibility,list):return any(isinstance(v,dict) and v.get("user")==profile_id for v in visibility)
    return visibility is True or visibility is None

def project_dashboard(document,view,profile_id,view_allowed=None):
    """Preserve actual selected-profile view visibility without exposing others."""
    from copy import deepcopy
    if not isinstance(document,dict):return None
    rows=document.get("views",[])
    if not isinstance(rows,list):raise ImageReadError(422,"Invalid dashboard configuration")
    projected=deepcopy(document)
    if view is not None:
        matches=[(i,r) for i,r in enumerate(rows) if isinstance(r,dict) and (r.get("path")==view or (view.isdecimal() and str(i)==view))]
        if len(matches)!=1:raise ImageReadError(404,"Dashboard view unavailable")
        index,row=matches[0]
        if not visible(row,profile_id):raise ImageReadError(403,"This view is not visible to the selected profile")
        row=deepcopy(row)
        if view.isdecimal():row["path"]=view
        projected["views"]=[row]
    else:
        projected["views"]=[]
        for i,r in enumerate(rows):
            if not visible(r,profile_id):continue
            path=r.get("path") or str(i)
            if view_allowed is not None and not view_allowed(path):continue
            row=deepcopy(r)
            if not row.get("path"):row["path"]=str(i)
            projected["views"].append(row)
        if rows and not projected["views"]:raise ImageReadError(403,"No dashboard views visible to the selected profile")
    if len(json.dumps(projected,ensure_ascii=True).encode())>256*1024:raise ImageReadError(413,"Profile dashboard configuration exceeds safe limit")
    return projected
