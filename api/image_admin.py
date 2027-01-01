"""Local HA administrator image permissions and bounded screenshot import."""
from __future__ import annotations
import base64,json,os,threading,time
from pathlib import Path
if __package__:
    from .image_reads import ImageReadError,read_policy,validate_policy,normalize,SLOTS,DASHBOARD,MAX_POLICY
else:
    from image_reads import ImageReadError,read_policy,validate_policy,normalize,SLOTS,DASHBOARD,MAX_POLICY

ADMIN_IMAGE_LOCK=threading.RLock()
MAX_ADMIN_UPLOAD=950_000  # base64; bounded local administrator IPC frame


def _atomic_private_json(path,value):
    import tempfile
    fd,tmp=tempfile.mkstemp(prefix=".forge-image-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as handle:
            os.fchmod(handle.fileno(),0o600);json.dump(value,handle,separators=(",",":"),allow_nan=False);handle.flush();os.fsync(handle.fileno())
        os.replace(tmp,path)
        directory=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:Path(tmp).unlink(missing_ok=True)


def set_policy_entry(path,category,target,enabled,aliases=()):
    if category not in ("entities","dashboards","screenshots","assets") or not isinstance(target,str) or type(enabled) is not bool:raise ImageReadError(422,"Invalid image permission")
    # Validate the target even when removing it, and serialize local writers.
    targets={target,*aliases};validate_policy({category:sorted(targets)})
    with ADMIN_IMAGE_LOCK:
        before=read_policy(path);desired={key:list(values) for key,values in before.items()}
        values=set(desired[category]);values.add(target) if enabled else values.difference_update(targets)
        desired[category]=sorted(values);desired=validate_policy(desired)
        if len(json.dumps(desired).encode())>MAX_POLICY:raise ImageReadError(413,"Image policy exceeds limit")
        if read_policy(path)!=before:raise ImageReadError(409,"Image permission changed; refresh settings")
        _atomic_private_json(path,desired)
        # Revoking a screenshot grant also removes the associated imported
        # snapshot, avoiding unintended disclosure if the grant is re-enabled.
        if category=="screenshots" and not enabled:
            folder=path.parent/"dashboard-snapshots"
            if folder.exists() and not folder.is_symlink() and folder.is_dir():
                for item in targets:(folder/(item+".json")).unlink(missing_ok=True)
        return read_policy(path)


def store_snapshot(policy_path,dashboard,encoded,mime):
    if not isinstance(dashboard,str) or not DASHBOARD.fullmatch(dashboard) or not isinstance(encoded,str) or len(encoded)>MAX_ADMIN_UPLOAD or mime not in ("image/jpeg","image/png"):raise ImageReadError(422,"Invalid dashboard snapshot upload")
    if not SLOTS.acquire(blocking=False):raise ImageReadError(429,"Image processing busy")
    try:
        with ADMIN_IMAGE_LOCK:
            policy=read_policy(policy_path)
            if dashboard not in policy["screenshots"]:raise ImageReadError(403,"Dashboard screenshot not approved")
            try:raw=base64.b64decode(encoded,validate=True)
            except (ValueError,TypeError):raise ImageReadError(422,"Invalid base64 image") from None
            normalized=normalize(raw,mime)
            directory=policy_path.parent/"dashboard-snapshots";directory.mkdir(mode=0o700,exist_ok=True)
            if directory.is_symlink() or not directory.is_dir() or directory.stat().st_mode&0o077:raise ImageReadError(403,"Unsafe snapshot directory")
            if read_policy(policy_path)!=policy:raise ImageReadError(409,"Image policy changed during upload")
            stamp=int(time.time());path=directory/(dashboard+".json")
            _atomic_private_json(path,{"dashboard":dashboard,"imported_at":stamp,"mime_type":normalized["mime_type"],"data":normalized["data"]})
            return {"dashboard":dashboard,"imported_at":stamp,**{k:normalized[k] for k in ("mime_type","width","height","bytes")},"capture_timestamp_known":False}
    finally:SLOTS.release()
