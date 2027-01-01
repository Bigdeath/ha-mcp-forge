"""Create and delete files actively included by HA's configuration.

The existing YAML patch workflow still handles edits. New files are limited
by the actual HA include structure, not a server-specific path convention.
No arbitrary filesystem writes, secret files, includes or shell execution.
"""
from pathlib import Path
import hashlib
import os
import re
import stat
import tempfile
import yaml
from yaml.nodes import MappingNode,ScalarNode,SequenceNode
from fastapi import HTTPException

LIMIT=1024*1024
DIR_TAGS={"!include_dir_named","!include_dir_merge_named","!include_dir_list","!include_dir_merge_list"}
ROOTS={"automation":"seq","script":"map","scene":"seq","template":"seq","theme":"map"}
PATH=re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*")
FILENAME=re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}\.yaml")
FORBIDDEN={"custom_components","www","blueprints","deps","tts","media","ssh","secrets","backup","backups"}

def fail(code,msg):raise HTTPException(code,msg)
def digest(raw):return hashlib.sha256(raw).hexdigest()
def strict(p,required,allowed):
    if not isinstance(p,dict) or not set(required)<=set(p)<=set(allowed):fail(422,"Unexpected YAML file parameters")

class Files:
    def __init__(self,*,root,hash_data,audit,backup,check,protected,package_protected,inventory,scan,invalidate,lock,replace=None):
        self.root=Path(root);self.hash=hash_data;self.audit=audit;self.backup=backup;self.check=check;self.protected=protected;self.package_protected=package_protected;self.inventory=inventory;self.scan=scan;self.invalidate=invalidate;self.lock=lock;self.replace=replace
    def read(self,path):
        try:info=path.lstat()
        except FileNotFoundError:return None,None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>LIMIT:fail(409,"Not a bounded regular YAML file")
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as handle:
            now=os.fstat(handle.fileno());raw=handle.read(LIMIT+1)
            if self.signature(now)!=self.signature(info) or self.signature(os.fstat(handle.fileno()))!=self.signature(info) or len(raw)>LIMIT:fail(409,"YAML file changed during read")
        return raw,info
    @staticmethod
    def signature(info):return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_mode,info.st_uid,info.st_gid)
    def directory(self,value):
        if not isinstance(value,str) or not PATH.fullmatch(value) or {part.casefold() for part in value.split('/')}&FORBIDDEN:fail(422,"Unsupported relative include directory")
        path=self.root/value
        if path.resolve()!=path or not path.is_dir():fail(409,"Include directory does not exist or is aliased")
        return path
    def includes(self):
        raw,_=self.read(self.root/"configuration.yaml")
        if raw is None:fail(404,"HA configuration.yaml unavailable")
        try:root=yaml.compose(raw,Loader=yaml.SafeLoader)
        except (yaml.YAMLError,RecursionError):fail(422,"HA configuration cannot be parsed")
        if not isinstance(root,MappingNode):fail(409,"HA configuration is not a mapping")
        found={};seen=set()
        def add(kind,node):
            if not isinstance(node,ScalarNode) or node.tag not in DIR_TAGS:return
            # Only include semantics that unambiguously match the root shape.
            expected={"package":"!include_dir_named","script":"!include_dir_merge_named","automation":"!include_dir_merge_list","scene":"!include_dir_merge_list","template":"!include_dir_merge_list","theme":"!include_dir_merge_named"}[kind]
            if node.tag!=expected:return
            try:path=self.directory(node.value)
            except HTTPException:return
            rel=path.relative_to(self.root).as_posix()
            if rel in found:fail(409,"Include directory has multiple owners")
            found[rel]={"directory":rel,"kind":kind,"include_tag":node.tag}
        def dashboard_files(value):
            if not isinstance(value,MappingNode):return
            for key,items in value.value:
                if not isinstance(key,ScalarNode) or key.value!="dashboards" or not isinstance(items,MappingNode):continue
                for slug,settings in items.value:
                    if not isinstance(slug,ScalarNode) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}",slug.value) or not isinstance(settings,MappingNode):continue
                    fields={k.value:v.value for k,v in settings.value if isinstance(k,ScalarNode) and isinstance(v,ScalarNode)}
                    if fields.get("mode")!="yaml" or not isinstance(fields.get("filename"),str):continue
                    filename=fields["filename"];relative=Path(filename)
                    if relative.is_absolute() or relative.as_posix()!=filename or not FILENAME.fullmatch(relative.name) or relative.name.casefold() in {"configuration.yaml","secrets.yaml","automations.yaml","scripts.yaml","scenes.yaml","templates.yaml"}:continue
                    if relative.parent!=Path("."):
                        try:self.directory(relative.parent.as_posix())
                        except HTTPException:continue
                    key="@file:"+filename
                    if key in found:fail(409,"YAML dashboard file has multiple owners")
                    found[key]={"file":filename,"kind":"dashboard","url_path":slug.value,"include_tag":"yaml_dashboard"}
        for k,v in root.value:
            if not isinstance(k,ScalarNode) or k.value in seen:fail(409,"Complex or duplicate HA configuration key")
            seen.add(k.value);kind=k.value.split(" ",1)[0]
            if kind in ("automation","script","scene","template"):add(kind,v)
            if k.value=="lovelace":dashboard_files(v)
            if k.value=="frontend" and isinstance(v,MappingNode):
                for key,node in v.value:
                    if isinstance(key,ScalarNode) and key.value=="themes":add("theme",node)
            if k.value=="homeassistant" and isinstance(v,MappingNode):
                for key,node in v.value:
                    if isinstance(key,ScalarNode) and key.value=="packages":add("package",node)
        # A dashboard file cannot simultaneously be owned by another active
        # include directory. Reject the ambiguous write instead of selecting
        # the less restrictive dashboard validator.
        for item in tuple(found.values()):
            if item.get("kind")!="dashboard":continue
            path=Path(item["file"])
            if any(path.is_relative_to(Path(loc["directory"])) for loc in found.values() if "directory" in loc):
                fail(409,"YAML dashboard is also inside an active HA include directory")
        return found,digest(raw)
    def content(self,kind,raw,previous=None):
        try:text=raw.decode("utf-8");node=yaml.compose(text,Loader=yaml.SafeLoader)
        except (UnicodeError,yaml.YAMLError,RecursionError):fail(422,"Valid UTF-8 YAML required")
        if kind=="dashboard":
            # Lovelace uses JSON-like data and ordinary action labels such as
            # toggle/more-info. They are not automation service invocations.
            # Require literal bounded YAML, no custom tags or included files.
            visits=0
            def bounded(node,parents=()):
                nonlocal visits
                visits+=1
                if visits>50000 or len(parents)>80 or id(node) in parents or node.tag not in {"tag:yaml.org,2002:"+t for t in ("map","seq","str","int","float","bool","null")}:fail(422,"Unsupported YAML dashboard tags, aliases or nesting")
                parents=(*parents,id(node))
                if isinstance(node,MappingNode):
                    seen=set()
                    for key,value in node.value:
                        if not isinstance(key,ScalarNode) or key.tag!="tag:yaml.org,2002:str" or key.value in seen or key.value=="<<":fail(422,"Dashboard YAML keys must be unique strings")
                        seen.add(key.value);bounded(key,parents);bounded(value,parents)
                elif isinstance(node,SequenceNode):
                    for child in node.value:bounded(child,parents)
            if not isinstance(node,MappingNode):fail(422,"Dashboard YAML must be a mapping")
            bounded(node)
            try:value=yaml.safe_load(text)
            except (yaml.YAMLError,RecursionError):fail(422,"Use literal YAML dashboard configuration")
            if not isinstance(value,dict) or not isinstance(value.get("views"),list):fail(422,"Dashboard YAML must contain a views list")
            try:json_text=__import__('json').dumps(value,allow_nan=False)
            except (ValueError,TypeError,RecursionError):fail(422,"Dashboard must contain JSON-compatible data")
            if len(json_text.encode())>LIMIT:fail(413,"Dashboard exceeds supported size")
            return text
        tag="tag:yaml.org,2002:"+ROOTS.get(kind,"map")
        if not isinstance(node,(MappingNode,SequenceNode)) or node.tag!=tag:fail(422,"YAML root does not match HA include semantics")
        blocked=self.protected(text)
        if previous is None and blocked or previous is not None and blocked!=self.protected(previous.decode("utf-8")):fail(403,"This file contains changed protected actions or unsupported includes")
        if kind=="package":
            protected=self.package_protected(text)
            if previous is None and protected or previous is not None and protected!=self.package_protected(previous.decode("utf-8")):fail(403,"Package changes outside automation, script, scene or template sections require local administration")
        return text
    def selection(self,name):
        if not isinstance(name,str) or len(name)>240:fail(422,"Exact included YAML path required")
        rel=Path(name)
        if rel.is_absolute() or rel.as_posix()!=name or not FILENAME.fullmatch(rel.name) or rel.parent!=Path(".") and not PATH.fullmatch(rel.parent.as_posix()):fail(422,"Expected included directory and .yaml filename")
        parent=rel.parent.as_posix();includes,revision=self.includes()
        direct=includes.get("@file:"+name)
        if direct is not None:
            directory=self.root if rel.parent==Path(".") else self.directory(parent);include=direct
        else:
            if parent not in includes:fail(409,"File must be in an active supported HA include directory or a configured YAML dashboard")
            directory=self.directory(parent);include=includes[parent]
        path=directory/rel.name
        if path.is_symlink() or path.resolve()!=path:fail(403,"Aliased YAML file not supported")
        return path,include,revision
    def plan(self,p):
        strict(p,{"action","path"},{"action","path","yaml"});action=p["action"]
        if action not in ("create","update","delete"):fail(422,"Choose create, update or delete")
        if ("yaml" in p)!=(action in ("create","update")):fail(422,"YAML content is required for creation or update only")
        path,include,revision=self.selection(p["path"]);old,info=self.read(path)
        if action in ("create","update"):
            if action=="create" and old is not None:fail(409,"File already exists; select update")
            if action=="update" and old is None:fail(404,"YAML file not found")
            if not isinstance(p["yaml"],str):fail(422,"YAML text required")
            desired=p["yaml"].encode("utf-8")
            if not desired or len(desired)>LIMIT:fail(413,"YAML exceeds size limit")
            self.content(include["kind"],desired,old if action=="update" else None)
            if old==desired:fail(409,"YAML file already has this content")
            references=[]
        else:
            if old is None:fail(404,"YAML file not found")
            if include["kind"]=="dashboard":fail(409,"Remove the owning YAML dashboard registration before deleting its configured file")
            self.content(include["kind"],old);desired=None
            entries,errors=self.inventory()
            if errors:fail(409,"YAML reference inventory incomplete")
            references=[]
            for relative,file,size in entries:
                if file==path:continue
                if size>2*LIMIT:fail(409,"Reference inventory contains an oversized file")
                if self.scan(file,p["path"])[0] or self.scan(file,path.name)[0]:references.append(relative)
            if references:fail(409,"Other YAML files explicitly reference the selected filename: "+", ".join(references[:10]))
        return {"action":action,"path":p["path"],"include":include,"configuration_revision":revision,"old_hash":digest(old) if old is not None else None,"new_hash":digest(desired) if desired is not None else None,"file_signature":list(self.signature(info)) if info else None,"reload_required":True,"explicit_file_references":references},old,info,desired
    @staticmethod
    def sync(directory):
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)
    def publish_new(self,path,raw,owner):
        fd,name=tempfile.mkstemp(prefix=".forge-new-",suffix=".tmp",dir=path.parent);temp=Path(name)
        try:
            with os.fdopen(fd,"wb") as handle:
                handle.write(raw);handle.flush();os.fchmod(handle.fileno(),stat.S_IMODE(owner.st_mode) if stat.S_ISREG(owner.st_mode) else 0o640)
                now=os.fstat(handle.fileno())
                if (now.st_uid,now.st_gid)!=(owner.st_uid,owner.st_gid):os.fchown(handle.fileno(),owner.st_uid,owner.st_gid)
                os.fsync(handle.fileno())
            # Atomic no-clobber creation, including rollback of a deleted file.
            os.link(temp,path,follow_symlinks=False)
        finally:temp.unlink(missing_ok=True)
        self.sync(path.parent)
    def apply(self,plan,old,info,desired):
        path,_,_=self.selection(plan["path"])
        current,latest=self.read(path)
        if current!=old or (latest is not None and self.signature(latest)!=tuple(plan["file_signature"] or [])):fail(409,"YAML file changed before mutation")
        pre=self.check()
        if not isinstance(pre,dict) or pre.get("result")!="valid":fail(409,"Existing Home Assistant configuration must validate first")
        saved=self.backup(path) if old is not None else None
        if saved is not None and Path(saved).read_bytes()!=old:fail(409,"Verified YAML backup differs from approved content")
        current,latest=self.read(path)
        if current!=old or (latest is not None and self.signature(latest)!=tuple(plan["file_signature"] or [])):fail(409,"YAML file changed during preparation")
        _,_,revision=self.selection(plan["path"])
        if revision!=plan["configuration_revision"]:fail(409,"HA include configuration changed")
        intent=self.audit("yaml_file_"+plan["action"],plan["path"],"dispatching",{"plan":plan,"backup":str(saved) if saved else None},durable=True)
        try:
            if plan["action"]=="update":
                if self.replace is None:fail(409,"Atomic YAML replacement unavailable")
                self.replace(path,old.decode("utf-8"),desired.decode("utf-8"))
            elif desired is not None:self.publish_new(path,desired,path.parent.stat())
            else:path.unlink();self.sync(path.parent)
            self.invalidate()
            try:validation=self.check()
            except Exception:validation=None
            now,_=self.read(path)
            if now!=desired:fail(409,"Concurrent YAML file change; no automatic overwrite")
            valid=isinstance(validation,dict) and validation.get("result")=="valid"
            if not valid:
                if plan["action"]=="update":self.replace(path,desired.decode("utf-8"),old.decode("utf-8"))
                elif desired is not None:path.unlink();self.sync(path.parent)
                else:self.publish_new(path,old,info)
                self.invalidate()
                verify,_=self.read(path);rollback=verify==old and self.check().get("result")=="valid"
                event=self.audit("yaml_file_"+plan["action"],plan["path"],"rollback_verified" if rollback else "uncertain",{"dispatch_event_id":intent["event_id"]},durable=True)
                return {"status":"failed" if rollback else "outcome_unknown","verified":False,"outcome_unknown":not rollback,"rollback_verified":rollback,"audit_event_id":event["event_id"]}
            event=self.audit("yaml_file_"+plan["action"],plan["path"],"verified",{"dispatch_event_id":intent["event_id"],"plan":plan},durable=True)
            return {"status":"ok","verified":True,"reload_required":True,"audit_event_id":event["event_id"],"note":"Validated file change; HA runtime has not been reloaded."}
        except Exception as exc:
            self.audit("yaml_file_"+plan["action"],plan["path"],"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True);raise
    def execute(self,command,payload,confirm_write,require_read):
        if command=="@file_locations":
            if confirm_write or payload!={}:fail(422,"File locations is a read-only operation")
            includes,_=self.includes();return {"locations":list(includes.values())}
        applying=command=="@file_apply"
        if applying and (require_read or not confirm_write):fail(403,"Write requires authorization")
        if not applying and confirm_write:fail(422,"Plan is read-only")
        if not isinstance(payload,dict):fail(422,"Invalid YAML file parameters")
        proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
        with self.lock:
            plan,old,info,desired=self.plan(proposed);fingerprint=self.hash(plan)
            if not applying:return {**plan,"plan_hash":fingerprint}
            if payload.get("plan_hash")!=fingerprint:fail(409,"YAML file plan changed; preview again")
            return self.apply(plan,old,info,desired)

# Narrow frontend-module migration: existing local JavaScript, existing list
# entry, same installed asset directory. Never fetch, add, upload or execute
# third-party code here; HA reads it on its next restart. Unlike a generic
# system-YAML patch, the exact scalar is the only byte range that can change.
MODULE_ASSET_LIMIT=16*1024*1024
MODULE_URL=re.compile(r"/(local|hacsfiles)/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.m?js)")

class FrontendModules(Files):
    def module_path(self,url):
        match=MODULE_URL.fullmatch(url) if isinstance(url,str) and len(url)<=240 else None
        if not match:fail(422,"Expected an exact local JavaScript asset URL without query or fragment")
        relative=Path(match.group(2))
        if any(part in (".","..") or part.startswith(".") for part in relative.parts):fail(422,"Invalid local module path")
        candidate=self.root/"www"/((Path("community")/relative) if match.group(1)=="hacsfiles" else relative)
        if candidate.resolve()!=candidate:fail(403,"Aliased module asset not supported")
        return candidate

    def entries(self):
        path=self.root/"configuration.yaml";raw,info=self.read(path)
        if raw is None:fail(404,"HA configuration.yaml unavailable")
        try:
            text=raw.decode("utf-8")
            if "\r" in text:fail(422,"Only LF configuration files supported for this exact edit")
            if any(isinstance(t,(yaml.tokens.AnchorToken,yaml.tokens.AliasToken)) for t in yaml.scan(text,Loader=yaml.SafeLoader)):
                fail(409,"Anchors or aliases require local frontend configuration editing")
            node=yaml.compose(text,Loader=yaml.SafeLoader)
        except (UnicodeError,yaml.YAMLError,RecursionError):fail(422,"HA configuration cannot be parsed")
        def mapping(n):
            if not isinstance(n,MappingNode) or n.tag!="tag:yaml.org,2002:map":fail(409,"Expected a literal frontend configuration mapping")
            fields={}
            for k,v in n.value:
                if not isinstance(k,ScalarNode) or k.tag!="tag:yaml.org,2002:str" or k.value in fields or k.value=="<<":fail(409,"Duplicate or complex configuration key")
                fields[k.value]=v
            return fields
        frontend=mapping(node).get("frontend")
        if frontend is None:fail(404,"No literal frontend configuration")
        seq=mapping(frontend).get("extra_module_url")
        if not isinstance(seq,SequenceNode) or seq.tag!="tag:yaml.org,2002:seq":fail(409,"Expected a literal existing frontend.extra_module_url list")
        if len(seq.value)>256 or any(not isinstance(n,ScalarNode) or n.tag!="tag:yaml.org,2002:str" for n in seq.value):fail(409,"Complex or oversized frontend module list")
        return text,info,seq.value

    def asset_hash(self,path):
        try:
            before=path.lstat()
            if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or not 0<before.st_size<=MODULE_ASSET_LIMIT:fail(409,"Not a bounded regular JavaScript asset")
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd,"rb") as handle:
                if self.signature(before)!=self.signature(os.fstat(handle.fileno())):fail(409,"Module asset changed")
                raw=handle.read(MODULE_ASSET_LIMIT+1)
                if len(raw)>MODULE_ASSET_LIMIT or len(raw)!=before.st_size or self.signature(before)!=self.signature(os.fstat(handle.fileno())) or self.signature(before)!=self.signature(path.lstat()):fail(409,"Module asset changed during read")
            return digest(raw),before.st_size
        except FileNotFoundError:fail(404,"Replacement JavaScript asset not installed")
        except OSError:fail(409,"Cannot verify replacement JavaScript asset")

    def preview(self,p):
        strict(p,{"old_url","new_url"},{"old_url","new_url"});old,new=p["old_url"],p["new_url"]
        old_path,new_path=self.module_path(old),self.module_path(new)
        if old==new or old_path.parent!=new_path.parent:fail(409,"Migration must stay in the same installed asset directory")
        if old_path!=new_path and old_path.exists():fail(409,"Original asset still exists; automatic rename migration is not appropriate")
        text,info,entries=self.entries();matches=[n for n in entries if n.value==old]
        if len(matches)!=1 or any(n.value==new for n in entries):fail(409,"Old frontend module must occur exactly once and replacement must not already be listed")
        selected=matches[0]
        if selected.style not in (None,"'",'"'):fail(409,"Use a plain or quoted module URL")
        start,end=selected.start_mark.index,selected.end_mark.index;quote=selected.style or "";replacement=quote+new+quote
        # All other source bytes, including comments and HA-specific tags,
        # stay identical. URL syntax disallows YAML escapes or control chars.
        changed=text[:start]+replacement+text[end:]
        sha,size=self.asset_hash(new_path)
        plan={"path":"configuration.yaml","setting":"frontend.extra_module_url","old_url":old,"new_url":new,"module_sha256":sha,"module_bytes":size,"configuration_revision":digest(text.encode()),"new_revision":digest(changed.encode()),"file_signature":list(self.signature(info)),"restart_required":True,"third_party_code":True}
        return {**plan,"plan_hash":self.hash(plan)},text,changed

    def inventory_modules(self):
        _,_,entries=self.entries();rows=[];unsupported=0
        for entry in entries:
            try:path=self.module_path(entry.value)
            except HTTPException:unsupported+=1;continue
            rows.append({"url":entry.value,"installed":path.is_file()})
        return {"modules":rows,"unsupported_entries":unsupported,"path":"configuration.yaml"}

    def execute_module(self,command,payload,confirm_write,require_read):
        if command=="@modules":
            if confirm_write or payload!={}:fail(422,"Frontend module inventory is read-only")
            return self.inventory_modules()
        applying=command=="@module_apply"
        if applying:
            if require_read or not confirm_write:fail(403,"Confirmed frontend module migration required")
            strict(payload,{"old_url","new_url","plan_hash","confirm_third_party_code"},{"old_url","new_url","plan_hash","confirm_third_party_code"})
            if payload["confirm_third_party_code"] is not True:fail(403,"Explicit consent to activating the existing third-party module required")
        elif confirm_write:fail(422,"Plan is read-only")
        proposed={k:v for k,v in payload.items() if k not in {"plan_hash","confirm_third_party_code"}} if applying else payload
        with self.lock:
            plan,old,new=self.preview(proposed)
            if not applying:return plan
            if payload["plan_hash"]!=plan["plan_hash"]:fail(409,"Frontend module changed; preview again")
            if self.replace is None:fail(409,"Atomic YAML replacement unavailable")
            path=self.root/"configuration.yaml"
            if self.check().get("result")!="valid":fail(409,"Existing HA configuration must validate first")
            saved=self.backup(path)
            if Path(saved).read_bytes()!=old.encode():fail(409,"Verified YAML backup differs from approved content")
            if self.preview(proposed)[0]!=plan:fail(409,"Frontend module or configuration changed during preparation")
            intent=self.audit("frontend_module_migrate",plan["setting"],"dispatching",{"plan":plan},durable=True)
            try:
                self.replace(path,old,new);self.invalidate()
                try:valid=self.check().get("result")=="valid"
                except Exception:valid=False
                current,_=self.read(path)
                if current!=new.encode():fail(409,"Concurrent configuration change; no automatic overwrite")
                try:asset_ok=self.asset_hash(self.module_path(plan["new_url"]))==(plan["module_sha256"],plan["module_bytes"])
                except HTTPException:asset_ok=False
                if not valid or not asset_ok:
                    self.replace(path,new,old);self.invalidate();restored,_=self.read(path)
                    rollback=restored==old.encode() and self.check().get("result")=="valid"
                    event=self.audit("frontend_module_migrate",plan["setting"],"rollback_verified" if rollback else "uncertain",{"dispatch_event_id":intent["event_id"]},durable=True)
                    return {"status":"failed" if rollback else "outcome_unknown","verified":False,"rollback_verified":rollback,"outcome_unknown":not rollback,"audit_event_id":event["event_id"]}
                event=self.audit("frontend_module_migrate",plan["setting"],"verified",{"dispatch_event_id":intent["event_id"],"plan":plan},durable=True)
                return {"status":"ok","verified":True,"restart_required":True,"audit_event_id":event["event_id"],"note":"Validated on disk; Home Assistant was not restarted."}
            except Exception as exc:
                self.audit("frontend_module_migrate",plan["setting"],"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True);raise
