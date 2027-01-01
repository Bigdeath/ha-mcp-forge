"""Per-object native configuration rollback without replacing shared YAML files."""
from __future__ import annotations
import json,os,re,stat
from pathlib import Path
from fastapi import HTTPException
if __package__:
    from .native_management import CONFIG_DOMAINS,CONFIG_KEY,CONFIG_LOCK
else:
    from native_management import CONFIG_DOMAINS,CONFIG_KEY,CONFIG_LOCK
STAMP=re.compile(r"\d{8}-\d{6}-\d{6}")
LIMIT=600*1024

def fail(status,detail):raise HTTPException(status,detail)

def read_snapshot(folder,ident,limit=LIMIT):
    if not isinstance(ident,str) or not STAMP.fullmatch(ident):fail(422,"Invalid configuration backup ID")
    if folder.is_symlink() or folder.parent.is_symlink():fail(403,"Unsafe configuration history")
    try:
        parent=os.open(folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:fd=os.open(ident+".json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
        finally:os.close(parent)
        with os.fdopen(fd,"rb") as handle:
            st=os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077 or st.st_size>limit:raise ValueError
            raw=handle.read(limit+1)
            if len(raw)>limit:raise ValueError
        return json.loads(raw)
    except FileNotFoundError:fail(404,"Configuration backup unavailable")
    except (ValueError,TypeError,OSError,KeyError):fail(503,"Configuration backup invalid")

def list_snapshots(folder,offset,limit):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=50:fail(422,"Invalid history page")
    if folder.is_symlink() or folder.parent.is_symlink():fail(403,"Unsafe configuration history")
    rows=[]
    if folder.is_dir():
        for i,file in enumerate(folder.iterdir()):
            if i>=10000:fail(413,"History exceeds listing limit")
            if file.suffix==".json" and STAMP.fullmatch(file.stem) and file.is_file() and not file.is_symlink():
                rows.append({"backup_id":file.stem,"bytes":file.stat().st_size})
    rows.sort(key=lambda r:r["backup_id"],reverse=True)
    return {"items":rows[offset:offset+limit],"total_count":len(rows),"next_offset":offset+limit if offset+limit<len(rows) else None}

class History:
    def __init__(self,root,manager):
        self.root=Path(root);self.manager=manager
    def _identity(self,p):
        domain=p.get("config_domain");key=p.get("config_key")
        if not isinstance(domain,str) or domain not in CONFIG_DOMAINS or not isinstance(key,str) or not CONFIG_KEY.fullmatch(key) or domain=="script" and not re.fullmatch(r"[a-z0-9_]+",key):
            fail(422,"Exact native configuration domain and key required")
        return domain,key
    def _folder(self,domain,key):
        folder=self.root/"native_object_versions"/(domain+"-"+key)
        if folder.is_symlink() or folder.parent.is_symlink():fail(403,"Unsafe configuration history")
        return folder
    def _record(self,domain,key,ident):
        row=read_snapshot(self._folder(domain,key),ident)
        if not isinstance(row,dict) or set(row)!={"domain","key","config","hash"} or row["domain"]!=domain or row["key"]!=key or not isinstance(row["config"],dict) or self.manager.hash(row["config"])!=row["hash"]:
            fail(503,"Configuration backup invalid")
        return row
    def list(self,p):
        if set(p)-{"config_domain","config_key","offset","limit"}:fail(422,"Invalid configuration history filters")
        domain,key=self._identity(p);offset=p.get("offset",0);limit=p.get("limit",20)
        return {"config_domain":domain,"config_key":key,**list_snapshots(self._folder(domain,key),offset,limit)}
    def plan(self,p):
        if set(p)!={"config_domain","config_key","backup_id","expected_hash"}:fail(422,"Exact object backup and current revision required")
        domain,key=self._identity(p);row=self._record(domain,key,p["backup_id"])
        existing=self.manager._config_get(domain,key)
        if (self.manager.hash(existing) if existing is not None else None)!=p["expected_hash"]:fail(409,"Current configuration revision changed")
        config=dict(row["config"]);config.pop("id",None)
        args={"action":"update" if existing is not None else "create","config_key":key,"config":config}
        plan=self.manager._config_plan(domain,args)
        result={"config_domain":domain,"config_key":key,"backup_id":p["backup_id"],"restored_hash":row["hash"],"before":plan["before"],"config":plan["config"],"native_plan":plan}
        return {**result,"plan_hash":self.manager.hash(result)}
    def execute(self,command,p,confirm,require_read):
        if command=="@config_history":
            if confirm:fail(422,"History is read-only")
            return self.list(p)
        if command=="@config_backup":
            if confirm or set(p)!={"config_domain","config_key","backup_id"}:fail(422,"Exact private backup read required")
            domain,key=self._identity(p);return self.manager.redact(self._record(domain,key,p["backup_id"]))
        if command not in {"@config_restore_plan","@config_restore_apply"}:fail(422,"Unsupported history command")
        apply=command.endswith("_apply")
        if apply and (not confirm or require_read):fail(403,"Confirmed exact restore required")
        if not apply and confirm:fail(422,"Restore preview is read-only")
        with CONFIG_LOCK:
            plan=self.plan({k:v for k,v in p.items() if k!="plan_hash"} if apply else p)
            if not apply:return self.manager.redact({k:v for k,v in plan.items() if k!="native_plan"})
            if plan["plan_hash"]!=p.get("plan_hash"):fail(409,"Restore plan changed")
            return self.manager._config_apply(plan["native_plan"])
