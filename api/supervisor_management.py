"""Typed HAOS App operations using Core's existing administrator WS channel.

No arbitrary Supervisor URL, method, add-on stdin, protection-mode changes,
arbitrary repository URLs or host privileges. The documented v1 store installs
the version currently offered, so re-check and report exact version evidence.
"""
from __future__ import annotations
import re
import time
import json,hmac,hashlib,secrets,math
from copy import deepcopy
from fastapi import HTTPException


COMMANDS=("@apps","@app_info","@app_stats","@app_logs","@app_plan","@app_apply","@repositories","@repository_plan","@repository_apply")
SLUG=re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
VERSION=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+~-]{0,79}")
SETTINGS={"boot","auto_update","watchdog","ingress_panel"}
ACTIONS={"start","stop","restart","install","update","uninstall","configure","configure_options"}
OPTION_HMAC=secrets.token_bytes(32)
SENSITIVE=re.compile(r"password|passwd|secret|token|credential|api[_-]?key|private[_-]?key|client[_-]?key|username|certificate|pin[_-]?code",re.I)
META=("slug","name","description","version","version_latest","update_available","available","installed","state","repository","stage","system_managed",
      "protected","rating","host_network","docker_api","full_access","hassio_role","boot","auto_update","watchdog","ingress_panel")


def fail(code,detail):raise HTTPException(code,detail)


def fields(payload,required,allowed):
    if not isinstance(payload,dict) or not set(required)<=set(payload)<=set(allowed):fail(422,"Unexpected Supervisor app parameters")


def project(raw):
    return {k:raw[k] for k in META if k in raw and isinstance(raw[k],(str,int,float,bool,type(None)))}


class Apps:
    def __init__(self,*,config,ws,hash_data,audit,redact,backup_data,log_tail,request=None):
        self.config=config;self.ws=ws;self.hash=hash_data;self.audit=audit;self.redact=redact;self.backup_data=backup_data;self.log_tail=log_tail;self.request=request

    def available(self):
        value=self.config();components=value.get("components") if isinstance(value,dict) else None
        return isinstance(components,list) and any(isinstance(c,str) and (c=="hassio" or c.startswith("hassio.")) for c in components)

    def call(self,endpoint,method="get",data=None,timeout=15):
        if not self.available():fail(409,"This Home Assistant installation has no Supervisor Apps API")
        command={"type":"supervisor/api","endpoint":endpoint,"method":method,"timeout":timeout}
        if data is not None:command["data"]=data
        return self.ws(command,timeout=timeout+5)

    def rows(self,source):
        if source not in ("installed","store"):fail(422,"Choose installed or store app inventory")
        raw=self.call("/addons" if source=="installed" else "/store/addons")
        rows=raw.get("addons") if isinstance(raw,dict) else None
        if not isinstance(rows,list) or len(rows)>5000:fail(502,"App inventory unavailable")
        result=[];seen=set()
        for row in rows:
            slug=row.get("slug") if isinstance(row,dict) else None
            if not isinstance(slug,str) or not SLUG.fullmatch(slug) or slug in seen:fail(502,"Invalid Supervisor app inventory")
            seen.add(slug);result.append(project(row))
        return result

    @staticmethod
    def select(rows,slug):
        if not isinstance(slug,str) or not SLUG.fullmatch(slug) or slug=="self":fail(422,"Exact installed or store app slug required")
        found=[x for x in rows if x["slug"]==slug]
        if len(found)!=1:fail(404,"App not found in current inventory")
        return found[0]

    def read_info(self,slug,source="installed"):
        self.select(self.rows(source),slug)
        info=self.call(f"/addons/{slug}/info" if source=="installed" else f"/store/addons/{slug}")
        if not isinstance(info,dict) or info.get("slug")!=slug:fail(502,"Supervisor returned another app")
        return info

    @staticmethod
    def option_revision(options):
        return hmac.new(OPTION_HMAC,json.dumps(options,sort_keys=True,separators=(",",":"),allow_nan=False).encode(),hashlib.sha256).hexdigest()
    @staticmethod
    def safe_option_value(value):
        if type(value) in (bool,int):return True
        if type(value) is float:return math.isfinite(value)
        if not isinstance(value,str) or len(value)>512 or any(ord(c)<32 for c in value):return False
        # No secret references, authentication material or embedded URL creds
        # in AI-visible/editable fields. Existing such values remain preserved.
        return not (value.strip().startswith("!secret") or re.search(r"(?i)bearer\s|-----BEGIN|://[^/@]+@|eyJ[A-Za-z0-9_-]+\.",value))
    @classmethod
    def option_schema(cls,info):
        schema=info.get("schema");options=info.get("options")
        if not isinstance(schema,list) or not isinstance(options,dict):return {},{}
        visible={};editable={}
        def walk(rows,values,prefix="",depth=0):
            if depth>5 or not isinstance(rows,list) or not isinstance(values,dict):return
            for row in rows:
                if not isinstance(row,dict):continue
                name=row.get("name");kind=row.get("type")
                if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",name) or not isinstance(kind,str):continue
                if SENSITIVE.search(name) or SENSITIVE.search(kind):continue
                path=prefix+name;value=values.get(name)
                nested=row.get("schema")
                if kind in {"schema","dict","object"} and row.get("multiple") is not True:
                    walk(nested,value,path+".",depth+1);continue
                scalar=kind in {"boolean","bool","integer","int","float","number","string","str","select","list","enum","port"} or bool(re.fullmatch(r"(?:int|float|list)\([^)]{1,160}\)",kind))
                if not scalar or row.get("multiple") is True or not cls.safe_option_value(value):continue
                if len(editable)>=512:fail(413,"App option schema exceeds safe read budget")
                editable[path]=kind;visible[path]=value
        walk(schema,options)
        return editable,visible
    @staticmethod
    def merge_options(current,changes):
        desired=deepcopy(current)
        for key,value in changes.items():
            parent=desired;parts=key.split(".")
            for part in parts[:-1]:
                parent=parent[part]
            parent[parts[-1]]=value
        return desired

    def options_plan(self,slug,info,changes):
        editable,visible=self.option_schema(info);current=info.get("options")
        if not isinstance(changes,dict) or not changes or len(changes)>32 or set(changes)-set(editable) or any(not self.safe_option_value(v) for v in changes.values()):fail(422,"Select supported non-secret app options by exact field path; unknown, list and credential options remain in HA App settings")
        for key,value in changes.items():
            old=visible[key]
            if type(old) is not type(value) and not (type(old) in (int,float) and type(value) in (int,float)):fail(422,"App option type must match its current schema")
        desired=self.merge_options(current,changes)
        if desired==current:fail(409,"App already has the selected option values")
        try:validation=self.call(f"/addons/{slug}/options/validate","post",desired)
        except Exception:fail(422,"Supervisor could not validate the proposed options")
        if not isinstance(validation,dict) or validation.get("valid") is not True:fail(422,"Supervisor did not validate the proposed app options")
        return {"options_revision":self.option_revision(current),"previous_options":{k:visible[k] for k in changes},"options_validated":True,"requires_app_restart_maybe":True}

    def update_entity(self,slug,installed,latest):
        """Resolve the actual Supervisor-owned update entity, never a display name.

        HA assigns a stable slug/version_latest registry identity; the service
        route also refreshes Core's own app coordinator after installation.
        """
        if self.request is None:fail(409,"Native app update route unavailable")
        rows=self.ws({"type":"config/entity_registry/list"},timeout=20)
        candidates=[r for r in rows if isinstance(r,dict) and r.get("platform")=="hassio" and r.get("unique_id")==f"{slug}_version_latest" and not r.get("disabled_by") and re.fullmatch(r"update\.[a-z0-9_]+",str(r.get("entity_id","")))] if isinstance(rows,list) else []
        if len(candidates)!=1:fail(409,"HA Supervisor update entity not uniquely verified")
        entity_id=candidates[0]["entity_id"]
        state=self.request("GET",f"/api/states/{entity_id}",timeout=10)
        attrs=state.get("attributes",{}) if isinstance(state,dict) else {}
        if not isinstance(state,dict) or state.get("entity_id")!=entity_id or state.get("state")!="on" or attrs.get("installed_version")!=installed or attrs.get("latest_version")!=latest or attrs.get("in_progress") not in (False,None):
            fail(409,"HA update entity does not yet match the verified Supervisor version; refresh or wait before planning")
        return entity_id

    def plan(self,p):
        fields(p,{"action","slug"},{"action","slug","version","changes","backup_id"})
        action=p["action"];slug=p["slug"]
        if action not in ACTIONS or not isinstance(slug,str) or not SLUG.fullmatch(slug) or slug=="self":fail(422,"Invalid exact app action or slug")
        if slug.endswith("_ha_mcp_forge") or slug=="ha_mcp_forge":fail(403,"Forge cannot administer its own legacy app")
        installed=self.rows("installed")
        known=next((x for x in installed if x["slug"]==slug),None)
        if action=="install":
            if known:fail(409,"App is already installed")
            info=self.read_info(slug,"store")
        else:
            if known is None:fail(404,"App is not installed")
            info=self.read_info(slug)
            if info.get("system_managed") is True:fail(409,"App is managed by Home Assistant; use its owning integration")
        before=project(info);desired=None;version=None;backup=None;option_plan={}
        if action in ("install","update"):
            if set(p)!={"action","slug","version"}:fail(422,"Confirm the exact currently offered app version")
            version=p["version"]
            if not isinstance(version,str) or not VERSION.fullmatch(version):fail(422,"Invalid app version")
            latest=info.get("version_latest") or (info.get("version") if action=="install" else None)
            if latest!=version or info.get("available") is not True:fail(409,"Requested version is not the currently available compatible version")
            if action=="update":
                if info.get("version")==version:fail(409,"App is already on that version")
                option_plan["update_entity_id"]=self.update_entity(slug,info.get("version"),version)
            if action=="install":self.call(f"/store/addons/{slug}/availability")
        elif action=="configure":
            if set(p)!={"action","slug","changes"}:fail(422,"Exact app settings required")
            desired=p["changes"]
            if not isinstance(desired,dict) or not desired or set(desired)-SETTINGS:fail(422,"Only boot, auto_update, watchdog and ingress_panel are supported; app-specific credential options remain in HA")
            for key,val in desired.items():
                if key=="boot" and val not in ("auto","manual") or key!="boot" and type(val) is not bool:fail(422,"Invalid app setting")
            if any(k not in info for k in desired):fail(409,"App does not expose that setting")
        elif action=="configure_options":
            if set(p)!={"action","slug","changes"}:fail(422,"Exact app options changes required")
            desired=p["changes"];option_plan=self.options_plan(slug,info,desired)
        elif action=="uninstall":
            if set(p)!={"action","slug","backup_id"}:fail(422,"Uninstall requires a verified current app backup")
            key=p["backup_id"]
            if not isinstance(key,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",key):fail(422,"Exact app backup ID required")
            data=self.ws({"type":"backup/details","backup_id":key},timeout=30)
            item=data.get("backup") if isinstance(data,dict) else None
            addons=item.get("addons") if isinstance(item,dict) else None
            if not isinstance(addons,list) or not any(isinstance(x,dict) and x.get("slug")==slug or x==slug for x in addons) or data.get("agent_errors"):
                fail(409,"Backup does not contain the selected app")
            backup={k:item[k] for k in ("backup_id","name","date","agent_ids") if k in item}
        else:
            if set(p)!={"action","slug"}:fail(422,"Unexpected app lifecycle parameter")
            expected="stopped" if action=="start" else "started"
            if before.get("state")!=expected:fail(409,"App is not in the expected initial state")
        return {"action":action,"slug":slug,"before":before,"version":version,"changes":desired,"backup":backup,
                "third_party_code":action in ("install","update"),"backup_before_update":action=="update",**option_plan}

    def apply(self,plan):
        action=plan["action"];slug=plan["slug"];backup=self.backup_data("supervisor_app",slug,plan["before"]) if self.backup_data else None
        if action=="update":
            entity_id=self.update_entity(slug,plan["before"].get("version"),plan["version"])
            if entity_id!=plan.get("update_entity_id"):fail(409,"App update entity changed after approval")
            endpoint="/api/services/update/install";body={"entity_id":entity_id,"backup":True}
        elif action=="install":
            endpoint=f"/store/addons/{slug}/install";body={"background":True}
        elif action=="uninstall":endpoint=f"/addons/{slug}/uninstall";body={"remove_config":False}
        elif action=="configure_options":
            # Re-read full options locally, bind to the plan, preserve all
            # unrelated values (including credentials) without exposing them.
            info=self.read_info(slug);current=info.get("options")
            if not isinstance(current,dict) or self.option_revision(current)!=plan["options_revision"]:fail(409,"App options changed during preparation")
            if self.backup_data:self.backup_data("supervisor_app_options",slug,current)
            body={"options":self.merge_options(current,plan["changes"])};endpoint=f"/addons/{slug}/options"
        elif action=="configure":endpoint=f"/addons/{slug}/options";body=plan["changes"]
        else:endpoint=f"/addons/{slug}/{action}";body={}
        intent=self.audit("supervisor_app_"+action,slug,"dispatching",{"plan":plan,"metadata_backup":str(backup) if backup else None},durable=True)
        try:
            response=self.request("POST",endpoint,data=body,timeout=120) if action=="update" else self.call(endpoint,"post",body,timeout=75 if action=="uninstall" else 45)
            job_id=response.get("job_id") if isinstance(response,dict) else None
            if job_id is not None and (not isinstance(job_id,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",job_id)):job_id=None
            after=None;verified=False
            for n in range(4):
                rows=self.rows("installed")
                if action=="uninstall":verified=not any(r["slug"]==slug for r in rows)
                else:
                    try:
                        latest=self.read_info(slug);after=project(latest)
                    except HTTPException:after=None;latest={}

                    if after is not None:
                        if action=="update":
                            s=self.request("GET",f"/api/states/{plan['update_entity_id']}",timeout=10)
                            attrs=s.get("attributes",{}) if isinstance(s,dict) else {}
                            verified=after.get("version")==plan["version"] and s.get("entity_id")==plan["update_entity_id"] and attrs.get("installed_version")==plan["version"] and attrs.get("in_progress") in (None,False)
                        elif action=="install":verified=after.get("version")==plan["version"]
                        elif action=="configure":verified=all(after.get(k)==v for k,v in plan["changes"].items())
                        elif action=="configure_options":
                            _,current_options=self.option_schema(latest)
                            verified=all(current_options.get(k)==v for k,v in plan["changes"].items())
                            if verified:after["changed_options"]={k:current_options[k] for k in plan["changes"]}
                        else:verified=after.get("state")==("stopped" if action=="stop" else "started")
                if verified:break
                if n<3:time.sleep(.4)
            assert type(verified) is bool
            accepted=bool(job_id and action in ("install","update"))
            status="verified" if verified else "accepted" if accepted else "uncertain"
            event=self.audit("supervisor_app_"+action,slug,status,{"dispatch_event_id":intent["event_id"],"after":after,"job_id":job_id},durable=True)
            return self.redact({"status":"ok" if verified else "accepted" if accepted else "outcome_unknown","verified":verified,"outcome_unknown":not verified and not accepted,"audit_event_id":event["event_id"],"app":after,
                               "job_id":job_id,"next_step":"Read the current app version; do not retry an accepted job." if accepted and not verified else None,
                               "restart_causality_verified":False if action=="restart" else None})
        except Exception as exc:
            if action=="configure_options":
                self.audit("supervisor_app_"+action,slug,"uncertain",{"dispatch_event_id":intent["event_id"]},durable=True)
                raise HTTPException(502,"App option change requires verification; no credentials included") from None
            self.audit("supervisor_app_"+action,slug,"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True)
            raise

    def repositories(self):
        raw=self.call("/store")
        rows=raw.get("repositories") if isinstance(raw,dict) else None
        if not isinstance(rows,list) or len(rows)>1000:fail(502,"Supervisor repository inventory unavailable")
        result=[];seen=set()
        for row in rows:
            slug=row.get("slug") if isinstance(row,dict) else None
            if not isinstance(slug,str) or not SLUG.fullmatch(slug) or slug in seen:fail(502,"Invalid Supervisor repository identity")
            seen.add(slug)
            visible={k:row[k] for k in ("slug","name","source","url","maintainer") if isinstance(row.get(k),str)}
            # URLs with embedded authentication are never returned.
            for k in ("url","source"):
                if k in visible and ("@" in visible[k] or "?" in visible[k] or "#" in visible[k]):visible.pop(k)
            result.append(visible)
        return result

    @staticmethod
    def repository_url(value):
        if not isinstance(value,str) or not re.fullmatch(r"https://(?:github\.com|gitlab\.com)/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){1,5}",value) or any(x in (".","..") for x in value.split("/")[3:]):
            fail(422,"Use a canonical public HTTPS GitHub or GitLab repository; other Git hosts remain available in HA's store")
        return value.removesuffix(".git").casefold()

    def repository_plan(self,p):
        fields(p,{"action"},{"action","url","slug"})
        action=p["action"];rows=self.repositories()
        if action=="add":
            if set(p)!={"action","url"}:fail(422,"Exact public repository URL required")
            url=self.repository_url(p["url"])
            if any(isinstance(r.get("source"),str) and r["source"].removesuffix(".git").casefold()==url for r in rows):fail(409,"Repository already registered")
            return {"action":action,"url":p["url"],"before":rows,"third_party_code":True}
        if action not in {"remove","repair"} or set(p)!={"action","slug"}:fail(422,"Select an existing custom repository")
        row=self.select(rows,p["slug"])
        self.repository_url(row.get("source"))
        if row["slug"] in {"core","local","a0d7b954","5c53de3b"}:fail(403,"Built-in repository cannot be removed or reset")
        if action=="remove":
            installed=[r["slug"] for r in self.rows("installed") if r.get("repository")==row["slug"] or r["slug"].startswith(row["slug"]+"_")]
            if installed:fail(409,"Repository contains installed apps; manage these apps first")
        return {"action":action,"slug":row["slug"],"repository":row,"before":rows,"third_party_code":action=="repair"}

    def repository_apply(self,plan):
        action=plan["action"];target=plan.get("slug",plan.get("url"))
        if self.backup_data:self.backup_data("supervisor_repositories","inventory",plan["before"])
        intent=self.audit("supervisor_repository_"+action,target,"dispatching",{"repository":plan.get("repository"),"url":plan.get("url")},durable=True)
        try:
            if action=="add":self.call("/store/repositories","post",{"repository":plan["url"]},timeout=120)
            elif action=="remove":self.call("/store/repositories/"+target,"delete",timeout=60)
            else:self.call("/store/repositories/"+target+"/repair","post",{},timeout=120)
            current=self.repositories()
            if action=="add":
                url=self.repository_url(plan["url"])
                matches=[r for r in current if isinstance(r.get("source"),str) and r["source"].removesuffix(".git").casefold()==url]
                verified=len(matches)==1
            elif action=="remove":verified=not any(r["slug"]==target for r in current)
            else:verified=False # A successful reset does not prove which commit was checked out.
            status="verified" if verified else "accepted" if action=="repair" else "uncertain"
            event=self.audit("supervisor_repository_"+action,target,status,{"dispatch_event_id":intent["event_id"]},durable=True)
            return {"status":"ok" if verified else "accepted" if action=="repair" else "outcome_unknown","verified":verified,"audit_event_id":event["event_id"],"repository_count":len(current)}
        except Exception:
            self.audit("supervisor_repository_"+action,target,"uncertain",{"dispatch_event_id":intent["event_id"]},durable=True)
            raise HTTPException(502,"Supervisor repository operation could not be verified; inspect current store rather than retrying") from None

    def execute(self,command,payload,confirm_write,require_read):
        if command=="@repositories":
            if confirm_write or payload:fail(422,"Repository inventory is read-only")
            return {"repositories":self.repositories()} if self.available() else {"status":"not_available_on_current_ha","repositories":[]}
        if command in {"@repository_plan","@repository_apply"}:
            applying=command.endswith("_apply")
            if applying and (not confirm_write or require_read):fail(403,"Exact approved repository operation required")
            if not applying and confirm_write:fail(422,"Repository preview is read-only")
            plan=self.repository_plan({k:v for k,v in payload.items() if not applying or k not in {"plan_hash","confirm_third_party_code"}})
            fingerprint=self.hash(plan)
            if not applying:return self.redact({**plan,"plan_hash":fingerprint})
            if payload.get("plan_hash")!=fingerprint:fail(409,"Repository plan changed")
            if plan["third_party_code"] and payload.get("confirm_third_party_code") is not True:fail(403,"Explicit third-party repository approval required")
            return self.repository_apply(plan)
        if command=="@apps":
            if confirm_write:fail(422,"App inventory is read-only")
            fields(payload,set(),{"source"})
            if not self.available():return {"status":"not_available_on_current_ha","apps":[]}
            return self.redact({"status":"ok","apps":self.rows(payload.get("source","installed"))})
        if command in ("@app_info","@app_stats","@app_logs"):
            if confirm_write:fail(422,"Read-only app operation")
            if command=="@app_info":
                fields(payload,{"slug"},{"slug","source"})
                info=self.read_info(payload["slug"],payload.get("source","installed"))
                # Only expose schema field names and types, never option values
                # or defaults, because app options may contain credentials.
                raw=info.get("schema")
                schema=[{k:x[k] for k in ("name","type","required") if k in x and isinstance(x[k],(str,bool))} for x in raw if isinstance(x,dict)] if isinstance(raw,list) else []
                editable,visible=self.option_schema(info)
                return self.redact({"app":project(info),"option_schema":schema,"editable_options":visible,"editable_option_types":editable})
            fields(payload,{"slug"},{"slug","lines"} if command=="@app_logs" else {"slug"})
            slug=payload["slug"];self.select(self.rows("installed"),slug)
            if command=="@app_stats":
                raw=self.call(f"/addons/{slug}/stats")
                return {k:v for k,v in raw.items() if isinstance(v,(int,float)) and k in {"cpu_percent","memory_usage","memory_limit","memory_percent","network_tx","network_rx","blk_read","blk_write"}} if isinstance(raw,dict) else {}
            lines=payload.get("lines",100)
            if type(lines) is not int or not 1<=lines<=1000:fail(422,"App log window must contain 1–1000 lines")
            from re import compile
            mask=compile(r"(?i)(password|token|secret|authorization|api[_-]?key)(\s*[:=]\s*)[^\s,;]+")
            raw=self.log_tail(slug,max(lines,2)).splitlines()[-lines:]
            return self.redact({"slug":slug,"lines":[mask.sub(r"\1\2[REDACTED]",x) for x in raw],"coverage":"recent_window_only"})
        if command not in ("@app_plan","@app_apply"):fail(404,"Unknown Supervisor app action")
        applying=command=="@app_apply"
        if applying and (require_read or not confirm_write):fail(403,"Exact approved app action required")
        if not applying and confirm_write:fail(422,"Plan is read-only")
        if not isinstance(payload,dict):fail(422,"Expected app parameters")
        proposed={k:v for k,v in payload.items() if k not in ("plan_hash","confirm_third_party_code")} if applying else payload
        plan=self.plan(proposed);fingerprint=self.hash(plan)
        if not applying:return self.redact({**plan,"plan_hash":fingerprint})
        if payload.get("plan_hash")!=fingerprint:fail(409,"App plan changed; preview again")
        if plan["third_party_code"] and payload.get("confirm_third_party_code") is not True:fail(403,"Explicit confirmation of third-party app installation/update required")
        return self.apply(plan)
