"""Typed HA system updates and radio operations using supported Core APIs.

No network credentials, commissioning codes, arbitrary cluster writes, raw
Supervisor URLs, arbitrary backup payloads or unbounded streaming commands are exposed.
Hardware outcomes are not inferred from a controller accepting a request.
"""
from __future__ import annotations
import re
import threading
import json,base64,os,stat
from pathlib import Path
from fastapi import HTTPException

SYSTEM_IDS={"core":"home_assistant_core_version_latest","os":"home_assistant_os_version_latest","supervisor":"home_assistant_supervisor_version_latest"}
RADIOS={"zha","zwave_js","matter","thread"}
IDENT=re.compile(r"[A-Za-z0-9_-]{1,128}")
IEEE=re.compile(r"(?:[a-fA-F0-9]{2}:){7}[a-fA-F0-9]{2}")
VERSION=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+~-]{0,79}")
LOCKS={"system_updates":threading.RLock(),"radio_network":threading.RLock()}
RADIO_ACTIONS={"zha":{"permit_join","close_join","network_backup","network_restore"},"zwave_js":{"refresh_values","rebuild_routes","set_parameter","nvm_backup","nvm_restore"},"matter":{"interview"},"thread":{"set_preferred"}}

def fail(code,message):raise HTTPException(code,message)
def strict(p,required,allowed):
    if not isinstance(p,dict) or not set(required)<=set(p)<=set(allowed):fail(422,"Unexpected platform management parameters")
def exact(value,pattern=IDENT):
    if not isinstance(value,str) or not pattern.fullmatch(value):fail(422,"Exact valid target required")
    return value

def project(row,keys):
    if not isinstance(row,dict):fail(502,"Unexpected platform response")
    return {k:row[k] for k in keys if k in row and isinstance(row[k],(str,int,float,bool,type(None)))}

class Platform:
    def __init__(self,*,config,request,ws,hash_data,audit,redact,backup_data,backup_root=None,nvm=None):
        self.config=config;self.request=request;self.ws=ws;self.hash=hash_data;self.audit=audit;self.redact=redact;self.backup=backup_data;self.backup_root=Path(backup_root) if backup_root else None;self.nvm=nvm
    def loaded(self,domain):
        info=self.config();components=info.get("components") if isinstance(info,dict) else None
        if not isinstance(components,list):fail(502,"Component inventory unavailable")
        return domain in components or any(isinstance(c,str) and c.startswith(domain+".") for c in components)
    def rows(self,kind):
        command={"entity":"config/entity_registry/list","device":"config/device_registry/list","entry":"config_entries/get"}[kind]
        value=self.ws({"type":command},timeout=15)
        if not isinstance(value,list) or len(value)>50000 or any(not isinstance(x,dict) for x in value):fail(502,"Registry inventory unavailable")
        return value
    def system_rows(self):
        if not self.loaded("hassio"):return {"supported":False,"updates":[],"note":"HA Container/Core is updated by its installation owner, not Forge."}
        rows=self.rows("entity");result=[]
        for component,uid in SYSTEM_IDS.items():
            candidates=[r for r in rows if r.get("platform")=="hassio" and r.get("unique_id")==uid and isinstance(r.get("entity_id"),str) and r["entity_id"].startswith("update.") and not r.get("disabled_by")]
            if not candidates:continue
            if len(candidates)!=1:fail(409,"Multiple system update entities match")
            entity=candidates[0]["entity_id"]
            state=self.request("GET","/api/states/"+entity,timeout=10)
            if not isinstance(state,dict) or not isinstance(state.get("attributes"),dict):fail(502,"System update metadata unavailable")
            attrs=state["attributes"]
            result.append({"component":component,"entity_id":entity,"state":state.get("state"),**project(attrs,("installed_version","latest_version","in_progress","supported_features","title"))})
        return {"supported":True,"updates":result}
    def system_plan(self,p):
        strict(p,{"component","version"},{"component","version"})
        component=p["component"];version=exact(p["version"],VERSION)
        if not isinstance(component,str) or component not in SYSTEM_IDS:fail(422,"Choose Core, OS or Supervisor")
        found=[x for x in self.system_rows()["updates"] if x["component"]==component]
        if len(found)!=1:fail(409,"System update entity not available on this installation")
        row=found[0];features=row.get("supported_features")
        if row.get("state")!="on" or row.get("latest_version")!=version or row.get("in_progress") is not False or not isinstance(row.get("installed_version"),str) or row["installed_version"]==version or type(features) is not int or not features&1:fail(409,"No matching pending system update or update already in progress")
        if component!="supervisor" and features&10!=10:fail(409,"HA does not expose version-bound installation with backup")
        info=self.ws({"type":"backup/info"},timeout=20)
        if not isinstance(info,dict) or info.get("state")!="idle" or info.get("agent_errors")!={} or not isinstance(info.get("backups"),list):fail(409,"Backup manager is not idle or its state is unknown")
        # For Supervisor the native entity does not expose backup or specific
        # version support. Require an existing successful HA backup instead.
        previous=[]
        for b in info.get("backups",[]):
            if not isinstance(b,dict) or b.get("homeassistant_included") is not True:continue
            agents=b.get("agents",b.get("agent_ids"))
            if isinstance(agents,(dict,list)) and set(agents)-set(b.get("failed_agent_ids") or []) and isinstance(b.get("backup_id"),str):previous.append(b["backup_id"])
        if component=="supervisor" and not previous:fail(409,"Create a successful Home Assistant backup before Supervisor update")
        return {"component":component,"version":version,"before":row,"native_backup":component!="supervisor","existing_core_backups":sorted(previous),"connection_may_interrupt":True,"os_reboot_may_be_required":component=="os"}
    def system_apply(self,plan):
        component=plan["component"];entity=plan["before"]["entity_id"]
        if self.backup:self.backup("system_update",component,plan)
        data={"version":plan["version"],"backup":True} if plan["native_backup"] else {}
        return self.dispatch("system_update",entity,plan,{"type":"call_service","domain":"update","service":"install","target":{"entity_id":entity},"service_data":data},timeout=120)
    def radio(self,p):
        domain=p.get("radio")
        if not isinstance(domain,str) or domain not in RADIOS:fail(422,"Choose ZHA, Z-Wave JS, Matter or Thread")
        if not self.loaded(domain):fail(409,"Selected integration is not loaded")
        # A domain may be listed as a loaded component solely because HA
        # discovers a controller whose config entry is ignored/not loaded.
        # Do not dispatch controller-specific commands to such an installation.
        if domain!="thread" and not any(
            row.get("domain")==domain and row.get("state")=="loaded"
            and not row.get("disabled_by") and row.get("source")!="ignore"
            for row in self.rows("entry")
        ):fail(409,"Selected integration has no loaded controller")
        return domain
    def device(self,domain,device_id,rows=None):
        exact(device_id);matches=[r for r in (self.rows("device") if rows is None else rows) if r.get("id")==device_id and any(isinstance(i,(list,tuple)) and len(i)==2 and i[0]==domain for i in r.get("identifiers",[]))]
        if len(matches)!=1:fail(404,"Device not owned by selected integration")
        row=matches[0]
        return {"id":device_id,**project(row,("name","name_by_user","manufacturer","model","disabled_by")),"config_entries":sorted(row.get("config_entries",[]))}
    def thread_datasets(self):
        raw=self.ws({"type":"thread/list_datasets"},timeout=15)
        if not isinstance(raw,dict) or not isinstance(raw.get("datasets"),list):fail(502,"Thread dataset inventory unavailable")
        return [project(r,("dataset_id","network_name","channel","preferred","source","preferred_border_agent_id")) for r in raw["datasets"]]
    @staticmethod
    def zha_backup_meta(backup):
        if not isinstance(backup,dict):fail(502,"ZHA backup metadata unavailable")
        metadata=backup.get("metadata",{});network=backup.get("network_info",{});node=backup.get("node_info",{})
        return {"metadata":project(metadata,("backup_time","source","format","version")),"network":project(network,("channel","pan_id","extended_pan_id","nwk_update_id")),"coordinator":project(node,("ieee","logical_type"))}
    def zha_backups(self):
        raw=self.ws({"type":"zha/network/backups/list"},timeout=30)
        if not isinstance(raw,list) or len(raw)>1000 or any(not isinstance(x,dict) for x in raw):fail(502,"ZHA backup inventory unavailable")
        return raw
    def zha_selected(self,ident):
        if not isinstance(ident,str) or not re.fullmatch(r"[a-f0-9]{64}",ident):fail(422,"Exact native ZHA backup ID required")
        found=[x for x in self.zha_backups() if self.hash(x)==ident]
        if len(found)!=1:fail(404,"Native ZHA backup unavailable or ambiguous")
        return found[0]
    def zha_identity(self,backup):
        # Exclude mutable sequence/frame counters from revision identity.
        # The key is hashed internally and never returned as raw data.
        n=backup.get("network_info",{});node=backup.get("node_info",{})
        if not all(k in n for k in ("pan_id","extended_pan_id","channel","network_key")) or not node.get("ieee"):
            fail(502,"ZHA network identity incomplete")
        key=n["network_key"]
        if not isinstance(key,dict) or not key.get("key"):fail(502,"ZHA network key identity incomplete")
        return self.hash({"pan_id":n["pan_id"],"extended_pan_id":n["extended_pan_id"],"channel":n["channel"],"coordinator":node["ieee"],"key":key["key"]})

    def zwave_parameters(self,device_id):
        raw=self.ws({"type":"zwave_js/get_config_parameters","device_id":device_id},timeout=20)
        if not isinstance(raw,dict) or len(raw)>1000:fail(502,"Z-Wave configuration parameter inventory unavailable")
        rows=[]
        for value_id,row in raw.items():
            if not isinstance(row,dict):continue
            meta=row.get("metadata",{})
            if not isinstance(meta,dict):continue
            description=" ".join(str(meta.get(k,"")) for k in ("label","description"))
            if re.search(r"(?i)password|credential|secret|network.key|pin.code|access.code",description):continue
            val=row.get("value")
            if val is not None and type(val) is not int:continue
            item={**project(row,("property","property_key","endpoint","configuration_value_type","value")),"metadata":project(meta,("description","label","type","min","max","unit","writeable","readable","default"))}
            if isinstance(meta.get("states"),dict):item["metadata"]["states"]={str(k):v for k,v in meta["states"].items() if isinstance(v,str) or type(v) is int}
            rows.append(item)
        return rows
    def zwave_parameter(self,device_id,property_,endpoint,key):
        matches=[row for row in self.zwave_parameters(device_id) if row.get("property")==property_ and row.get("endpoint")==endpoint and row.get("property_key")==key]
        if len(matches)!=1:fail(404,"Exact configuration parameter not found")
        return matches[0]

    def zwave_controller(self,entry):
        entry=exact(entry)
        matches=[r for r in self.rows("entry") if r.get("domain")=="zwave_js" and r.get("state")=="loaded" and r.get("entry_id")==entry]
        if len(matches)!=1:fail(404,"Loaded exact Z-Wave controller entry not found")
        raw=self.ws({"type":"zwave_js/network_status","entry_id":entry},timeout=20)
        controller=raw.get("controller") if isinstance(raw,dict) else None
        if not isinstance(controller,dict) or type(controller.get("home_id")) not in (int,str):fail(502,"Z-Wave controller identity unavailable")
        return project(controller,("home_id","sdk_version","own_node_id","firmware_version","rf_region"))
    def nvm_folder(self,entry):
        if not self.backup_root:fail(409,"Private controller backup storage unavailable")
        folder=self.backup_root/"zwave_nvm"/exact(entry)
        if folder.is_symlink() or folder.parent.is_symlink():fail(403,"Unsafe controller backup folder")
        return folder
    def nvm_record(self,entry,ident):
        if not isinstance(ident,str) or not re.fullmatch(r"\d{8}-\d{6}-\d{6}",ident):fail(422,"Exact controller backup ID required")
        try:
            parent=os.open(self.nvm_folder(entry),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:fd=os.open(ident+".json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
            finally:os.close(parent)
            with os.fdopen(fd,"rb") as handle:
                st=os.fstat(handle.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077 or st.st_size>2*1024*1024:raise ValueError
                raw=handle.read(2*1024*1024+1)
                if len(raw)>2*1024*1024:raise ValueError
            row=json.loads(raw)
            if set(row)!={"entry_id","identity","data","sha256"} or row["entry_id"]!=entry or self.hash(row["data"])!=row["sha256"]:raise ValueError
            binary=base64.b64decode(row["data"],validate=True)
            if not 1<=len(binary)<=1024*1024:raise ValueError
            return row
        except FileNotFoundError:fail(404,"Controller backup unavailable")
        except (ValueError,TypeError,OSError,KeyError):fail(503,"Controller backup invalid")
    def nvm_save(self,entry,identity):
        if not self.nvm or not self.backup:fail(409,"Private NVM backup transport unavailable")
        data=self.nvm(entry,"backup",None)
        if not isinstance(data,str) or not 1<=len(base64.b64decode(data,validate=True))<=1024*1024:fail(502,"Controller backup invalid")
        if self.zwave_controller(entry)!=identity:fail(409,"Controller identity changed during backup")
        saved=self.backup("zwave_nvm",entry,{"entry_id":entry,"identity":identity,"data":data,"sha256":self.hash(data)})
        if not saved:fail(502,"Controller backup not persisted")
        return Path(saved).stem

    def read_radio(self,p):
        strict(p,{"radio"},{"radio","device_id","entry_id","ieee","mode"});domain=self.radio(p)
        if domain=="thread":
            strict(p,{"radio"},{"radio"});return {"datasets":self.thread_datasets()}
        if domain=="zha":
            strict(p,{"radio"},{"radio","ieee","mode"})
            mode=p.get("mode","devices")
            if mode=="network":
                strict(p,{"radio","mode"},{"radio","mode"});data=self.ws({"type":"zha/network/settings"},timeout=20)
                if not isinstance(data,dict):fail(502,"ZHA network information unavailable")
                return {"radio_type":data.get("radio_type"),**self.zha_backup_meta(data.get("settings"))}
            if mode=="backups":
                strict(p,{"radio","mode"},{"radio","mode"});raw=self.zha_backups()
                return {"backups":[{"backup_id":self.hash(x),**self.zha_backup_meta(x)} for x in raw]}
            if mode=="clusters":
                strict(p,{"radio","mode","ieee"},{"radio","mode","ieee"});ieee=exact(p["ieee"],IEEE)
                raw=self.ws({"type":"zha/devices/clusters","ieee":ieee},timeout=20)
                if not isinstance(raw,list):fail(502,"ZHA cluster inventory unavailable")
                return {"ieee":ieee,"clusters":[project(x,("type","id","name","endpoint_id")) for x in raw]}
            if mode!="devices":fail(422,"Unsupported ZHA read mode")
            if "ieee" in p:
                ieee=exact(p["ieee"],IEEE);rows=[self.ws({"type":"zha/device","ieee":ieee},timeout=15)]
            else:rows=self.ws({"type":"zha/devices"},timeout=20)
            if not isinstance(rows,list):fail(502,"ZHA inventory unavailable")
            return {"devices":[project(r,("ieee","manufacturer","model","name","user_given_name","name_by_user","nwk","lqi","rssi","last_seen","available","device_type","power_source","quirk_applied","device_reg_id")) for r in rows]}
        if domain=="matter":
            strict(p,{"radio"},{"radio","device_id"})
            if "device_id" in p:
                device=self.device(domain,p["device_id"])
                result=self.ws({"type":"matter/ping_node","device_id":device["id"]},timeout=20)
                # HA returns a map of known addresses and boolean reachability.
                return {"device":device,"ping":{k:v for k,v in result.items() if isinstance(k,str) and type(v) is bool} if isinstance(result,dict) else None}
            rows=self.rows("device")
            devices=[self.device(domain,row["id"],rows) for row in rows if isinstance(row.get("id"),str) and any(isinstance(i,(list,tuple)) and len(i)==2 and i[0]==domain for i in row.get("identifiers",[]))]
            return {"devices":devices}
        strict(p,{"radio"},{"radio","device_id","entry_id","mode"})
        mode=p.get("mode","status")
        if mode=="nvm_backups":
            strict(p,{"radio","mode","entry_id"},{"radio","mode","entry_id"})
            entry=exact(p["entry_id"]);self.zwave_controller(entry);folder=self.nvm_folder(entry)
            rows=[]
            if folder.is_dir():
                for i,file in enumerate(folder.iterdir()):
                    if i>=10000:fail(413,"Controller backup inventory exceeds limit")
                    if file.suffix==".json" and re.fullmatch(r"\d{8}-\d{6}-\d{6}",file.stem) and file.is_file() and not file.is_symlink():
                        rows.append({"backup_id":file.stem,"bytes":file.stat().st_size})
            rows.sort(key=lambda r:r["backup_id"],reverse=True)
            return {"entry_id":entry,"backups":rows}
        if mode=="parameters":
            strict(p,{"radio","mode","device_id"},{"radio","mode","device_id"});device=self.device(domain,p["device_id"])
            return {"device":device,"parameters":self.zwave_parameters(device["id"])}
        if mode!="status":fail(422,"Unsupported Z-Wave read mode")
        if "device_id" in p and "entry_id" in p:fail(422,"Choose one device or one controller entry")
        if "device_id" in p:
            device=self.device(domain,p["device_id"]);raw=self.ws({"type":"zwave_js/node_status","device_id":device["id"]},timeout=15)
            return {"device":device,"status":project(raw,("node_id","status","is_ready","is_failed","is_listening","is_frequent_listening","is_routing","interview_stage","device_id","name"))}
        entries=self.rows("entry");matches=[r for r in entries if r.get("domain")==domain and r.get("state")=="loaded"]
        if "entry_id" not in p:return {"controllers":[project(r,("entry_id","title","state")) for r in matches]}
        key=exact(p["entry_id"])
        if not any(r.get("entry_id")==key for r in matches):fail(404,"Z-Wave controller entry not found")
        raw=self.ws({"type":"zwave_js/network_status","entry_id":key},timeout=20)
        if not isinstance(raw,dict):fail(502,"Z-Wave network state unavailable")
        controller=raw.get("controller",{});nodes=controller.get("nodes",[])
        return {"controller":project(controller,("home_id","sdk_version","own_node_id","firmware_version","rf_region","status","is_rebuilding_routes","inclusion_state")),"nodes":[project(r,("node_id","status","is_ready","is_failed","is_listening","interview_stage","device_id","name")) for r in nodes],"client":project(raw.get("client",{}),("state","driver_version","server_version"))}
    def radio_plan(self,p):
        strict(p,{"radio","action"},{"radio","action","device_id","dataset_id","seconds","property","property_key","endpoint","value","backup_id","entry_id"});domain=self.radio(p);action=p["action"]
        if not isinstance(action,str) or action not in RADIO_ACTIONS[domain]:fail(422,"Unsupported radio operation")
        plan={"radio":domain,"action":action}
        if domain=="zha":
            if action=="network_restore":
                strict(p,{"radio","action","backup_id"},{"radio","action","backup_id"})
                selected=self.zha_selected(p["backup_id"])
                current=self.ws({"type":"zha/network/settings"},timeout=20)
                if not isinstance(current,dict) or not isinstance(current.get("settings"),dict):fail(502,"ZHA network unavailable")
                return {**plan,"backup_id":p["backup_id"],"target":"zha_network","before":self.zha_backup_meta(current["settings"]),
                        "current_identity":self.zha_identity(current["settings"]),"restored":self.zha_backup_meta(selected),"restored_identity":self.zha_identity(selected),
                        "recovery_backup_planned":True,"network_may_be_interrupted":True}
            if action=="network_backup":
                strict(p,{"radio","action"},{"radio","action"})
                current=self.ws({"type":"zha/network/settings"},timeout=20)
                if not isinstance(current,dict):fail(502,"ZHA network unavailable")
                return {**plan,"network":self.zha_backup_meta(current.get("settings")),"target":"zha_network","private_backup":True}
            strict(p,{"radio","action"},{"radio","action","seconds"})
            seconds=p.get("seconds",60 if action=="permit_join" else 0)
            if type(seconds) is not int or not (1<=seconds<=120 if action=="permit_join" else seconds==0):fail(422,"Join window must be 1–120 seconds, or zero to close")
            return {**plan,"seconds":seconds,"target":"zha_network"}
        if domain=="thread":
            strict(p,{"radio","action","dataset_id"},{"radio","action","dataset_id"});key=exact(p["dataset_id"])
            rows=self.thread_datasets();found=[r for r in rows if r.get("dataset_id")==key]
            if len(found)!=1:fail(404,"Unknown Thread dataset")
            if found[0].get("preferred") is True:fail(409,"Dataset already preferred")
            return {**plan,"dataset_id":key,"before":rows}
        if action in {"nvm_backup","nvm_restore"}:
            required={"radio","action","entry_id"}|({"backup_id"} if action=="nvm_restore" else set())
            strict(p,required,required);entry=exact(p["entry_id"]);identity=self.zwave_controller(entry)
            result={**plan,"entry_id":entry,"controller":identity,"private_backup":True}
            if action=="nvm_restore":
                row=self.nvm_record(entry,p["backup_id"])
                if row["identity"]!=identity:fail(409,"Backup belongs to a different controller or firmware; use native HA migration for cross-controller recovery")
                result.update(backup_id=p["backup_id"],backup_hash=row["sha256"],recovery_backup_planned=True,network_may_be_interrupted=True)
            return result
        if action=="set_parameter":
            strict(p,{"radio","action","device_id","property","value"},{"radio","action","device_id","property","property_key","endpoint","value"});device=self.device(domain,p["device_id"])
            prop=p["property"];endpoint=p.get("endpoint",0);key=p.get("property_key");value=p["value"]
            if any(type(x) is not int for x in (prop,endpoint,value)) or not 0<=prop<=65535 or not 0<=endpoint<=127 or key is not None and (type(key) is not int or not 0<=key<=2**32-1):fail(422,"Invalid exact Z-Wave parameter address/value")
            row=self.zwave_parameter(device["id"],prop,endpoint,key);meta=row["metadata"]
            if meta.get("writeable") is not True or meta.get("readable") is not True or type(row.get("value")) is not int or type(meta.get("min")) not in (int,float) or type(meta.get("max")) not in (int,float) or not meta["min"]<=value<=meta["max"] or row["value"]==value or "states" in meta and str(value) not in meta["states"]:fail(409,"Parameter value is not a new supported scalar in its native range")
            return {**plan,"device":device,"parameter":row,"value":value,"property":prop,"property_key":key,"endpoint":endpoint}
        strict(p,{"radio","action","device_id"},{"radio","action","device_id"});device=self.device(domain,p["device_id"])
        if device.get("disabled_by"):fail(409,"Device is disabled")
        return {**plan,"device":device}
    def radio_apply(self,plan):
        domain=plan["radio"];action=plan["action"]
        if action in {"nvm_backup","nvm_restore"}:
            entry=plan["entry_id"];identity=plan["controller"]
            if self.zwave_controller(entry)!=identity:fail(409,"Controller changed during preparation")
            intent=self.audit("zwave_"+action,entry,"preparing",plan,durable=True)
            dispatched=False
            try:
                if action=="nvm_backup":
                    saved=self.nvm_save(entry,identity)
                    event=self.audit("zwave_nvm_backup",entry,"verified",{"dispatch_event_id":intent["event_id"],"backup_id":saved},durable=True)
                    return {"status":"ok","verified":True,"backup_id":saved,"audit_event_id":event["event_id"]}
                row=self.nvm_record(entry,plan["backup_id"])
                if row["sha256"]!=plan["backup_hash"] or row["identity"]!=identity:fail(409,"Controller backup changed")
                recovery=self.nvm_save(entry,identity)
                self.audit("zwave_nvm_restore",entry,"dispatching",{"dispatch_event_id":intent["event_id"],"recovery_backup_id":recovery},durable=True)
                dispatched=True
                result=self.nvm(entry,"restore",row["data"])
                if result is not True:fail(502,"Controller did not complete restoration")
                current=self.zwave_controller(entry)
                same=current==identity
                event=self.audit("zwave_nvm_restore",entry,"accepted",{"dispatch_event_id":intent["event_id"],"recovery_backup_id":recovery,"controller_identity_matches":same},durable=True)
                return {"status":"accepted","verified":False,"controller_identity_matches":same,"recovery_backup_id":recovery,"audit_event_id":event["event_id"],"note":"Controller completed restore; verify actual device reachability separately."}
            except Exception:
                event=self.audit("zwave_"+action,entry,"uncertain" if dispatched else "failed",{"dispatch_event_id":intent["event_id"],"restore_dispatched":dispatched},durable=True)
                return {"status":"outcome_unknown" if dispatched else "failed","verified":False,"outcome_unknown":dispatched,"audit_event_id":event["event_id"],"note":"Inspect controller and private backup before another request."}
        if action=="network_restore":
            if not self.backup:fail(409,"Private recovery backup storage unavailable")
            selected=self.zha_selected(plan["backup_id"])
            current=self.ws({"type":"zha/network/settings"},timeout=20)
            if self.zha_identity(current["settings"])!=plan["current_identity"]:fail(409,"ZHA network changed during preparation")
            intent=self.audit("zha_network_restore","zha_network","preparing",plan,durable=True)
            dispatched=False
            try:
                fresh=self.ws({"type":"zha/network/backups/create"},timeout=60)
                if not isinstance(fresh,dict) or fresh.get("is_complete") is not True or self.zha_identity(fresh["backup"])!=plan["current_identity"]:
                    fail(409,"Complete current ZHA recovery backup unavailable")
                saved=self.backup("zha_network","network",fresh["backup"])
                if not saved:fail(409,"Recovery backup was not saved")
                self.audit("zha_network_restore","zha_network","dispatching",{"dispatch_event_id":intent["event_id"],"private_backup_created":True},durable=True)
                dispatched=True
                self.ws({"type":"zha/network/backups/restore","backup":selected,"ezsp_force_write_eui64":False},timeout=90)
                after=self.ws({"type":"zha/network/settings"},timeout=20)
                verified=self.zha_identity(after["settings"])==plan["restored_identity"]
                event=self.audit("zha_network_restore","zha_network","verified" if verified else "accepted",{"dispatch_event_id":intent["event_id"],"recovery_backup_created":True,"network_identity_verified":verified},durable=True)
                return {"status":"ok" if verified else "accepted","verified":verified,"recovery_backup_created":True,"audit_event_id":event["event_id"],"note":"Network identity readback does not establish that all devices are reachable."}
            except Exception:
                event=self.audit("zha_network_restore","zha_network","uncertain" if dispatched else "failed",{"dispatch_event_id":intent["event_id"],"restore_dispatched":dispatched},durable=True)
                return {"status":"outcome_unknown" if dispatched else "failed","verified":False,"outcome_unknown":dispatched,"audit_event_id":event["event_id"],"note":"Inspect controller state and recovery backup; never repeat an uncertain restore."}
        if action=="network_backup":
            if not self.backup:fail(409,"Private backup storage unavailable")
            intent=self.audit("zha_network_backup","zha_network","dispatching",plan,durable=True)
            try:
                result=self.ws({"type":"zha/network/backups/create"},timeout=60)
                raw=result.get("backup") if isinstance(result,dict) else None
                if not isinstance(raw,dict) or result.get("is_complete") is not True:fail(502,"ZHA did not return a complete network backup")
                proof=self.zha_backup_meta(raw);saved=self.backup("zha_network","network",raw)
                event=self.audit("zha_network_backup","zha_network","verified",{"dispatch_event_id":intent["event_id"],"metadata":proof,"private_backup_reference":str(saved)},durable=True)
                return {"status":"ok","verified":True,"private_backup_created":True,"metadata":proof,"audit_event_id":event["event_id"],"note":"Network credentials remain in private backup storage and HA's native ZHA backup; never included in an MCP response."}
            except Exception:
                self.audit("zha_network_backup","zha_network","uncertain",{"dispatch_event_id":intent["event_id"]},durable=True);fail(502,"ZHA network backup requires verification")
        if action=="set_parameter":
            target=plan["device"]["id"];command={"type":"zwave_js/set_config_parameter","device_id":target,"property":plan["property"],"endpoint":plan["endpoint"],"value":plan["value"]}
            if plan["property_key"] is not None:command["property_key"]=plan["property_key"]
            if self.backup:self.backup("zwave_parameter",target,plan["parameter"])
            result=self.dispatch("zwave_parameter",target,plan,command,timeout=60)
            if result["status"]=="accepted":
                for _ in range(4):
                    try:row=self.zwave_parameter(target,plan["property"],plan["endpoint"],plan["property_key"])
                    except Exception:break
                    if row.get("value")==plan["value"]:
                        event=self.audit("zwave_parameter",target,"verified",{"dispatch_event_id":result["audit_event_id"],"parameter":row},durable=True)
                        result.update(status="ok",verified=True,audit_event_id=event["event_id"]);break
                    import time;time.sleep(.4)
            return result
        if domain=="zha":
            target="zha_network";command={"type":"call_service","domain":"zha","service":"permit","service_data":{"duration":plan["seconds"]}}
        elif domain=="thread":
            target=plan["dataset_id"];command={"type":"thread/set_preferred_dataset","dataset_id":target}
            if self.backup:self.backup("thread_preference",target,plan["before"])
        else:
            target=plan["device"]["id"];command={"type":{"refresh_values":"zwave_js/refresh_node_values","rebuild_routes":"zwave_js/rebuild_node_routes","interview":"matter/interview_node"}[action],"device_id":target}
        result=self.dispatch(domain+"_"+action,target,plan,command,timeout=60)
        if domain=="thread" and result["status"]=="accepted":
            try:verified=any(r.get("dataset_id")==target and r.get("preferred") is True for r in self.thread_datasets())
            except Exception:verified=False
            if verified:
                ev=self.audit(domain+"_"+action,target,"verified",{"dispatch_event_id":result["audit_event_id"]},durable=True)
                result.update(status="ok",verified=True,audit_event_id=ev["event_id"])
        return result
    def dispatch(self,kind,target,plan,command,*,timeout):
        intent=self.audit(kind,target,"dispatching",plan,durable=True)
        try:reply=self.ws(command,timeout=timeout)
        except Exception as exc:
            event=self.audit(kind,target,"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True)
            return {"status":"outcome_unknown","verified":False,"outcome_unknown":True,"audit_event_id":event["event_id"],"note":"Connection or controller response lost. Inspect current state before any new request."}
        ok=reply is not False
        event=self.audit(kind,target,"accepted" if ok else "failed",{"dispatch_event_id":intent["event_id"]},durable=True)
        return {"status":"accepted" if ok else "failed","verified":False,"outcome_unknown":False,"audit_event_id":event["event_id"],"note":"HA acknowledged dispatch, not successful completion. Check current status before retrying." if ok else "Controller reported failure."}
    def execute(self,domain,command,payload,confirm_write,require_read):
        if command in {"@system_updates","@radio_status"}:
            if confirm_write:fail(422,"Status is read-only")
            if domain=="system_updates":strict(payload,set(),set());return self.system_rows()
            return self.read_radio(payload)
        applying=command.endswith("_apply")
        if applying and (require_read or not confirm_write):fail(403,"Authorized write confirmation required")
        if not applying and confirm_write:fail(422,"Preview is read-only")
        if not isinstance(payload,dict):fail(422,"Management payload must be an object")
        proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
        with LOCKS[domain]:
            plan=self.system_plan(proposed) if domain=="system_updates" else self.radio_plan(proposed)
            fingerprint=self.hash(plan)
            if not applying:return self.redact({**plan,"plan_hash":fingerprint})
            if payload.get("plan_hash")!=fingerprint:fail(409,"Platform management plan changed; preview again")
            return self.system_apply(plan) if domain=="system_updates" else self.radio_apply(plan)
