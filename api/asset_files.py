"""Narrow HA web assets and Jinja templates with exact plans and byte backups."""
from __future__ import annotations
import base64,hashlib,json,os,re,secrets,stat,threading,time
from pathlib import Path
from fastapi import HTTPException
if __package__:
    from .persistence import _atomic_json
    from .image_reads import validate_static_image, ImageReadError
else:
    from persistence import _atomic_json
    from image_reads import validate_static_image, ImageReadError

ROOTS={"www","custom_templates"}
TEXT={".css",".js",".mjs",".html",".json",".txt",".md",".jinja"}
IMAGES={".png":"PNG",".jpg":"JPEG",".jpeg":"JPEG",".webp":"WEBP",".gif":"GIF"}
ACTIVE={".css",".js",".mjs",".html",".jinja"}
MAX_TEXT=512*1024
MAX_IMAGE=1024*1024
SEGMENT=re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,127}")
COMMANDS=("@asset_list","@asset_get","@asset_backups","@asset_plan","@asset_apply")
LOCK=threading.RLock()

def fail(code,message):raise HTTPException(code,message)
def checksum(raw):return hashlib.sha256(raw).hexdigest() if raw is not None else None
def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

def path_parts(path,folder=False):
    if not isinstance(path,str) or len(path)>512 or path.startswith("/") or "\\" in path:fail(422,"Invalid relative asset path")
    parts=path.rstrip("/").split("/") if folder else path.split("/")
    if not parts or parts[0] not in ROOTS or any(not SEGMENT.fullmatch(p) or p in {".",".."} for p in parts) or len(parts)>8:fail(403,"Asset path is outside supported folders")
    if folder:return parts
    if len(parts)<2:fail(422,"File name required")
    suffix=Path(parts[-1]).suffix.lower()
    if parts[0]=="custom_templates" and suffix!=".jinja":fail(403,"Custom templates must use .jinja")
    if parts[0]=="www" and suffix not in (TEXT|set(IMAGES))-{".jinja"}:fail(403,"Unsupported web asset type")
    return parts

def data_from_request(path,p):
    suffix=Path(path).suffix.lower()
    if suffix in TEXT:
        if set(p)&{"data_base64"} or not isinstance(p.get("content"),str):fail(422,"Text asset requires content")
        raw=p["content"].encode("utf-8")
        if len(raw)>MAX_TEXT or b"\x00" in raw:fail(413,"Text asset exceeds limit or is binary")
        if suffix==".jinja":
            from jinja2 import Environment,TemplateSyntaxError
            try:Environment(extensions=["jinja2.ext.do","jinja2.ext.loopcontrols"]).parse(p["content"])
            except TemplateSyntaxError:fail(422,"Invalid Jinja template syntax")
        return raw
    if suffix not in IMAGES or "content" in p or not isinstance(p.get("data_base64"),str) or len(p["data_base64"])>4*MAX_IMAGE//3+8:fail(422,"Image requires bounded base64 data")
    try:
        raw=base64.b64decode(p["data_base64"],validate=True)
        if not raw or len(raw)>MAX_IMAGE:raise ValueError
        validate_static_image(raw, IMAGES[suffix])
        return raw
    except ImageReadError as exc:
        if exc.status in {429,503,504}:fail(exc.status,str(exc))
        fail(422,"Invalid or oversized supported image")
    except Exception:fail(422,"Invalid or oversized supported image")

def info(path,raw):
    return {"path":path,"exists":raw is not None,"bytes":len(raw) if raw is not None else None,
            "sha256":checksum(raw),"binary":Path(path).suffix.lower() in IMAGES,
            "active_content":Path(path).suffix.lower() in ACTIVE}

class Assets:
    def __init__(self,root,backup,audit,redact):
        self.root=Path(root);self.backups=Path(backup)/"asset-file-history";self.audit=audit;self.redact=redact
    def _dir(self,parts,create=False):
        fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            for part in parts:
                try:child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                except FileNotFoundError:
                    if not create:raise
                    try:os.mkdir(part,0o755,dir_fd=fd)
                    except FileExistsError:pass
                    child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                os.close(fd);fd=child
            return fd
        except BaseException:os.close(fd);raise
    def _bytes(self,path):
        parts=path_parts(path);limit=MAX_IMAGE if Path(path).suffix.lower() in IMAGES else MAX_TEXT
        try:
            parent=self._dir(parts[:-1])
            try:fd=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
            finally:os.close(parent)
        except FileNotFoundError:return None
        except OSError:fail(403,"Unsafe asset path")
        with os.fdopen(fd,"rb") as handle:
            a=os.fstat(handle.fileno())
            if not stat.S_ISREG(a.st_mode) or a.st_nlink!=1 or a.st_size>limit:fail(413,"Asset unavailable or exceeds read limit")
            raw=handle.read(limit+1);b=os.fstat(handle.fileno())
            if len(raw)>limit or (a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns,a.st_ctime_ns)!=(b.st_dev,b.st_ino,b.st_size,b.st_mtime_ns,b.st_ctime_ns):fail(409,"Asset changed during read")
        return raw
    def list(self,p):
        if set(p)-{"path","q","offset","limit"} or "path" not in p:fail(422,"Directory path required")
        parts=path_parts(p["path"],True);q=p.get("q","");offset=p.get("offset",0);limit=p.get("limit",40)
        if not isinstance(q,str) or len(q)>128 or type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=200:fail(422,"Invalid asset list filters")
        try:fd=self._dir(parts)
        except FileNotFoundError:return {"items":[],"total_count":0,"next_offset":None,"exists":False}
        except OSError:fail(403,"Unsafe asset directory")
        rows=[]
        try:
            with os.scandir(fd) as entries:
                for i,entry in enumerate(entries):
                    if i>=4096:fail(413,"Directory exceeds listing limit; use a narrower path")
                    name=entry.name
                    if not SEGMENT.fullmatch(name) or q.casefold() not in name.casefold():continue
                    try:st=entry.stat(follow_symlinks=False)
                    except FileNotFoundError:continue
                    if stat.S_ISDIR(st.st_mode):kind="directory"
                    elif stat.S_ISREG(st.st_mode):
                        try:path_parts("/".join(parts+[name]))
                        except HTTPException:continue
                        kind="file"
                    else:continue
                    rows.append({"name":name,"kind":kind,"bytes":st.st_size if kind=="file" else None,"modified":int(st.st_mtime)})
        finally:os.close(fd)
        rows.sort(key=lambda x:x["name"].casefold())
        return {"items":rows[offset:offset+limit],"total_count":len(rows),"next_offset":offset+limit if offset+limit<len(rows) else None,"exists":True}
    def get(self,p):
        if set(p)-{"path","content","line_start","line_count"} or "path" not in p:fail(422,"Exact asset path required")
        path=p["path"];raw=self._bytes(path)
        if raw is None:fail(404,"Asset not found")
        result=info(path,raw)
        if p.get("content") is True and not result["binary"]:
            try:lines=raw.decode("utf-8").splitlines(keepends=True)
            except UnicodeError:fail(415,"Asset is not valid UTF-8")
            start=p.get("line_start",1);count=p.get("line_count",60)
            if type(start) is not int or start<1 or type(count) is not int or not 1<=count<=2000:fail(422,"Invalid line window")
            text="".join(lines)
            redacted=self.redact(text)
            if redacted==text:
                content="".join(lines[start-1:start-1+count])
            else:
                content="[Content withheld: potentially sensitive file]"
            result.update(content=content,total_lines=len(lines),next_line=start+count if redacted==text and start-1+count<len(lines) else None)
        return result
    def _backup_id(self,path,raw):
        self.backups.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.backups.is_symlink() or self.backups.stat().st_mode&0o077:fail(403,"Unsafe asset history folder")
        ident=secrets.token_hex(16)
        meta={"path":path,"created":int(time.time()),"sha256":checksum(raw),"bytes":len(raw)}
        _atomic_json(self.backups/(ident+".json"),{**meta,"data":base64.b64encode(raw).decode()})
        _atomic_json(self.backups/(ident+".meta"),meta)
        return ident
    def _record(self,ident,metadata_only=False):
        if not isinstance(ident,str) or not re.fullmatch(r"[a-f0-9]{32}",ident):fail(422,"Invalid asset backup ID")
        # Private history file, checked with no-follow. Binary backups may
        # exceed service_admin._read's 1 MiB cap; use a local bounded descriptor.
        try:
            parent=os.open(self.backups,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:fd=os.open(ident+(".meta" if metadata_only else ".json"),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
            finally:os.close(parent)
            with os.fdopen(fd,"rb") as handle:
                st=os.fstat(handle.fileno())
                limit=4096 if metadata_only else 2*MAX_IMAGE
                if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077 or st.st_size>limit:raise ValueError
                data=handle.read(limit+1)
                if len(data)>limit:raise ValueError
                row=json.loads(data)
            if metadata_only:
                path_parts(row["path"])
                if not isinstance(row["sha256"],str) or not re.fullmatch(r"[a-f0-9]{64}",row["sha256"]) or type(row["bytes"]) is not int or not 0<=row["bytes"]<=MAX_IMAGE or type(row["created"]) is not int:raise ValueError
                return row,None
            raw=base64.b64decode(row["data"],validate=True)
            path_parts(row["path"])
            if checksum(raw)!=row["sha256"] or len(raw)!=row["bytes"] or len(raw)>MAX_IMAGE:raise ValueError
            return row,raw
        except FileNotFoundError:fail(404,"Asset backup unavailable")
        except (ValueError,OSError,KeyError,TypeError):fail(503,"Asset backup invalid")
    def history(self,p):
        if set(p)-{"path","offset","limit"}:fail(422,"Invalid asset history request")
        path=p.get("path");offset=p.get("offset",0);limit=p.get("limit",20)
        if path is not None:path_parts(path)
        if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=50:fail(422,"Invalid history page")
        rows=[]
        if self.backups.is_dir() and not self.backups.is_symlink():
            for i,file in enumerate(sorted(self.backups.glob("*.meta"))):
                if i>=10000:fail(413,"Asset history exceeds listing limit")
                if not (self.backups/(file.stem+".json")).is_file():continue
                try:row,_=self._record(file.stem,metadata_only=True)
                except HTTPException as exc:
                    if exc.status_code==404:continue
                    raise
                if path is None or row["path"]==path:rows.append({"backup_id":file.stem,"path":row["path"],"created":row["created"],"sha256":row["sha256"],"bytes":row["bytes"]})
        rows.sort(key=lambda r:(r["created"],r["backup_id"]),reverse=True)
        return {"items":rows[offset:offset+limit],"total_count":len(rows),"next_offset":offset+limit if offset+limit<len(rows) else None}
    def plan(self,p):
        if not isinstance(p,dict) or set(p)-{"action","path","expected_hash","content","data_base64","backup_id"}:fail(422,"Invalid asset plan")
        path=p.get("path");path_parts(path);action=p.get("action")
        if action not in {"create","update","delete","restore"}:fail(422,"Unsupported asset operation")
        before=self._bytes(path)
        if action=="create":
            if before is not None:fail(409,"Asset exists")
            if p.get("expected_hash") is not None:fail(422,"Create expects no existing hash")
            raw=data_from_request(path,p)
        else:
            if "expected_hash" not in p or p["expected_hash"]!=checksum(before):fail(409,"Asset changed since inspection")
            if action=="restore":
                if "content" in p or "data_base64" in p:fail(422,"Restore uses a private backup")
                row,raw=self._record(p.get("backup_id"))
                if row["path"]!=path:fail(403,"Backup is bound to another file")
            elif action=="delete":
                if before is None or set(p)&{"content","data_base64","backup_id"}:fail(422,"Existing asset required for delete")
                raw=None
            else:
                if before is None:fail(404,"Asset missing")
                raw=data_from_request(path,p)
        plan={"action":action,"before":info(path,before),"after":info(path,raw),"backup_id":p.get("backup_id"),"backup_planned":before is not None,
              "native_template_reload":path.startswith("custom_templates/"),"active_content":Path(path).suffix.lower() in ACTIVE}
        return plan|{"plan_hash":digest(plan)},raw,before
    def apply(self,p):
        if "plan_hash" not in p:fail(422,"Exact asset plan required")
        with LOCK:
            plan,raw,before=self.plan({k:v for k,v in p.items() if k!="plan_hash"})
            if plan["plan_hash"]!=p["plan_hash"]:fail(409,"Asset plan changed")
            path=plan["before"]["path"];parts=path_parts(path);backup=self._backup_id(path,before) if before is not None else None
            if self._bytes(path)!=before:fail(409,"Asset changed before save")
            parent=self._dir(parts[:-1],create=raw is not None)
            temp=".forge-"+secrets.token_hex(12)
            try:
                if raw is None:os.unlink(parts[-1],dir_fd=parent)
                else:
                    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644,dir_fd=parent)
                    with os.fdopen(fd,"wb") as handle:handle.write(raw);handle.flush();os.fsync(handle.fileno())
                    if before is None:os.link(temp,parts[-1],src_dir_fd=parent,dst_dir_fd=parent,follow_symlinks=False)
                    else:os.replace(temp,parts[-1],src_dir_fd=parent,dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                try:os.unlink(temp,dir_fd=parent)
                except FileNotFoundError:pass
                os.close(parent)
            if self._bytes(path)!=raw:fail(409,"Asset readback mismatch; inspect backup")
            result={"status":"ok","verified":True,"asset":info(path,raw),"backup":backup,
                    "reload_hint":"homeassistant.reload_custom_templates" if plan["native_template_reload"] else "Reload the dashboard or browser when the asset is used."}
            result["audit_event_id"]=self.audit("forge_asset_"+plan["action"],path,"verified",result,durable=True)["event_id"]
            return result
    def execute(self,command,p,confirm,require_read):
        if command not in COMMANDS:fail(422,"Unsupported asset operation")
        if command=="@asset_apply":
            if not confirm or require_read:fail(403,"Exact planned write required")
            return self.apply(p)
        if confirm:fail(422,"Asset read/preview is read-only")
        if command=="@asset_list":return self.list(p)
        if command=="@asset_get":return self.get(p)
        if command=="@asset_backups":return self.history(p)
        return self.plan(p)[0]
