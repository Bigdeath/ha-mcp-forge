"""Fixed Home Assistant calendar, blueprint and backup management contracts.

Only known native WS operations are dispatched. Plans describe exact targets,
current-state revisions and user input. No URL import, generic proxy or
automatic restore is exposed; all HA writes use the normal MCP journal.
"""
from collections import OrderedDict
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import hashlib
import ast
import json
import re
import time
import threading
import yaml
from fastapi import HTTPException


CONFIG_DOMAINS={"automation":"automations.yaml","script":"scripts.yaml","scene":"scenes.yaml"}
DOMAINS={"calendar":("@event_plan","@event_apply"),"blueprint":("@blueprint_import","@blueprint_render","@blueprint_plan","@blueprint_apply"),"backup":("@backup_plan","@backup_apply","@restore_plan","@restore_selection_plan","@restore_selection_apply"),
         **{domain:("@config_get","@config_plan","@config_apply") for domain in CONFIG_DOMAINS},
         "registry_admin":("@registry_plan","@registry_apply"),
         "config_subentries":("@subentries","@subentry_plan","@subentry_apply"),
         "assist_pipeline":("@assist_list","@assist_plan","@assist_apply"),
         "event_bus":("@custom_event_plan","@custom_event_apply"),
         "supervisor_apps":("@apps","@app_info","@app_stats","@app_logs","@app_plan","@app_apply","@repositories","@repository_plan","@repository_apply"),
         "system_updates":("@system_updates","@system_plan","@system_apply"),
         "radio_network":("@radio_status","@radio_plan","@radio_apply"),
         "yaml_files":("@file_locations","@file_plan","@file_apply"),
         "frontend_themes":("@themes","@theme_plan","@theme_apply"),
         "frontend_modules":("@modules","@module_plan","@module_apply"),
         "recorder_admin":("@recorder_info","@recorded_activity","@recorder_plan","@recorder_apply"),
         "forge_inventory":("@installed_packages",),
         "forge_diagnostics":("@mqtt_device","@bluetooth_scanners","@cloud_status","@assist_devices","@assist_runs","@assist_run"),
         "logger_admin":("@logger_plan","@logger_apply")}
CONFIG_LOCK=threading.RLock()
# Only ordinary create/update plans are eligible. Critical plans must always
# retain their full input so the outer risk policy can classify them.
CONFIG_PLAN_ACTOR=ContextVar("forge_config_plan_actor",default=None)
_CONFIG_PLANS=OrderedDict()
_CONFIG_PLAN_TTL=600
_CONFIG_PLAN_MAX=32
_CONFIG_PLAN_BYTES=4*1024*1024

def _config_plan_scope(root,domain,fingerprint):
    return (str(root.resolve()),CONFIG_PLAN_ACTOR.get(),domain,fingerprint)

def _prune_config_plans():
    now=time.monotonic()
    for key,(expires,_) in list(_CONFIG_PLANS.items()):
        if expires<=now:del _CONFIG_PLANS[key]

def _remember_config_plan(key,payload):
    # Store immutable JSON only; never persist configuration or credentials.
    raw=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode()
    if len(raw)>_CONFIG_PLAN_BYTES:return
    _prune_config_plans()
    _CONFIG_PLANS.pop(key,None)
    _CONFIG_PLANS[key]=(time.monotonic()+_CONFIG_PLAN_TTL,raw)
    while len(_CONFIG_PLANS)>_CONFIG_PLAN_MAX or sum(len(raw) for _,raw in _CONFIG_PLANS.values())>_CONFIG_PLAN_BYTES:
        _CONFIG_PLANS.popitem(last=False)

def _compact_config_plan(key,provided):
    _prune_config_plans()
    cached=_CONFIG_PLANS.get(key)
    if cached is None:fail(409,"Prepared ordinary create/update plan unavailable or expired; repeat @config_plan. Delete, run and protected review require full apply_payload.")
    proposed=json.loads(cached[1])
    if any(proposed.get(k)!=v for k,v in provided.items()):
        fail(409,"Compact configuration target or action differs from prepared plan")
    # Defense in depth: no critical plan may be recovered from compact input.
    if proposed.get("action") not in {"create","update"} or "review_protected_conditions" in proposed or "skip_condition" in proposed:
        fail(403,"Critical configuration operations require full apply_payload")
    return proposed

CONFIG_KEY=re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
ENTITY_ID=re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")


def descriptors(domain):
    rows=[]
    for name in DOMAINS[domain]:
        write=name.endswith("_apply")
        if domain in CONFIG_DOMAINS:
            required=[] if name in {"@config_get","@config_apply"} else ["action"]
            optional=["config_key","entity_id"] if name=="@config_get" else ["config_key","entity_id","config","skip_condition","review_protected_conditions"]
        elif domain=="registry_admin":
            required=["action","kind"];optional=["id","scope","order","config"]
        elif domain=="config_subentries":
            required=["entry_id"] if name=="@subentries" else ["entry_id","subentry_id","title"];optional=["limit","offset"] if name=="@subentries" else []
        elif domain=="assist_pipeline":
            required=[] if name=="@assist_list" else ["action"]
            optional=[] if name=="@assist_list" else ["pipeline_id","base_pipeline_id","changes","text","conversation_id"]
        elif domain=="event_bus":
            required=["event_type"];optional=["data"]
        elif domain=="backup" and name in ("@restore_selection_plan","@restore_selection_apply"):
            required=["backup_id","agent_id","recovery_backup_id"];optional=["restore_database","restore_addons","restore_folders"]
        elif domain=="blueprint" and name in ("@blueprint_import","@blueprint_render"):
            required=["url"] if name=="@blueprint_import" else ["domain","path","input"];optional=[]
        elif domain=="recorder_admin":
            if name=="@recorded_activity":required=[];optional=["minutes","start","end","entity_ids","limit"]
            else:required=[] if name=="@recorder_info" else ["action"];optional=[] if name=="@recorder_info" else ["statistic_id","start_time","adjustment","unit","backup_id","external_backup_reference","confirm_full_backup"]
        elif domain=="forge_diagnostics":
            if __package__:from .diagnostic_reads import COMMANDS
            else:from diagnostic_reads import COMMANDS
            required,optional=COMMANDS[name]
        elif domain=="forge_inventory":
            required=[];optional=["include_usage"]
        elif domain=="logger_admin":
            required=["logger","level"];optional=[]
        elif domain=="frontend_themes":
            required=[] if name=="@themes" else ["action"];optional=["name"] if name=="@themes" else ["name","name_dark"]
        elif domain=="frontend_modules":
            required=[] if name=="@modules" else ["old_url","new_url"];optional=[]
            if write:required.append("confirm_third_party_code")
        elif domain=="yaml_files":
            required=[] if name=="@file_locations" else ["action","path"];optional=[] if name=="@file_locations" else ["yaml"]
        elif domain=="system_updates":
            required=[] if name=="@system_updates" else ["component","version"];optional=[]
        elif domain=="radio_network":
            required=["radio"] if name=="@radio_status" else ["radio","action"]
            optional=["device_id","entry_id","ieee","mode"] if name=="@radio_status" else ["device_id","dataset_id","seconds","property","property_key","endpoint","value","backup_id","entry_id"]
        elif domain=="supervisor_apps" and name in {"@repositories","@repository_plan","@repository_apply"}:
            required=[] if name=="@repositories" else ["action"];optional=[] if name=="@repositories" else ["url","slug"]+["confirm_third_party_code"]*write
        elif domain=="supervisor_apps":
            required=[] if name=="@apps" else ["slug","action"] if name in ("@app_plan","@app_apply") else ["slug"]
            optional=["source"] if name in ("@apps","@app_info") else ["lines"] if name=="@app_logs" else ["version","changes","backup_id"] if name=="@app_plan" else ["version","changes","backup_id","confirm_third_party_code"] if write else []
        else:
            required=({"calendar":["action","entity_id"],"blueprint":["action","domain","path"],"backup":["backup_id"] if name=="@restore_plan" else ["action"]}[domain])
            optional={"calendar":["event","uid","window_start","window_end"],"blueprint":["yaml"],"backup":["backup_id"] if name!="@restore_plan" else []}[domain]
        if domain in CONFIG_DOMAINS and name=="@config_apply":optional=["action",*optional]
        if write:required=[*required,"plan_hash"]
        rows.append({"domain":domain,"name":name,"type":name,"access":"write" if write else "read","streaming":False,
                     "transport":"integration_action" if write else "integration_read","required_fields":required,"optional_fields":optional,
                     "call":{"tool":"ha_integration","body":{"domain":domain,"command":name,"confirm_write":True}} if write else
                     {"type":"integration","domain":domain,"command":name}})
        if domain in CONFIG_DOMAINS and name=="@config_apply":
            rows[-1]["payload_contract"]="Copy compact_apply_payload for ordinary create/update, or full apply_payload for delete, run and protected review; confirm_write=true. Full original plan inputs remain supported."
    return rows


def fail(code,message):
    raise HTTPException(code,message)


def strict(payload,required,allowed):
    if not isinstance(payload,dict) or not set(required)<=set(payload)<=set(allowed):
        fail(422,"Unexpected or missing management parameters")


def iso_datetime(value):
    if not isinstance(value,str) or len(value)>50:fail(422,"Timezone-aware ISO datetime required")
    try:d=datetime.fromisoformat(value.replace("Z","+00:00"))
    except ValueError:fail(422,"Invalid ISO datetime")
    if d.tzinfo is None:fail(422,"Timezone-aware ISO datetime required")
    return d


def event_time(value):
    if not isinstance(value,str):fail(422,"ISO date or datetime required")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value):
        try:return date.fromisoformat(value)
        except ValueError:fail(422,"Invalid calendar date")
    return iso_datetime(value)


def event_content(event):
    strict(event,{"start","end","summary"},{"start","end","summary","description","location"})
    start,end=event_time(event["start"]),event_time(event["end"])
    if type(start)!=type(end) or not start<end or end-start>timedelta(days=30):fail(422,"Event must have a positive duration of at most 30 days")
    if isinstance(start,datetime) and end-start<timedelta(minutes=1):fail(422,"Calendar event must last at least one minute")
    for key in ("summary","description","location"):
        if key in event and (not isinstance(event[key],str) or len(event[key])>(256 if key=="summary" else 8192)):fail(422,"Invalid calendar event text")
    if not event["summary"].strip():fail(422,"Calendar event summary required")
    return {**event,"start":start.isoformat(),"end":end.isoformat()}


def calendar_read_event(row):
    if not isinstance(row,dict):return None
    data={}
    for k in ("start","end"):
        value=row.get(k)
        if isinstance(value,dict):value=value.get("dateTime",value.get("date"))
        if not isinstance(value,str):return None
        try:data[k]=event_time(value).isoformat()
        except HTTPException:return None
    data["summary"]=row.get("summary")
    for k in ("description","location"):
        if isinstance(row.get(k),str):data[k]=row[k]
    return data


def event_same(left,right):
    if not isinstance(left,dict):return False
    for key in ("start","end"):
        try:
            if event_time(left[key])!=event_time(right[key]):return False
        except (HTTPException,KeyError):return False
    return all((left.get(k) or "")==(right.get(k) or "") for k in ("summary","description","location"))


class Manager:
    def __init__(self,*,request,ws,hash_data,audit,root,backup,check,protected,inventory,scan,redact,backup_data=None,dashboard_scan=None):
        self.request=request;self.ws=ws;self.hash=hash_data;self.audit=audit;self.root=Path(root);self.backup=backup
        self.check=check;self.protected=protected;self.inventory=inventory;self.scan=scan;self.redact=redact
        self.backup_data=backup_data;self.dashboard_scan=dashboard_scan

    def _config_registry(self,domain):
        rows=self.ws({"type":"config/entity_registry/list"},timeout=15)
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            fail(502,"Entity registry unavailable")
        return [r for r in rows if isinstance(r.get("entity_id"),str) and r["entity_id"].startswith(domain+".")
                and r.get("platform")==("homeassistant" if domain=="scene" else domain)]

    def _config_target(self,domain,p,allow_missing=False):
        key=p.get("config_key");entity=p.get("entity_id")
        if entity is not None and (not isinstance(entity,str) or not ENTITY_ID.fullmatch(entity) or not entity.startswith(domain+".")):
            fail(422,"Exact configuration entity ID required")
        if key is not None and (not isinstance(key,str) or not CONFIG_KEY.fullmatch(key) or domain=="script" and not re.fullmatch(r"[a-z0-9_]+",key)):
            fail(422,"Invalid Home Assistant configuration key")
        if key is None and entity is None:fail(422,"Provide config_key or entity_id from Home Assistant")
        rows=self._config_registry(domain)
        if entity:
            matches=[r for r in rows if r.get("entity_id")==entity]
            if len(matches)!=1 or not isinstance(matches[0].get("unique_id"),str):
                fail(404,"Configuration entity not found in registry")
            actual=matches[0]["unique_id"]
            if key is not None and key!=actual:fail(409,"Configuration key and entity ID disagree")
            key=actual
            if not CONFIG_KEY.fullmatch(key) or domain=="script" and not re.fullmatch(r"[a-z0-9_]+",key):fail(422,"Unsupported configuration key")
        else:
            matches=[r for r in rows if r.get("unique_id")==key]
            if len(matches)>1:fail(409,"Configuration key is ambiguous")
            entity=matches[0]["entity_id"] if matches else None
        if not allow_missing and key is None:fail(404,"Configuration target absent")
        return key,entity

    def _config_path(self,domain):
        return "/api/config/"+domain+"/config/"

    def _config_get(self,domain,key):
        try:result=self.request("GET",self._config_path(domain)+key,timeout=15)
        except HTTPException as exc:
            if exc.status_code==404:return None
            raise
        if not isinstance(result,dict):fail(502,"Unexpected Home Assistant configuration response")
        if domain!="script" and result.get("id")!=key:fail(409,"Native config response has another ID")
        return result

    def _config_file(self,domain):
        path=self.root/CONFIG_DOMAINS[domain]
        if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
            fail(403,"Unsafe native configuration file")
        if not path.exists():return path,None,None
        if not path.is_file() or path.stat().st_size>8*1024*1024:fail(409,"Native configuration file unavailable or too large")
        try:
            raw=path.read_bytes()
            # Core assigns missing IDs when editing automation/scene files;
            # do not silently modify unrelated entries as a side effect.
            if domain!="script":
                parsed=yaml.safe_load(raw)
                if parsed is not None and (not isinstance(parsed,list) or any(not isinstance(x,dict) or not isinstance(x.get("id"),str) for x in parsed)):
                    fail(409,"Native config file includes entries without stable IDs or unsupported YAML")
            else:
                parsed=yaml.safe_load(raw)
                if parsed is not None and not isinstance(parsed,dict):fail(409,"Unsupported script configuration")
        except (OSError,ValueError,yaml.YAMLError,RecursionError):fail(409,"Native config file could not be inspected; use the existing YAML workflow")
        return path,hashlib.sha256(raw).hexdigest(),parsed

    def _config_refs(self,entity,path,domain,key,parsed):
        if not entity:return []
        entries,failures=self.inventory()
        if failures:fail(409,"Configuration reference inventory incomplete")
        refs=[]
        for relative,file,size in entries:
            if file==path:
                # Other entries in the same canonical configuration file can
                # reference this target just as entries in included files can.
                rest={k:v for k,v in (parsed or {}).items() if k!=key} if domain=="script" else [x for x in (parsed or []) if x.get("id")!=key]
                if re.search(r"(?<![A-Za-z0-9_])"+re.escape(entity)+r"(?![A-Za-z0-9_])",yaml.safe_dump(rest)):
                    refs.append(relative)
                continue
            if size>2*1024*1024:fail(409,"Reference scan contains an oversized file")
            count,_=self.scan(file,entity)
            if count:refs.append(relative)
        if self.dashboard_scan is not None:
            dashboards=self.dashboard_scan(entity)
            if dashboards.get("unreadable"):fail(409,"Dashboard reference scan incomplete")
            refs.extend("dashboard:"+str(row["url_path"]) for row in dashboards.get("references",[]))
        return sorted(set(refs))

    def _config_protected(self,domain,config):
        value=dict(config);value.pop("id",None)
        blocked=self.protected(yaml.safe_dump(value))
        if "use_blueprint" in value:
            ref=value["use_blueprint"]
            if not isinstance(ref,dict) or not isinstance(ref.get("path"),str):
                fail(422,"Blueprint reference requires its local path")
            text=self._read_blueprint(self._blueprint_path(domain,ref["path"]))
            if text is None:fail(409,"Referenced blueprint not readable")
            # Bind the blueprint source into the plan as well, so external
            # edits cannot change what an approved run or write would execute.
            blueprint_hash=self.hash(text)
            return blocked+self.protected(text,allow_blueprint_inputs=True),blueprint_hash
        return blocked,None

    @staticmethod
    def _conditional_review(before, after):
        """Only existing template-condition text may change. No new actions,
        targets, variables, triggers, code, blueprint or structural changes.
        The changed reachability of existing protected actions is itself
        critical; the caller must authorize the exact plan separately.
        """
        changes=[]
        def walk(a,b,path):
            if type(a) is not type(b):fail(403,"Protected condition review cannot change configuration structure")
            if isinstance(a,dict):
                if a.keys()!=b.keys():fail(403,"Protected condition review cannot add or remove fields")
                for k,v in a.items():
                    sub=path+"/"+str(k).replace("~","~0").replace("/","~1")
                    if k=="value_template" and a.get("condition")=="template" and b.get("condition")=="template" and v!=b[k]:
                        if not isinstance(v,str) or not isinstance(b[k],str) or not v.strip() or not b[k].strip() or max(len(v),len(b[k]))>2048:
                            fail(422,"Condition review requires bounded literal template text")
                        # Approval details must not store credential material.
                        if re.search(r"(?i)(?:password|secret|api[_-]?key|access[_-]?token|bearer\s|-----begin)",v+" "+b[k]):
                            fail(403,"Credential-related templates require local administration")
                        changes.append({"path":sub,"before":v,"after":b[k]})
                        if len(changes)>8:fail(422,"Review at most eight existing conditions per plan")
                    else:walk(v,b[k],sub)
            elif isinstance(a,list):
                if len(a)!=len(b):fail(403,"Protected condition review cannot change step lists")
                for idx,(left,right) in enumerate(zip(a,b)):walk(left,right,path+"/"+str(idx))
            elif a!=b:fail(403,"Protected condition review may only change existing condition templates")
        walk(before,after,"")
        if not changes:fail(422,"No changed existing condition templates")
        if len(json.dumps(changes,ensure_ascii=True).encode())>16000:fail(422,"Condition review exceeds the approval size limit")
        return changes


    @staticmethod
    def _ordinary_notification_conditions(before, after, changes):
        """Conservative, installation-neutral proof for a pure notification
        branch extension. Never execute templates or trust UI selectors.
        If the proof is inconclusive, the existing critical approval remains.
        """
        def parse(value):
            if not isinstance(value,str) or not value.strip().startswith("{{") or not value.strip().endswith("}}"):
                raise ValueError
            return ast.parse("("+value.strip()[2:-2].strip()+")",mode="eval").body
        def signature(node):return ast.dump(node,include_attributes=False)
        def resolve(value,pointer):
            for key in pointer.strip("/").split("/"):
                key=key.replace("~1","/").replace("~0","~")
                value=value[int(key)] if isinstance(value,list) else value[key]
            return value
        def simple_name(value):
            node=parse(value)
            if isinstance(node,ast.Name):return node.id
            if isinstance(node,ast.Attribute) and isinstance(node.value,ast.Name) and node.value.id=="repeat" and node.attr=="item":return "repeat.item"
            raise ValueError
        def is_notifications(values):
            return bool(values) and len(values)<=32 and all(isinstance(v,str) and re.fullmatch(r"notify\.[a-z0-9_]+",v) for v in values)
        def guard_values(guard):
            clauses=guard.values if isinstance(guard,ast.BoolOp) and isinstance(guard.op,ast.And) else [guard]
            finite={}
            for clause in clauses:
                if not isinstance(clause,ast.Compare) or not isinstance(clause.left,ast.Name) or len(clause.ops)!=1 or not isinstance(clause.ops[0],ast.Eq):raise ValueError
                right=clause.comparators[0]
                if isinstance(right,ast.List):
                    values=[item.value if isinstance(item,ast.Constant) else None for item in right.elts]
                    if not is_notifications(values) or clause.left.id in finite or clause.left.id in {"repeat","wait","this","trigger"}:raise ValueError
                    finite[clause.left.id]=tuple(values)
                elif not isinstance(right,ast.Constant) or type(right.value) is not str:raise ValueError
            if len(finite)!=1:raise ValueError
            return finite
        def simplify_false(node,guard):
            if signature(node)==signature(guard):return ast.Constant(False)
            if isinstance(node,ast.UnaryOp) and isinstance(node.op,ast.Not):
                sub=simplify_false(node.operand,guard)
                if isinstance(sub,ast.Constant) and type(sub.value) is bool:return ast.Constant(not sub.value)
                return ast.UnaryOp(op=node.op,operand=sub)
            if isinstance(node,ast.BoolOp):
                values=[]
                for child in node.values:
                    sub=simplify_false(child,guard)
                    if isinstance(sub,ast.Constant) and type(sub.value) is bool:
                        if isinstance(node.op,ast.And) and not sub.value or isinstance(node.op,ast.Or) and sub.value:return sub
                        continue
                    if isinstance(sub,ast.BoolOp) and type(sub.op) is type(node.op):values.extend(sub.values)
                    else:values.append(sub)
                if not values:return ast.Constant(isinstance(node.op,ast.And))
                if len(values)==1:return values[0]
                return ast.BoolOp(op=node.op,values=values)
            return node
        def bounded_until(conditions):
            if not isinstance(conditions,list) or len(conditions)!=1 or conditions[0].get("condition")!="template":return False
            parsed=parse(conditions[0].get("value_template"))
            choices=parsed.values if isinstance(parsed,ast.BoolOp) and isinstance(parsed.op,ast.Or) else [parsed]
            for clause in choices:
                if isinstance(clause,ast.Compare) and isinstance(clause.left,ast.Attribute) and isinstance(clause.left.value,ast.Name) and clause.left.value.id=="repeat" and clause.left.attr=="index" and len(clause.ops)==1 and isinstance(clause.ops[0],ast.GtE) and isinstance(clause.comparators[0],ast.Constant) and type(clause.comparators[0].value) is int and 1<=clause.comparators[0].value<=20:return True
            return False
        aliases=set()
        def safe_steps(steps,bindings,immutable):
            if not isinstance(steps,list):raise ValueError
            bindings=dict(bindings)
            for step in steps:
                if not isinstance(step,dict):raise ValueError
                if "action" in step or "service" in step:
                    key="action" if "action" in step else "service"
                    if set(step)-{key,"data","target","alias","enabled","continue_on_error","response_variable"} or "response_variable" in step:raise ValueError
                    service=step[key]
                    if isinstance(service,str) and (re.fullmatch(r"notify\.[a-z0-9_]+",service) or service=="system_log.write"):continue
                    if not is_notifications(bindings.get(simple_name(service),())):raise ValueError
                elif "variables" in step:
                    if set(step)-{"variables","alias","enabled"} or not isinstance(step["variables"],dict):raise ValueError
                    for name,expr in step["variables"].items():
                        if name in immutable or name in {"repeat","wait","this","trigger"} or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*",name):raise ValueError
                        choices=bindings.get(simple_name(expr),())
                        if not is_notifications(choices):raise ValueError
                        aliases.add(name);bindings[name]=choices
                elif "repeat" in step:
                    repeat=step["repeat"]
                    if set(step)-{"repeat","alias","enabled"} or not isinstance(repeat,dict):raise ValueError
                    nested=dict(bindings);nested.pop("repeat.item",None)
                    if set(repeat)=={"for_each","sequence"}:
                        choices=bindings.get(simple_name(repeat["for_each"]),())
                        if not is_notifications(choices):raise ValueError
                        nested["repeat.item"]=choices
                    elif set(repeat)=={"until","sequence"}:
                        if not bounded_until(repeat["until"]):raise ValueError
                    elif set(repeat)=={"count","sequence"}:
                        if type(repeat["count"]) is not int or not 1<=repeat["count"]<=20:raise ValueError
                    else:raise ValueError
                    safe_steps(repeat["sequence"],nested,immutable)
                elif "if" in step:
                    if set(step)-{"if","then","else","alias","enabled"}:raise ValueError
                    safe_steps(step.get("then",[]),bindings,immutable);safe_steps(step.get("else",[]),bindings,immutable)
                elif "wait_for_trigger" in step:
                    if set(step)-{"wait_for_trigger","timeout","continue_on_timeout","alias","enabled"}:raise ValueError
                    timeout=step.get("timeout")
                    if not isinstance(timeout,dict) or set(timeout)!={"seconds"} or type(timeout["seconds"]) is not int or not 1<=timeout["seconds"]<=60:raise ValueError
                    if not isinstance(step["wait_for_trigger"],list) or not step["wait_for_trigger"] or any(not isinstance(tr,dict) or tr.get("trigger")!="event" or not isinstance(tr.get("event_type"),str) for tr in step["wait_for_trigger"]):raise ValueError
                else:raise ValueError
        try:
            candidates=[]
            for change in changes:
                path=change["path"]
                if not path.endswith("/if/0/value_template"):continue
                old=parse(change["before"]);new=parse(change["after"])
                if not isinstance(new,ast.BoolOp) or not isinstance(new.op,ast.Or) or len(new.values)!=2 or signature(new.values[0])!=signature(old):continue
                guard=new.values[1]
                finite=guard_values(guard)
                candidates.append((change,path.removesuffix("/if/0/value_template"),guard,finite))
            if len(candidates)!=1:return False
            first,root,guard,finite=candidates[0];node=resolve(after,root)
            if not isinstance(node,dict) or len(node.get("if",[]))!=1 or node["if"][0].get("condition")!="template":return False
            for change in changes:
                if change is first:continue
                if not change["path"].startswith(root+"/then/"):return False
                if signature(simplify_false(parse(change["after"]),guard))!=signature(parse(change["before"])):return False
            safe_steps(node.get("then",[]),finite,frozenset(finite));safe_steps(node.get("else",[]),finite,frozenset(finite))
            # A newly executed branch must not mutate variables later used by
            # unrelated actions. Check all context outside the isolated branch;
            # never rely on arbitrary caller field selectors.
            outside=json.loads(json.dumps(after));parent,key=root.rsplit("/",1);container=resolve(outside,parent)
            marker={"__forge_review_scope__":True}
            if isinstance(container,list):container[int(key)]=marker
            else:container[key]=marker
            outer=json.dumps(outside,ensure_ascii=False)
            if any(re.search(r"(?<![A-Za-z0-9_])"+re.escape(name)+r"(?![A-Za-z0-9_])",outer) for name in aliases|{"wait"}):return False
            # A change in one branch can affect later reachability. Refuse an
            # exemption if unrelated executable actions can have other
            # effects, or the recipient binding is reassigned afterward.
            seen_scope=False
            def outside_steps(rows,loop=None):
                nonlocal seen_scope
                if not isinstance(rows,list):raise ValueError
                for step in rows:
                    if not isinstance(step,dict):raise ValueError
                    if step==marker:seen_scope=True;continue
                    if "action" in step or "service" in step:
                        key="action" if "action" in step else "service"
                        if set(step)-{key,"data","target","alias","enabled","continue_on_error"}:raise ValueError
                        service=step[key]
                        if isinstance(service,str) and (re.fullmatch(r"notify\.[a-z0-9_]+",service) or service=="system_log.write"):continue
                        if loop not in finite or simple_name(service)!="repeat.item" or not isinstance(step.get("data"),dict) or "message" not in step["data"] or "response_variable" in step:raise ValueError
                    elif "variables" in step:
                        if set(step)-{"variables","alias","enabled"} or not isinstance(step["variables"],dict) or seen_scope and set(step["variables"])&set(finite):raise ValueError
                    elif "repeat" in step:
                        repeat=step["repeat"]
                        if set(step)-{"repeat","alias","enabled"} or not isinstance(repeat,dict) or set(repeat)-{"sequence","for_each","count","while","until"}:raise ValueError
                        nested=simple_name(repeat["for_each"]) if "for_each" in repeat else None
                        outside_steps(repeat["sequence"],nested)
                    elif "if" in step:
                        if set(step)-{"if","then","else","alias","enabled"}:raise ValueError
                        outside_steps(step.get("then",[]),loop);outside_steps(step.get("else",[]),loop)
                    elif "choose" in step:
                        if set(step)-{"choose","default","alias","enabled"}:raise ValueError
                        for branch in step["choose"]:
                            if set(branch)-{"conditions","sequence","alias"}:raise ValueError
                            outside_steps(branch["sequence"],loop)
                        outside_steps(step.get("default",[]),loop)
                    elif "sequence" in step:
                        if set(step)-{"sequence","alias","enabled"}:raise ValueError
                        outside_steps(step["sequence"],loop)
                    elif "stop" in step:
                        if set(step)-{"stop","error","alias","enabled","response_variable"}:raise ValueError
                    elif "delay" in step:
                        if set(step)-{"delay","alias","enabled"}:raise ValueError
                    elif "condition" in step:
                        if set(step)-{"condition","value_template","alias","enabled","entity_id","state","attribute","above","below","for","conditions","id"}:raise ValueError
                    elif "wait_for_trigger" in step or "wait_template" in step:
                        if set(step)-{"wait_for_trigger","wait_template","timeout","continue_on_timeout","alias","enabled"}:raise ValueError
                    else:raise ValueError
            # Native script/automation sequences both represent ordered
            # actions; no inference from the UI field selector is needed.
            rows=outside.get("sequence",outside.get("actions",outside.get("action")))
            outside_steps(rows)
            return seen_scope
        except (ValueError,TypeError,KeyError,IndexError,AttributeError,SyntaxError,RecursionError):return False


    def _config_plan(self,domain,p):
        strict(p,{"action"},{"action","config_key","entity_id","config","skip_condition","review_protected_conditions"})
        action=p["action"]
        if action not in ("create","update","delete","run"):fail(422,"Unsupported native configuration action")
        if action=="create" and ("entity_id" in p or "config_key" not in p):fail(422,"Creation requires a unique config_key")
        if ("config" in p)!=(action in ("create","update")):fail(422,"Configuration allowed and required for create/update only")
        if "skip_condition" in p and (action!="run" or domain!="automation" or type(p["skip_condition"]) is not bool):fail(422,"skip_condition only applies to running one automation")
        review=p.get("review_protected_conditions",False)
        if "review_protected_conditions" in p and (type(review) is not bool or not review or action!="update" or domain not in {"script","automation"}):
            fail(422,"Protected condition review is only available for existing scripts or automations")
        condition_changes=[];ordinary_conditions=False
        key,entity=self._config_target(domain,p,allow_missing=action=="create")
        path,revision,parsed=self._config_file(domain)
        before=self._config_get(domain,key)
        if action=="create":
            if before is not None or entity is not None:fail(409,"Configuration key is already in use")
        elif before is None:
            fail(404,"Configuration is not editable through the Home Assistant UI; use the existing YAML workflow")
        if before is not None:
            local=parsed.get(key) if domain=="script" and isinstance(parsed,dict) else next((x for x in (parsed or []) if x.get("id")==key),None) if domain!="script" else None
            if local is None:fail(409,"Native configuration and local file disagree")
        desired=None;desired_blueprint=None;previous_blueprint=None
        if action in ("create","update"):
            desired=p["config"]
            if not isinstance(desired,dict) or not desired or any(not isinstance(k,str) for k in desired) or "id" in desired or len(json.dumps(desired,allow_nan=False).encode())>512*1024:
                fail(422,"Provide the full configuration object without id (up to 512 KiB)")
            # Preserve the same existing YAML action guard; the native API is
            # not a bypass for scripts, shell or dynamic protected calls.
            previous=dict(before or {});previous.pop("id",None)
            desired_guard,desired_blueprint=self._config_protected(domain,desired)
            previous_guard,previous_blueprint=self._config_protected(domain,previous)
            if desired_guard!=previous_guard or desired_guard and desired_blueprint!=previous_blueprint:
                # Presentation metadata is not executable configuration. An
                # existing dynamic or protected action must not freeze names
                # and descriptions. The exact executable content is identical.
                display={"alias","description","icon"} if domain in {"script","automation"} else {"name","icon"}
                same_execution=(self.hash({k:v for k,v in previous.items() if k not in display})==
                                self.hash({k:v for k,v in desired.items() if k not in display}))
                metadata_only=(before is not None and same_execution and desired_blueprint==previous_blueprint and
                    all(isinstance(v,str) or v is None for k,v in desired.items() if k in display))
                if metadata_only:
                    if review:fail(422,"Protected condition review is unnecessary for a metadata-only change")
                else:
                    if not review or not previous_guard or not desired_guard or desired_blueprint is not None or previous_blueprint is not None:
                        fail(403,"Configuration changes protected actions; use local administration (existing condition text can be submitted for explicit protected condition review)")
                    condition_changes=self._conditional_review(previous,desired)
                    ordinary_conditions=self._ordinary_notification_conditions(previous,desired,condition_changes)
            elif review:fail(422,"Protected condition review is unnecessary for this change")
            if domain=="automation" and not (("triggers" in desired or "trigger" in desired) and ("actions" in desired or "action" in desired) or "use_blueprint" in desired):
                fail(422,"Automation requires triggers and actions or a blueprint")
            if domain=="script" and "sequence" not in desired and "use_blueprint" not in desired:fail(422,"Script requires a sequence or blueprint")
            if domain=="scene" and (not isinstance(desired.get("name"),str) or not isinstance(desired.get("entities"),dict) or not desired["entities"]):
                fail(422,"Scene requires a name and explicit entity states")
        if action=="run":
            if entity is None:fail(409,"Configuration has no loaded entity")
            state=self.request("GET","/api/states/"+entity,timeout=10)
            if not isinstance(state,dict) or (state.get("state") in (None,"unavailable") or state.get("state")=="unknown" and domain!="scene"):fail(409,"Configuration entity unavailable")
            guard,previous_blueprint=self._config_protected(domain,before)
            if guard:fail(403,"Running configuration with protected actions requires local administration")
        return {"action":action,"domain":domain,"config_key":key,"entity_id":entity,"before":before,
                "config":desired,"file_revision":revision,"blueprint_hash":desired_blueprint or previous_blueprint,"references":self._config_refs(entity,path,domain,key,parsed) if action=="delete" else [],
                "skip_condition":p.get("skip_condition",False) if action=="run" and domain=="automation" else None,
                **({"protected_condition_changes":condition_changes,"ordinary_notification_conditions":ordinary_conditions} if condition_changes else {})}

    def _config_apply(self,plan):
        domain,key,action=plan["domain"],plan["config_key"],plan["action"]
        path,revision,_=self._config_file(domain)
        if revision!=plan["file_revision"] or self._config_get(domain,key)!=plan["before"]:
            fail(409,"Native configuration changed during preparation")
        if plan.get("blueprint_hash") is not None:
            current_config=plan["config"] if plan["config"] is not None else plan["before"]
            _,version=self._config_protected(domain,current_config)
            if version!=plan["blueprint_hash"]:fail(409,"Referenced blueprint changed during preparation")
        target=plan["entity_id"] or domain+":"+key
        if action=="run":
            service="trigger" if domain=="automation" else "turn_on"
            data={"skip_condition":plan["skip_condition"]} if domain=="automation" else {}
            intent=self.audit(domain+"_run",target,"dispatching",{"configuration_key":key,"skip_condition":plan["skip_condition"]},durable=True)
            try:
                self.ws({"type":"call_service","domain":domain,"service":service,"target":{"entity_id":target},"service_data":data},timeout=30)
            except Exception as exc:
                self.audit(domain+"_run",target,"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc);raise
            event=self.audit(domain+"_run",target,"accepted",{"dispatch_event_id":intent["event_id"],"note":"HA accepted a run request; downstream actions are not verified."},durable=True)
            return {"status":"accepted","verified":False,"audit_event_id":event["event_id"],"entity_id":target,"note":"Read traces to verify the downstream execution; never repeat an unknown run."}
        saved=self.backup(path) if path.exists() else None
        version=None
        if plan["before"] is not None and self.backup_data is not None:
            version=self.backup_data("native_object_versions",domain+"-"+key,{"domain":domain,"key":key,"config":plan["before"],"hash":self.hash(plan["before"])})
        endpoint=self._config_path(domain)+key
        intent=self.audit(domain+"_config_"+action,target,"dispatching",{"plan":plan,"backup":str(saved) if saved else None},durable=True)
        try:
            self.request("DELETE" if action=="delete" else "POST",endpoint,data=plan["config"] if action!="delete" else None,timeout=30)
            current=self._config_get(domain,key)
            expected=plan["config"]
            if expected is not None and domain!="script":expected={"id":key,**expected}
            verified=current==expected
            runtime_entity=None
            for n in range(6):
                try:
                    rows=self._config_registry(domain)
                    matches=[r["entity_id"] for r in rows if r.get("unique_id")==key]
                    if len(matches)==1:runtime_entity=matches[0]
                    if action=="delete" and not matches:break
                    if action!="delete" and runtime_entity:break
                except HTTPException:break
                if n<5:time.sleep(.2)
            event=self.audit(domain+"_config_"+action,target,"verified" if verified else "uncertain",
                {"plan":plan,"backup":str(saved) if saved else None,"dispatch_event_id":intent["event_id"],"runtime_entity":runtime_entity},durable=True)
            return {"status":"ok" if verified else "outcome_unknown","verified":verified,"outcome_unknown":not verified,"audit_event_id":event["event_id"],
                    "config_key":key,"entity_id":runtime_entity,"backup_created":bool(saved),"object_backup_id":Path(version).stem if version else None,
                    "runtime_presence_verified":bool(runtime_entity) if action!="delete" else None,
                    "note":"Configuration readback verifies persistence; runtime reload is managed by Home Assistant."}
        except Exception as exc:
            self.audit(domain+"_config_"+action,target,"uncertain",{"dispatch_event_id":intent["event_id"],"backup":str(saved) if saved else None},error=exc,durable=True)
            raise

    REGISTRY_KEYS={"area":"area_id","floor":"floor_id","label":"label_id","category":"category_id","entity":"entity_id","device":"id"}

    def _registry_rows(self,kind,scope=None):
        command={"type":f"config/{kind}_registry/list"}
        if kind=="category":command["scope"]=scope
        rows=self.ws(command,timeout=20)
        key=self.REGISTRY_KEYS[kind]
        if not isinstance(rows,list) or any(not isinstance(row,dict) or not isinstance(row.get(key),str) for row in rows) or len({row[key] for row in rows})!=len(rows):
            fail(502,"Registry inventory unavailable")
        return rows

    def _registry_plan(self,p):
        strict(p,{"action","kind"},{"action","kind","id","scope","order","config"})
        kind=p["kind"];action=p["action"];scope=p.get("scope")
        if kind not in self.REGISTRY_KEYS or action not in ("create","delete","reorder"):fail(422,"Unsupported registry operation")
        if kind=="category":
            if not isinstance(scope,str) or not re.fullmatch(r"[a-z0-9_]{1,80}",scope):fail(422,"Category scope required")
        elif scope is not None:fail(422,"Scope is only used for categories")
        rows=self._registry_rows(kind,scope);key=self.REGISTRY_KEYS[kind];ident=p.get("id")
        related=[];config=None;order=None;before=None
        if action=="create":
            if kind!="area" or set(p)!={"kind","action","config"}:fail(422,"Use existing registry create operations for other kinds")
            config=p["config"]
            strict(config,{"name"},{"name","aliases","labels","floor_id","icon","picture","temperature_entity_id","humidity_entity_id"})
            name=config["name"]
            if not isinstance(name,str) or not name.strip() or len(name)>255 or any(str(r.get("name","")).casefold()==name.casefold() for r in rows):fail(409,"Area name missing or already exists")
            for field in ("aliases","labels"):
                if field in config and (not isinstance(config[field],list) or any(not isinstance(x,str) or not x.strip() for x in config[field]) or len(set(config[field]))!=len(config[field])):fail(422,"Invalid or duplicate area "+field)
            if "floor_id" in config and config["floor_id"] not in {r["floor_id"] for r in self._registry_rows("floor")}:fail(404,"Unknown floor")
            if "labels" in config and not set(config["labels"])<={r["label_id"] for r in self._registry_rows("label")}:fail(404,"Unknown label")
            for field in ("temperature_entity_id","humidity_entity_id"):
                value=config.get(field)
                if value is not None:
                    if not isinstance(value,str) or not ENTITY_ID.fullmatch(value) or not value.startswith("sensor."):fail(422,"Area climate sensors must be exact sensor IDs")
                    state=self.request("GET","/api/states/"+value,timeout=10)
                    if state.get("attributes",{}).get("device_class")!=field.removesuffix("_entity_id"):fail(409,"Area sensor device class does not match")
            for field in ("icon","picture"):
                value=config.get(field)
                if value is not None and (not isinstance(value,str) or len(value)>512):fail(422,"Invalid area field")
        elif action=="reorder":
            if kind not in ("area","floor") or set(p)!={"kind","action","order"}:fail(422,"Reorder applies only to areas/floors")
            order=p["order"]
            if not isinstance(order,list) or any(not isinstance(x,str) for x in order) or len(set(order))!=len(order) or set(order)!={r[key] for r in rows}:fail(422,"Order must contain each existing registry ID exactly once")
        else:
            if set(p)!=({"kind","action","id","scope"} if kind=="category" else {"kind","action","id"}):fail(422,"Exact registry deletion target required")
            if not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}",ident):fail(422,"Invalid registry target")
            matches=[r for r in rows if r[key]==ident]
            if len(matches)!=1:fail(404,"Registry target not found")
            before=matches[0]
            if kind=="entity":
                try:state=self.request("GET","/api/states/"+ident,timeout=10)
                except HTTPException as exc:
                    if exc.status_code!=404:raise
                else:
                    if state.get("state") not in ("unavailable","unknown",None):fail(409,"Entity is still active; disable or remove its source integration first")
                related=self._config_refs(ident,self.root/"__nonexistent__")
            if kind in ("area","floor","label","category","device"):
                children=("area",) if kind=="floor" else ("entity","device","area") if kind=="label" else ("entity","device") if kind=="area" else ("entity",)
                for child in children:
                    for row in self._registry_rows(child):
                        matched=(row.get("floor_id")==ident if kind=="floor" else ident in (row.get("labels") or []) if kind=="label"
                            else row.get("area_id")==ident if kind=="area" else row.get("device_id")==ident if kind=="device"
                            else (row.get("categories") or {}).get(scope)==ident)
                        if matched:related.append(child+":"+row[self.REGISTRY_KEYS[child]])
            if kind=="device":
                # Device removal calls the owning integration, unlike simple
                # registry deletion. Always surface related entities and check
                # that its actual loaded config entry offers the removal API.
                config_id=before.get("config_entry_id")
                if not isinstance(config_id,str):
                    ids=before.get("config_entries")
                    if not isinstance(ids,list) or len(ids)!=1:fail(409,"Device owning integration is not uniquely identified")
                    config_id=ids[0]
                entries=self.ws({"type":"config_entries/get"},timeout=15)
                owners=[x for x in entries if isinstance(x,dict) and x.get("entry_id")==config_id] if isinstance(entries,list) else []
                if len(owners)!=1 or owners[0].get("supports_remove_device") is not True:fail(409,"Home Assistant integration does not support device removal")
        return {"action":action,"kind":kind,"id":ident,"scope":scope,"order":order,"config":config,"before":before,
                "collection_revision":self.hash(rows),"related":sorted(set(related))}

    def _registry_apply(self,plan):
        kind=plan["kind"];action=plan["action"];scope=plan["scope"];ident=plan["id"]
        rows=self._registry_rows(kind,scope);key=self.REGISTRY_KEYS[kind]
        if self.hash(rows)!=plan["collection_revision"]:fail(409,"Registry changed during preparation")
        if self.backup_data is None:fail(503,"Registry backup unavailable")
        saved=self.backup_data(kind+"_registry",ident or action,rows)
        command={"type":f"config/{kind}_registry/"+("remove" if action=="delete" and kind in ("entity","device") else action)}
        if kind=="category":command["scope"]=scope
        if action=="create":command.update(plan["config"])
        elif action=="reorder":command[kind+"_ids"]=plan["order"]
        else:command["device_id" if kind=="device" else key]=ident
        target=ident or kind
        intent=self.audit("registry_"+action,target,"dispatching",{"plan":plan,"backup":str(saved)},durable=True)
        try:
            result=self.ws(command,timeout=45)
            after=self._registry_rows(kind,scope)
            if action=="create":
                ident=result.get(key) if isinstance(result,dict) else None
                matches=[x for x in after if x[key]==ident]
                verified=(isinstance(ident,str) and ident not in {r[key] for r in rows} and len(matches)==1 and
                    all((sorted(matches[0].get(k) or [])==sorted(v) if k in ("aliases","labels") else matches[0].get(k)==v) for k,v in plan["config"].items()))
            elif action=="reorder":verified=[x[key] for x in after]==plan["order"]
            else:verified=not any(x[key]==ident for x in after)
            event=self.audit("registry_"+action,target,"verified" if verified else "uncertain",{"plan":plan,"backup":str(saved),"dispatch_event_id":intent["event_id"],"id":ident},durable=True)
            return {"status":"ok" if verified else "outcome_unknown","verified":verified,"outcome_unknown":not verified,"audit_event_id":event["event_id"],"id":ident,"related":plan["related"]}
        except Exception as exc:
            self.audit("registry_"+action,target,"uncertain",{"dispatch_event_id":intent["event_id"],"backup":str(saved)},error=exc,durable=True)
            raise

    def _subentry_rows(self,entry_id):
        if not isinstance(entry_id,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",entry_id):
            fail(422,"Exact parent Config Entry ID required")
        entries=self.ws({"type":"config_entries/get"},timeout=15)
        if not isinstance(entries,list):fail(502,"Config Entry inventory unavailable")
        found=[x for x in entries if isinstance(x,dict) and x.get("entry_id")==entry_id]
        if len(found)!=1:fail(404,"Parent Config Entry not found")
        entry=found[0]
        if entry.get("domain") in {"ha_mcp_forge","ha_gpt_runtime"}:fail(403,"Forge configuration cannot be administered through MCP")
        rows=self.ws({"type":"config_entries/subentries/list","entry_id":entry_id},timeout=15)
        fields=("subentry_id","subentry_type","title")
        if not isinstance(rows,list) or any(not isinstance(row,dict) or any(not isinstance(row.get(k),str) for k in fields) for row in rows) or len({row["subentry_id"] for row in rows})!=len(rows):
            fail(502,"Config subentry inventory unavailable")
        # No integration credentials, configuration data or unique IDs.
        parent={k:entry.get(k) for k in ("entry_id","domain","title")}
        return parent,sorted(({k:r[k] for k in fields} for r in rows),key=lambda r:r["subentry_id"])

    def _subentry_plan(self,p):
        strict(p,{"entry_id","subentry_id","title"},{"entry_id","subentry_id","title"})
        ident,title=p["subentry_id"],p["title"]
        if not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",ident):fail(422,"Exact Config Subentry ID required")
        if not isinstance(title,str) or not title.strip() or len(title)>255 or any(ord(c)<32 for c in title):fail(422,"Invalid Config Subentry title")
        parent,rows=self._subentry_rows(p["entry_id"])
        found=[r for r in rows if r["subentry_id"]==ident]
        if len(found)!=1:fail(404,"Config Subentry not found in parent entry")
        return {"parent":parent,"before":found[0],"after":{**found[0],"title":title},"collection_revision":self.hash(rows)}

    def _subentry_apply(self,plan):
        parent,before,after=plan["parent"],plan["before"],plan["after"]
        entry_id,ident=parent["entry_id"],before["subentry_id"]
        current,rows=self._subentry_rows(entry_id)
        if current!=parent or self.hash(rows)!=plan["collection_revision"]:fail(409,"Config Subentries changed; preview again")
        if before==after:return {"status":"ok","verified":True,"unchanged":True,"subentry":before}
        if self.backup_data is None:fail(503,"Config Subentry metadata backup unavailable")
        saved=self.backup_data("config_subentry_title",ident,{"parent":parent,"subentry":before})
        intent=self.audit("config_subentry_rename",ident,"dispatching",{"entry_id":entry_id,"before":before,"after":after,"backup":str(saved)},durable=True)
        try:
            self.ws({"type":"config_entries/subentries/update","entry_id":entry_id,"subentry_id":ident,"title":after["title"]},timeout=30)
            current,new_rows=self._subentry_rows(entry_id)
            expected=[after if row["subentry_id"]==ident else row for row in rows]
            verified=current==parent and new_rows==expected
            event=self.audit("config_subentry_rename",ident,"verified" if verified else "uncertain",{"entry_id":entry_id,"dispatch_event_id":intent["event_id"]},durable=True)
            return {"status":"ok" if verified else "outcome_unknown","verified":verified,"outcome_unknown":not verified,"subentry":after if verified else None,"audit_event_id":event["event_id"]}
        except Exception as exc:
            self.audit("config_subentry_rename",ident,"uncertain",{"entry_id":entry_id,"dispatch_event_id":intent["event_id"]},error=exc,durable=True)
            raise

    PIPELINE_REQUIRED={"name","language","conversation_engine","conversation_language","stt_engine","stt_language",
                       "tts_engine","tts_language","tts_voice","wake_word_entity","wake_word_id"}
    PIPELINE_EXTRA={"prefer_local_intents","acknowledge_media_id"}
    PIPELINE_PREFIX="assist_pipeline/pipeline/"

    def _assist_list(self):
        data=self.ws({"type":self.PIPELINE_PREFIX+"list"},timeout=15)
        if not isinstance(data,dict) or not isinstance(data.get("pipelines"),list) or not isinstance(data.get("preferred_pipeline"),str):
            fail(502,"Assist pipeline inventory unavailable")
        rows=data["pipelines"]
        if any(not isinstance(x,dict) or not isinstance(x.get("id"),str) for x in rows) or len({x["id"] for x in rows})!=len(rows):
            fail(502,"Invalid Assist pipeline inventory")
        return {"pipelines":rows,"preferred_pipeline":data["preferred_pipeline"]}

    def _assist_plan(self,p):
        strict(p,{"action"},{"action","pipeline_id","base_pipeline_id","changes","text","conversation_id"})
        action=p["action"];data=self._assist_list();rows=data["pipelines"];preferred=data["preferred_pipeline"]
        if action not in ("create","update","set_preferred","delete","process"):fail(422,"Unsupported Assist action")
        pipeline_id=p.get("base_pipeline_id",preferred) if action=="create" else p.get("pipeline_id",preferred if action=="process" else None)
        if not isinstance(pipeline_id,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}",pipeline_id):fail(422,"Exact Assist pipeline ID required")
        found=[x for x in rows if x["id"]==pipeline_id]
        if len(found)!=1:fail(404,"Assist pipeline not found")
        before=found[0];desired=None;text=None;conversation_id=None
        if action in ("create","update"):
            if set(p)-({"action","base_pipeline_id","changes"} if action=="create" else {"action","pipeline_id","changes"}):fail(422,"Unexpected Assist property")
            changes=p.get("changes")
            if not isinstance(changes,dict) or not changes or set(changes)-(self.PIPELINE_REQUIRED|self.PIPELINE_EXTRA):fail(422,"Invalid Assist pipeline settings")
            if action=="create" and "name" not in changes:fail(422,"Name for new pipeline required")
            desired={**{k:v for k,v in before.items() if k in self.PIPELINE_REQUIRED|self.PIPELINE_EXTRA},**changes}
            if not self.PIPELINE_REQUIRED<=desired.keys():fail(409,"Assist pipeline schema incomplete")
            for key,value in desired.items():
                if key=="prefer_local_intents":
                    if type(value) is not bool:fail(422,"Invalid prefer-local-intents option")
                    continue
                required=key in {"name","language","conversation_engine","conversation_language","acknowledge_media_id"}
                if value is None and not required:continue
                if not isinstance(value,str) or len(value)>512 or required and not value.strip():fail(422,"Invalid Assist field: "+key)
            if action=="create" and any(x.get("name")==desired["name"] for x in rows):fail(409,"Assist pipeline name already exists")
            if action=="update" and pipeline_id.startswith("conversation."):fail(409,"Generated conversation pipeline is not editable")
        elif action=="process":
            if set(p)-{"action","pipeline_id","text","conversation_id"}:fail(422,"Unexpected Assist process field")
            text=p.get("text");conversation_id=p.get("conversation_id")
            if not isinstance(text,str) or not text.strip() or len(text)>2000:fail(422,"Assist text required (maximum 2000 characters)")
            if conversation_id is not None and (not isinstance(conversation_id,str) or len(conversation_id)>512):fail(422,"Invalid conversation ID")
            if not isinstance(before.get("conversation_engine"),str) or not before["conversation_engine"]:fail(409,"Assist conversation agent unavailable")
        else:
            if set(p)!={"action","pipeline_id"}:fail(422,"Exact pipeline target required")
            if pipeline_id.startswith("conversation."):fail(409,"Generated conversation pipeline is not a stored pipeline")
            if action=="delete" and pipeline_id==preferred:fail(409,"Select another preferred pipeline before deletion")
        return {"action":action,"pipeline_id":pipeline_id,"before":before,"desired":desired,"preferred":preferred,
                "collection_revision":self.hash(data),"text":text,"conversation_id":conversation_id}

    def _assist_apply(self,plan):
        data=self._assist_list()
        if self.hash(data)!=plan["collection_revision"]:fail(409,"Assist pipelines changed during preparation")
        action=plan["action"];ident=plan["pipeline_id"]
        saved=None
        if action!="process":
            if self.backup_data is None:fail(503,"Assist configuration backup unavailable")
            saved=self.backup_data("assist_pipeline",ident,data)
        if action=="process":
            command={"type":"conversation/process","text":plan["text"],"agent_id":plan["before"]["conversation_engine"],
                     "language":plan["before"]["conversation_language"]}
            if plan["conversation_id"]:command["conversation_id"]=plan["conversation_id"]
        else:
            command={"type":self.PIPELINE_PREFIX+action}
            if action!="create":command["pipeline_id"]=ident
            if plan["desired"] is not None:command.update(plan["desired"])
        intent=self.audit("assist_"+action,ident,"dispatching",{"plan":plan,"backup":str(saved) if saved else None},durable=True)
        try:
            result=self.ws(command,timeout=60)
            if action=="process":
                event=self.audit("assist_process",ident,"accepted",{"dispatch_event_id":intent["event_id"],"result":self.redact(result)},durable=True)
                return {"status":"accepted","verified":False,"audit_event_id":event["event_id"],"result":self.redact(result),"note":"The selected conversation agent processed the text; inspect its response and actual resulting state."}
            after=self._assist_list()
            if action=="create":ident=result.get("id") if isinstance(result,dict) else None
            matches=[x for x in after["pipelines"] if x["id"]==ident]
            if action in ("create","update"):
                verified=(len(matches)==1 and (action!="create" or ident not in {x["id"] for x in data["pipelines"]}) and all(matches[0].get(k)==v for k,v in plan["desired"].items()))
            elif action=="set_preferred":verified=after["preferred_pipeline"]==ident
            else:verified=not matches
            event=self.audit("assist_"+action,ident or "unknown","verified" if verified else "uncertain",{"plan":plan,"backup":str(saved),"dispatch_event_id":intent["event_id"]},durable=True)
            return {"status":"ok" if verified else "outcome_unknown","verified":verified,"outcome_unknown":not verified,"audit_event_id":event["event_id"],"pipeline_id":ident}
        except Exception as exc:
            self.audit("assist_"+action,ident,"uncertain",{"backup":str(saved) if saved else None,"dispatch_event_id":intent["event_id"]},error=exc,durable=True)
            raise

    # Do not let a general event API impersonate a Core state change, a
    # device/user input or an authentication/lifecycle event. Explicitly
    # configured custom automation events are discovered through their triggers.
    RESERVED_EVENT={"state_changed","state_reported","call_service","service_registered","service_removed",
                    "core_config_updated","time_changed","component_loaded","automation_triggered","script_started",
                    "mobile_app_notification_action","persistent_notification_updated","tag_scanned","logbook_entry",
                    "homeassistant_start","homeassistant_started","homeassistant_stop","homeassistant_close"}
    RESERVED_EVENT_PREFIX=("homeassistant_","automation_","script_","config_","entity_registry_","device_registry_",
                           "area_registry_","floor_registry_","label_registry_","category_registry_","auth_","supervisor_","hassio_",
                           "zha_","zwave_","matter_","mqtt_","mobile_app_","esphome_","deconz_","bluetooth_","system_","recorder_")

    def _custom_event_plan(self,p):
        strict(p,{"event_type"},{"event_type","data"})
        event=p["event_type"];data=p.get("data",{})
        if not isinstance(event,str) or not re.fullmatch(r"[a-z][a-z0-9_]{2,127}",event) or event in self.RESERVED_EVENT or event.startswith(self.RESERVED_EVENT_PREFIX):
            fail(403,"Only explicitly configured custom automation events may be sent")
        if not isinstance(data,dict) or len(json.dumps(data,allow_nan=False).encode())>16384:fail(422,"Event data must be an object up to 16 KiB")
        entries,failures=self.inventory()
        if failures:fail(409,"Custom event configuration inventory unavailable")
        found=[]
        # Look at exact event triggers in YAML mappings, including packages.
        # This is not a generic event-bus proxy or a wildcard permission.
        from yaml.nodes import MappingNode,SequenceNode,ScalarNode
        for relative,file,size in entries:
            if size>2*1024*1024 or relative.startswith("blueprints/"):continue
            try:
                raw=file.read_text(encoding="utf-8")
                if event not in raw:continue
                node=yaml.compose(raw,Loader=yaml.SafeLoader)
            except (OSError,ValueError,yaml.YAMLError):continue
            seen=0
            def walk(node,depth=0,ancestors=()):
                nonlocal seen
                seen+=1
                if node is None or depth>64 or seen>100000 or id(node) in ancestors:return False
                anc=(*ancestors,id(node))
                if isinstance(node,MappingNode):
                    fields={k.value:v for k,v in node.value if isinstance(k,ScalarNode)}
                    trigger=fields.get("trigger",fields.get("platform"))
                    kinds=fields.get("event_type")
                    if isinstance(trigger,ScalarNode) and trigger.value=="event":
                        names=[kinds.value] if isinstance(kinds,ScalarNode) else [x.value for x in kinds.value if isinstance(x,ScalarNode)] if isinstance(kinds,SequenceNode) else []
                        if event in names:return True
                    return any(walk(v,depth+1,anc) for _,v in node.value)
                if isinstance(node,SequenceNode):return any(walk(v,depth+1,anc) for v in node.value)
                return False
            if walk(node):found.append({"path":relative,"hash":self.hash(raw)})
        if not found:fail(409,"No exact custom event trigger was found in readable HA configuration")
        return {"event_type":event,"data":data,"source_triggers":sorted(found,key=lambda x:x["path"])}

    def _custom_event_apply(self,plan):
        intent=self.audit("custom_event_fire",plan["event_type"],"dispatching",{"plan":plan},durable=True)
        try:
            self.request("POST","/api/events/"+plan["event_type"],data=plan["data"],timeout=20)
        except Exception as exc:
            self.audit("custom_event_fire",plan["event_type"],"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True)
            raise
        event=self.audit("custom_event_fire",plan["event_type"],"accepted",{"dispatch_event_id":intent["event_id"]},durable=True)
        return {"status":"accepted","verified":False,"audit_event_id":event["event_id"],"note":"HA accepted the custom event; receiver actions are not verified. Read traces if needed."}

    def _calendar_rows(self,entity,window):
        rows=self.request("GET",f"/api/calendars/{entity}",params={"start":window[0],"end":window[1]},timeout=20)
        if not isinstance(rows,list):fail(502,"Calendar inventory unavailable")
        if len(rows)>5000:fail(409,"Choose a smaller calendar time window")
        return [r for r in rows if isinstance(r,dict)]

    def _event_window(self,event):
        start,end=event_time(event["start"]),event_time(event["end"])
        if not isinstance(start,datetime):
            config=self.request("GET","/api/config",timeout=10)
            try:tz=ZoneInfo(config["time_zone"])
            except (TypeError,KeyError,ValueError):fail(409,"HA timezone unavailable")
            start=datetime.combine(start,datetime.min.time(),tz);end=datetime.combine(end,datetime.min.time(),tz)
        return [(start-timedelta(minutes=1)).isoformat(),(end+timedelta(minutes=1)).isoformat()]

    def _calendar_plan(self,p):
        strict(p,{"action","entity_id"},{"action","entity_id","event","uid","window_start","window_end"})
        action=p["action"];entity=p["entity_id"]
        if action not in ("create","update","delete") or not isinstance(entity,str) or not re.fullmatch(r"calendar\.[a-z0-9_]{1,127}",entity):fail(422,"Exact calendar entity and action required")
        state=self.request("GET",f"/api/states/{entity}",timeout=10)
        features=state.get("attributes",{}).get("supported_features",0) if isinstance(state,dict) else 0
        if type(features) is not int or not features&{"create":1,"delete":2,"update":4}[action]:fail(409,"This calendar does not support the requested change")
        before=None;uid=None;old_window=None
        if action!="create":
            uid=p.get("uid")
            if not isinstance(uid,str) or not uid or len(uid)>512:fail(422,"Exact event UID required")
            start,end=iso_datetime(p.get("window_start")),iso_datetime(p.get("window_end"))
            if not start<end or end-start>timedelta(days=31):fail(422,"Calendar lookup interval must be at most 31 days")
            old_window=[start.isoformat(),end.isoformat()]
            matches=[r for r in self._calendar_rows(entity,old_window) if r.get("uid")==uid]
            if len(matches)!=1:fail(409,"Calendar event absent or ambiguous in supplied interval")
            row=matches[0]
            if row.get("recurrence_id") or row.get("rrule"):fail(409,"Recurring event edits need an occurrence-specific workflow")
            before=calendar_read_event(row)
            if before is None:fail(409,"Calendar event cannot be normalized")
        elif set(p)-{"action","entity_id","event"}:fail(422,"Creation accepts only a calendar and event")
        if action=="delete":
            if "event" in p:fail(422,"Deletion does not accept replacement content")
            event=None;new_window=None;matching=[]
        else:
            payload_event=p.get("event")
            if not isinstance(payload_event,dict):fail(422,"Event content required")
            event=event_content({**(before or {}),**payload_event})
            new_window=self._event_window(event)
            matching=sorted(str(r.get("uid") or "") for r in self._calendar_rows(entity,new_window) if event_same(calendar_read_event(r),event))
        return {"action":action,"entity_id":entity,"uid":uid,"before":before,"event":event,"old_window":old_window,"new_window":new_window,"matching_before":matching}

    def _calendar_apply(self,plan):
        entity,action=plan["entity_id"],plan["action"]
        cmd={"type":f"calendar/event/{action}","entity_id":entity}
        if action!="create":cmd["uid"]=plan["uid"]
        if plan["event"] is not None:
            event=plan["event"]
            cmd["event"]={**{k:v for k,v in event.items() if k not in {"start","end"}},"dtstart":event["start"],"dtend":event["end"]}
        attempt=self.audit("calendar_"+action,entity,"dispatching",{"plan":plan},durable=True)
        try:
            self.ws(cmd,timeout=30)
        except Exception as exc:
            self.audit("calendar_"+action,entity,"uncertain",{"plan":plan,"dispatch_event_id":attempt["event_id"]},error=exc)
            raise
        # Acknowledgment is not a verified write. Provider readbacks can lag.
        verified=False;new_uid=None
        for n in range(3):
            try:
                if action=="delete":
                    verified=not any(r.get("uid")==plan["uid"] for r in self._calendar_rows(entity,plan["old_window"]))
                elif action=="update":
                    verified=any(r.get("uid")==plan["uid"] and event_same(calendar_read_event(r),plan["event"]) for r in self._calendar_rows(entity,plan["new_window"]))
                else:
                    matches=[r.get("uid") for r in self._calendar_rows(entity,plan["new_window"]) if event_same(calendar_read_event(r),plan["event"]) and isinstance(r.get("uid"),str) and r["uid"] and r["uid"] not in plan["matching_before"]]
                    if len(matches)==1:verified=True;new_uid=matches[0]
            except HTTPException:verified=False
            if verified:break
            if n<2:time.sleep(.35)
        event=self.audit("calendar_"+action,entity,"verified" if verified else "uncertain",{"plan":plan,"uid":new_uid or plan["uid"],"dispatch_event_id":attempt["event_id"]},durable=True)
        return {"status":"ok" if verified else "outcome_unknown","verified":verified,"uid":new_uid or plan["uid"],"audit_event_id":event["event_id"],"outcome_unknown":not verified,"note":None if verified else "HA accepted the action but readback did not confirm it. Do not retry with a new operation ID."}

    def _blueprint_path(self,domain,path):
        if domain not in ("automation","script","template") or not isinstance(path,str) or len(path)>240 or not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.yaml",path) or any(x.startswith(".") for x in path.split("/")):
            fail(422,"Invalid blueprint domain or relative YAML path")
        relative=Path("blueprints")/domain/path
        candidate=self.root/relative
        for part in (candidate,*candidate.parents):
            if part==self.root:break
            if part.is_symlink():fail(403,"Blueprint symlinks are not supported")
        if not candidate.resolve().is_relative_to(self.root.resolve()):fail(403,"Blueprint path outside config")
        return candidate

    def _read_blueprint(self,path):
        if not path.exists():return None
        if not path.is_file() or path.stat().st_size>256*1024:fail(409,"Blueprint file unavailable or larger than 256 KiB")
        try:return path.read_text(encoding="utf-8")
        except (OSError,UnicodeError):fail(409,"Blueprint file is not readable")

    def _blueprint_yaml(self,text,domain,previous=None):
        if not isinstance(text,str) or not text or len(text.encode())>256*1024:fail(422,"Blueprint YAML required (up to 256 KiB)")
        from yaml.nodes import MappingNode,ScalarNode,SequenceNode
        try:root=yaml.compose(text,Loader=yaml.SafeLoader)
        except yaml.YAMLError:fail(422,"Invalid blueprint YAML")
        if not isinstance(root,MappingNode):fail(422,"Blueprint YAML must be a mapping")
        metadata=next((v for k,v in root.value if isinstance(k,ScalarNode) and k.value=="blueprint"),None)
        if not isinstance(metadata,MappingNode):fail(422,"Blueprint metadata is required")
        # Reject custom tags except literal !input, even if they would
        # otherwise be accepted by HA's include/secret resolution.
        visits=0
        def tags(node,parents=()):
            nonlocal visits
            visits+=1
            if visits>100000 or id(node) in parents or len(parents)>80:fail(422,"Invalid YAML aliases or nesting")
            if not node.tag.startswith("tag:yaml.org,2002:") and node.tag!="!input":fail(422,"Only literal !input is supported as a custom YAML tag")
            parents=(*parents,id(node))
            if isinstance(node,MappingNode):
                for k,v in node.value:tags(k,parents);tags(v,parents)
            elif isinstance(node,SequenceNode):
                for child in node.value:tags(child,parents)
        tags(root)
        fields={k.value:v.value for k,v in metadata.value if isinstance(k,ScalarNode) and isinstance(v,ScalarNode)}
        if fields.get("domain")!=domain or not fields.get("name"):fail(422,"Blueprint domain and name must match")
        blocked=self.protected(text,allow_blueprint_inputs=True)
        if blocked-(self.protected(previous,allow_blueprint_inputs=True) if previous is not None else self.protected("")):fail(403,"Blueprint adds or changes protected actions")
        return fields["name"]

    def _references(self,path,name):
        entries,failures=self.inventory()
        if failures:fail(409,"Blueprint reference scan is incomplete")
        refs=[]
        for relative,file,size in entries:
            if file==path or relative.startswith("blueprints/"):continue
            if size>2*1024*1024:fail(409,"Blueprint reference scan contains an oversized file")
            count,_=self.scan(file,name)
            if count:refs.append(relative)
        return sorted(set(refs))

    def _blueprint_import(self,p):
        strict(p,{"url"},{"url"})
        url=p["url"]
        # Only HA's documented GitHub file and first-post forum URL forms;
        # no arbitrary host, userinfo, escapes, query string or redirect API.
        patterns=(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/blob/[A-Za-z0-9_./-]+\.yaml",
                  r"https://raw\.githubusercontent\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\.yaml",
                  r"https://community\.home-assistant\.io/t/[a-z0-9-]+/[0-9]+")
        if not isinstance(url,str) or len(url)>512 or not any(re.fullmatch(pattern,url) for pattern in patterns) or any(x in (".","..","") for x in url.split("/",3)[-1].split("/")):
            fail(422,"Provide a canonical GitHub YAML file or Home Assistant Community first-post URL")
        # Fetch the public source directly with no credentials, proxies or
        # redirects. Inspect YAML tags before ever handing source to HA's
        # parser (which can support local !include and !secret).
        import httpx
        from html.parser import HTMLParser
        pieces=url.split("/")
        forum=pieces[2]=="community.home-assistant.io"
        if forum:
            fetch_url=url+".json";name="community/"+pieces[-2]+"-"+pieces[-1]+".yaml"
        else:
            fetch_url=url if pieces[2]=="raw.githubusercontent.com" else "https://raw.githubusercontent.com/"+"/".join(pieces[3:5]+pieces[6:])
            name="/".join(pieces[3:5]+[pieces[-1]])
        deadline=time.monotonic()+15;raw=bytearray()
        try:
            with httpx.Client(timeout=5,trust_env=False,follow_redirects=False) as client:
                with client.stream("GET",fetch_url,headers={"Accept":"application/json" if forum else "text/plain","Accept-Encoding":"identity"}) as response:
                    if response.status_code!=200:fail(502,"Blueprint source did not return HTTP 200")
                    if response.headers.get("Content-Encoding","identity").casefold() not in ("","identity"):fail(502,"Compressed blueprint source not accepted")
                    for chunk in response.iter_raw(16384):
                        raw.extend(chunk)
                        if len(raw)>1024*1024 or time.monotonic()>deadline:fail(413,"Blueprint source exceeded download limits")
        except (httpx.HTTPError,httpx.StreamError):fail(502,"Public blueprint source unavailable")
        try:
            if forum:
                post=json.loads(raw)["post_stream"]["posts"][0]["cooked"]
                if not isinstance(post,str):raise ValueError
                class CodeBlocks(HTMLParser):
                    def __init__(self):super().__init__(convert_charrefs=True);self.current=None;self.blocks=[]
                    def handle_starttag(self,tag,attrs):
                        if tag=="code" and any(x in ("lang-auto","lang-yaml") for x in dict(attrs).get("class","").split()):self.current=[]
                    def handle_data(self,data):
                        if self.current is not None:self.current.append(data)
                    def handle_endtag(self,tag):
                        if tag=="code" and self.current is not None:self.blocks.append("".join(self.current));self.current=None
                parser=CodeBlocks();parser.feed(post);candidates=parser.blocks[:50]
            else:candidates=[raw.decode("utf-8")]
        except (ValueError,TypeError,KeyError,IndexError,UnicodeError):fail(422,"Blueprint source could not be decoded")
        text=None;domain=None
        from yaml.nodes import MappingNode,ScalarNode
        for candidate in candidates:
            if len(candidate.encode())>256*1024:continue
            try:doc=yaml.compose(candidate,Loader=yaml.SafeLoader)
            except (yaml.YAMLError,RecursionError):continue
            if not isinstance(doc,MappingNode):continue
            meta=next((v for k,v in doc.value if isinstance(k,ScalarNode) and k.value=="blueprint"),None)
            if not isinstance(meta,MappingNode):continue
            domain=next((v.value for k,v in meta.value if isinstance(k,ScalarNode) and k.value=="domain" and isinstance(v,ScalarNode)),None)
            text=candidate;break
        if text is None or domain not in ("automation","script","template"):fail(422,"No supported blueprint found in source")
        path=self._blueprint_path(domain,name);previous=self._read_blueprint(path)
        label=self._blueprint_yaml(text,domain,previous)
        return {"domain":domain,"path":name,"name":label,"yaml":text,"yaml_hash":self.hash(text),"exists":previous is not None,"source_url":url,"note":"Preview only. Review this source, then use an ordinary blueprint create/update plan with the exact YAML. No file was written."}

    def _blueprint_render(self,p):
        strict(p,{"domain","path","input"},{"domain","path","input"})
        domain=p["domain"];path=self._blueprint_path(domain,p["path"]);before=self._read_blueprint(path)
        if before is None:fail(404,"Blueprint not found")
        self._blueprint_yaml(before,domain,before)
        inputs=p["input"]
        if not isinstance(inputs,dict) or len(json.dumps(inputs,allow_nan=False).encode())>128*1024:fail(422,"Blueprint inputs must be a bounded object")
        value=self.ws({"type":"blueprint/substitute","domain":domain,"path":p["path"],"input":inputs},timeout=20)
        if self._read_blueprint(path)!=before:fail(409,"Blueprint changed during rendering")
        cfg=value.get("substituted_config") if isinstance(value,dict) else None
        if not isinstance(cfg,dict):fail(502,"Blueprint substitution unavailable")
        # Rendering never executes a configuration. Project whether it contains
        # operations requiring the existing local YAML administration policy.
        protected=bool(self.protected(yaml.safe_dump(cfg)))
        return {"domain":domain,"path":p["path"],"config":cfg,"blueprint_hash":self.hash(before),"contains_protected_actions":protected,"note":"Rendered only; no automation, script or template created or run."}

    def _blueprint_plan(self,p):
        strict(p,{"action","domain","path"},{"action","domain","path","yaml"})
        action=p["action"];domain=p["domain"];name=p["path"]
        if action not in ("create","update","delete"):fail(422,"Unsupported blueprint action")
        path=self._blueprint_path(domain,name);previous=self._read_blueprint(path)
        inventory=self.ws({"type":"blueprint/list","domain":domain},timeout=20)
        if not isinstance(inventory,dict):fail(502,"Blueprint inventory unavailable")
        exists=name in inventory
        if exists!=(previous is not None):fail(409,"Blueprint inventory and readable files disagree")
        if (action=="create" and exists) or (action!="create" and not exists):fail(409,"Blueprint existence does not match action")
        references=self._references(path,name) if action!="create" else []
        if action=="delete" and references:fail(409,"Blueprint is referenced; migrate its consumers before deleting")
        if action=="delete":
            if "yaml" in p:fail(422,"Deletion does not accept YAML")
            label=inventory[name].get("metadata",{}).get("name") if isinstance(inventory[name],dict) else None
        else:label=self._blueprint_yaml(p.get("yaml"),domain,previous)
        return {"action":action,"domain":domain,"path":name,"name":label,"before_hash":self.hash(previous) if exists else None,"yaml_hash":self.hash(p["yaml"]) if "yaml" in p else None,"references":references,"ha_may_reload_consumers":action=="update"}

    @staticmethod
    def _yaml_signature(text):
        if text is None:return None
        from yaml.nodes import MappingNode,SequenceNode
        visits=0
        def canonical(node,depth=0):
            nonlocal visits
            visits+=1
            if depth>80 or visits>100000:fail(422,"Unsupported YAML nesting or aliases")
            if isinstance(node,MappingNode):return (node.tag,sorted((canonical(k,depth+1),canonical(v,depth+1)) for k,v in node.value))
            if isinstance(node,SequenceNode):return (node.tag,[canonical(v,depth+1) for v in node.value])
            return (node.tag,node.value)
        root=yaml.compose(text,Loader=yaml.SafeLoader)
        # HA <=2026.10 saves schema-normalized metadata and inserts an empty
        # input mapping. Newer HA preserves source. Empty input and omitted
        # input have identical documented semantics; no other normalization.
        if isinstance(root,MappingNode):
            def selectors(inputs):
                if not isinstance(inputs,MappingNode):return
                for _name,definition in inputs.value:
                    if not isinstance(definition,MappingNode):continue
                    for field,value in definition.value:
                        if getattr(field,"value",None)=="input":selectors(value)
                        if getattr(field,"value",None)=="selector" and isinstance(value,MappingNode):
                            for kind,settings in value.value:
                                if getattr(kind,"value",None) in {"entity","device","area","floor","label"} and isinstance(settings,MappingNode):
                                    # Legacy HA serializes the standard false
                                    # defaults of its multi-selection controls.
                                    settings.value=[(key,val) for key,val in settings.value if not (getattr(key,"value",None) in {"multiple","reorder"} and getattr(val,"tag",None)=="tag:yaml.org,2002:bool" and str(val.value).casefold() in {"false","no","off"})]
            for k,v in root.value:
                if getattr(k,"value",None)=="blueprint" and isinstance(v,MappingNode):
                    for key,value in v.value:
                        if getattr(key,"value",None)=="input":selectors(value)
                    v.value=[(key,value) for key,value in v.value if not (getattr(key,"value",None)=="input" and isinstance(value,MappingNode) and not value.value)]
        return canonical(root)

    def _blueprint_apply(self,plan,p):
        path=self._blueprint_path(plan["domain"],plan["path"]);previous=self._read_blueprint(path)
        if (self.hash(previous) if previous is not None else None)!=plan["before_hash"]:fail(409,"Blueprint changed during preparation")
        config_before=self.check()
        if not isinstance(config_before,dict) or config_before.get("result")!="valid":fail(409,"HA configuration must pass validation before a blueprint change")
        saved=self.backup(path) if previous is not None else None
        action=plan["action"];domain=plan["domain"];name=plan["path"]
        cmd={"type":"blueprint/delete" if action=="delete" else "blueprint/save","domain":domain,"path":name}
        if action!="delete":cmd.update(yaml=p["yaml"],allow_override=action=="update")
        intent=self.audit("blueprint_"+action,f"{domain}:{name}","dispatching",{"plan":plan,"backup":str(saved) if saved else None},durable=True)
        try:
            self.ws(cmd,timeout=30)
            inventory=self.ws({"type":"blueprint/list","domain":domain},timeout=20)
            current=self._read_blueprint(path)
            check=self.check()
            if isinstance(inventory,dict) and action=="delete":verified=name not in inventory and current is None
            else:
                verified=isinstance(inventory,dict) and isinstance(inventory.get(name),dict) and isinstance(inventory[name].get("metadata"),dict) and inventory[name]["metadata"].get("name")==plan["name"] and current is not None
                if verified:
                    # HA may normalize whitespace when saving, but the YAML
                    # node structure and tags must describe the exact input.
                    verified=self._yaml_signature(current)==self._yaml_signature(p["yaml"])
            # If HA rejects the resulting configuration and the exact mutation
            # is still present, restore the previous snapshot. Never overwrite
            # a concurrent edit or retry the original action.
            valid=isinstance(check,dict) and check.get("result")=="valid"
            if verified and not valid and isinstance(check,dict) and check.get("result")=="invalid":
                latest=self._read_blueprint(path)
                if latest!=current:fail(409,"Blueprint changed during rollback preparation")
                rollback={"domain":domain,"path":name}
                if previous is None:rollback["type"]="blueprint/delete"
                else:rollback.update(type="blueprint/save",yaml=previous,allow_override=latest is not None)
                self.audit("blueprint_rollback",f"{domain}:{name}","dispatching",{"dispatch_event_id":intent["event_id"]},durable=True)
                self.ws(rollback,timeout=30)
                rollback_ok=self._yaml_signature(self._read_blueprint(path))==self._yaml_signature(previous) and self.check().get("result")=="valid"
                if rollback_ok:
                    undo=self.audit("blueprint_"+action,f"{domain}:{name}","rollback_verified",{"plan":plan,"dispatch_event_id":intent["event_id"]},durable=True)
                    return {"status":"failed","verified":False,"outcome_unknown":False,"rollback_verified":True,"audit_event_id":undo["event_id"],"note":"HA rejected the new configuration; the previous blueprint and valid configuration were restored."}
            verified=bool(verified and valid)
        except Exception as exc:
            self.audit("blueprint_"+action,f"{domain}:{name}","uncertain",{"plan":plan,"backup":str(saved) if saved else None,"dispatch_event_id":intent["event_id"]},error=exc)
            raise
        audit=self.audit("blueprint_"+action,f"{domain}:{name}","verified" if verified else "uncertain",{"plan":plan,"backup":str(saved) if saved else None,"dispatch_event_id":intent["event_id"]},durable=True)
        return {"status":"ok" if verified else "outcome_unknown","verified":verified,"outcome_unknown":not verified,"audit_event_id":audit["event_id"],"backup_created":bool(saved),"reload_note":"Home Assistant may reload affected blueprint consumers on update. Forge did not issue an additional reload."}

    def _backup_plan(self,p):
        strict(p,{"action"},{"action","backup_id"})
        if p["action"] not in ("create","delete"):fail(422,"Unsupported backup action")
        info=self.ws({"type":"backup/info"},timeout=30)
        if not isinstance(info,dict) or not isinstance(info.get("backups"),list) or info.get("agent_errors")!={} or info.get("state")!="idle":fail(409,"Backup manager is not idle or backup inventory is incomplete")
        ids=sorted(x["backup_id"] for x in info["backups"] if isinstance(x,dict) and isinstance(x.get("backup_id"),str))
        if p["action"]=="delete":
            key=p.get("backup_id")
            if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",key) or key not in ids:fail(404,"Exact existing backup ID required")
            def successful_destinations(row):
                agents=row.get("agents",row.get("agent_ids"))
                if not isinstance(agents,(dict,list)):return set()
                return set(agents)-set(row.get("failed_agent_ids") or [])
            others=[row for row in info["backups"] if isinstance(row,dict) and row.get("backup_id")!=key and successful_destinations(row)]
            if not others:fail(409,"Create another completed backup with a successful destination before deletion")
            details=self._restore_plan({"backup_id":key})
            return {"action":"delete","backup_id":key,"backup":details["backup"],"existing_backups":ids}
        if set(p)!={"action"}:fail(422,"Unexpected backup creation field")
        # HA owns destination/encryption settings. Read only the metadata
        # needed for an exact plan and never return or hash backup passwords.
        configured=self.ws({"type":"backup/config/info"},timeout=15)
        settings=configured.get("config") if isinstance(configured,dict) else None
        create=settings.get("create_backup") if isinstance(settings,dict) else None
        agents=create.get("agent_ids") if isinstance(create,dict) else None
        if not isinstance(settings,dict) or settings.get("automatic_backups_configured") is not True or not isinstance(agents,list) or not agents or not all(isinstance(a,str) for a in agents):
            fail(409,"Set up backup destinations in Home Assistant first")
        selection={k:create[k] for k in ("agent_ids","include_addons","include_all_addons","include_database","include_folders","name") if k in create}
        selection["encrypted"]=bool(create.get("password"))
        return {"action":"create","settings":"existing_automatic","selection":selection,"existing_backups":ids}

    def _backup_apply(self,plan):
        if plan["action"]=="delete":
            key=plan["backup_id"]
            latest=self._backup_plan({"action":"delete","backup_id":key})
            if latest!=plan:fail(409,"Backup inventory changed")
            intent=self.audit("backup_delete",key,"dispatching",{"backup":plan["backup"]},durable=True)
            try:
                result=self.ws({"type":"backup/delete","backup_id":key},timeout=60)
                after=self.ws({"type":"backup/info"},timeout=30)
                verified=isinstance(result,dict) and result.get("agent_errors")=={} and isinstance(after,dict) and after.get("agent_errors")=={} and not any(x.get("backup_id")==key for x in after.get("backups",[]) if isinstance(x,dict))
                event=self.audit("backup_delete",key,"verified" if verified else "uncertain",{"dispatch_event_id":intent["event_id"],"backup":plan["backup"]},durable=True)
                return {"status":"ok" if verified else "outcome_unknown","verified":verified,"outcome_unknown":not verified,"audit_event_id":event["event_id"],"backup_id":key}
            except Exception as exc:
                self.audit("backup_delete",key,"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True);raise
        intent=self.audit("backup_create","homeassistant","dispatching",{"settings":"existing_automatic"},durable=True)
        try:data=self.ws({"type":"backup/generate_with_automatic_settings"},timeout=30)
        except Exception as exc:
            self.audit("backup_create","homeassistant","uncertain",{"dispatch_event_id":intent["event_id"]},error=exc)
            raise
        result={"status":"accepted","verified":False,"note":"HA acknowledged backup generation; check backup inventory for completed backup. Never retry while the original is running."}
        if isinstance(data,dict):
            for k in ("backup_id","state","name"):
                if isinstance(data.get(k),str):result[k]=data[k]
        event=self.audit("backup_create","homeassistant","accepted",{"dispatch_event_id":intent["event_id"],**result},durable=True)
        result["audit_event_id"]=event["event_id"];return result

    def _restore_plan(self,p):
        strict(p,{"backup_id"},{"backup_id"})
        key=p["backup_id"]
        if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",key):fail(422,"Exact backup ID required")
        data=self.ws({"type":"backup/details","backup_id":key},timeout=30)
        backup=data.get("backup") if isinstance(data,dict) else None
        if not isinstance(backup,dict) or backup.get("backup_id")!=key:fail(404,"Backup details unavailable")
        result={k:backup[k] for k in ("backup_id","name","date","homeassistant_version","homeassistant_included","database_included","protected","type","size","addons","folders","agents","agent_ids","failed_agent_ids","failed_addons","failed_folders") if k in backup}
        return self.redact({"backup":result,"agent_errors":len(data.get("agent_errors",{})) if isinstance(data.get("agent_errors"),dict) else None,"destructive":True,"restore_execution_available":False,"selected_restore_available":True,"next_step":"For selected database or App/media/share recovery use @restore_selection_plan with a separate newer recovery backup. Full Core configuration restore must use the native HA Backup UI; it can overwrite Forge approvals, credentials and journal. No restoration has been started."})

    def _restore_details(self,key):
        if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",key):fail(422,"Exact backup ID required")
        data=self.ws({"type":"backup/details","backup_id":key},timeout=30)
        backup=data.get("backup") if isinstance(data,dict) else None
        if not isinstance(backup,dict) or backup.get("backup_id")!=key or data.get("agent_errors")!={}:fail(409,"Backup inventory not complete")
        agents=backup.get("agents")
        if not isinstance(agents,dict):fail(409,"Backup destination metadata unavailable")
        destinations={k:{"protected":v.get("protected"),"size":v.get("size")} for k,v in agents.items() if isinstance(k,str) and isinstance(v,dict) and type(v.get("protected")) is bool and type(v.get("size")) is int and v["size"]>0 and k not in (backup.get("failed_agent_ids") or [])}
        return {"backup_id":key,"name":backup.get("name"),"date":backup.get("date"),"homeassistant_included":backup.get("homeassistant_included"),"database_included":backup.get("database_included"),
                "addons":sorted(x["slug"] for x in backup.get("addons",[]) if isinstance(x,dict) and isinstance(x.get("slug"),str) and x["slug"] not in {a.get("slug") for a in backup.get("failed_addons",[]) if isinstance(a,dict)}),
                "folders":sorted(x for x in backup.get("folders",[]) if isinstance(x,str) and x not in (backup.get("failed_folders") or [])),"destinations":destinations}

    def _restore_selection_plan(self,p):
        strict(p,{"backup_id","agent_id","recovery_backup_id"},{"backup_id","agent_id","recovery_backup_id","restore_database","restore_addons","restore_folders"})
        key=p["backup_id"];agent=p["agent_id"];recovery_id=p["recovery_backup_id"]
        if not isinstance(agent,str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}",agent) or recovery_id==key:fail(422,"Select a source destination and separate recovery backup")
        database=p.get("restore_database",False);addons=p.get("restore_addons",[]);folders=p.get("restore_folders",[])
        if type(database) is not bool or not isinstance(addons,list) or len(addons)>50 or any(not isinstance(x,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}",x) for x in addons) or len(set(addons))!=len(addons) or not isinstance(folders,list) or any(x not in ("media","share") for x in folders) or len(set(folders))!=len(folders) or not (database or addons or folders):fail(422,"Select database, installed apps or media/share folders explicitly")
        if any(x.endswith("_ha_mcp_forge") or x=="ha_mcp_forge" for x in addons):fail(403,"Restoring Forge itself requires Home Assistant's local Backup UI")
        core=self.request("GET","/api/config",timeout=10);components=core.get("components") if isinstance(core,dict) else None
        if not isinstance(components,list):fail(502,"Home Assistant installation metadata unavailable")
        supervisor=any(isinstance(c,str) and (c=="hassio" or c.startswith("hassio.")) for c in components)
        if supervisor and database:fail(409,"HAOS restores its database together with Core; use native HA Backup UI for full configuration restoration")
        if not supervisor and (addons or folders):fail(409,"HA Container/Core supports database-only selected restore")
        if (self.root/".HA_RESTORE").exists():fail(409,"A previous Home Assistant restore instruction still exists")
        info=self.ws({"type":"backup/info"},timeout=30)
        if not isinstance(info,dict) or info.get("state")!="idle" or info.get("agent_errors")!={}:fail(409,"Backup manager is not idle or unavailable")
        source=self._restore_details(key);recovery=self._restore_details(recovery_id)
        if agent not in source["destinations"] or not recovery["destinations"]:fail(409,"A source and successful recovery destination are required")
        if not isinstance(source["date"],str) or not isinstance(recovery["date"],str) or iso_datetime(recovery["date"])<=iso_datetime(source["date"]):fail(409,"Recovery backup must be newer than the selected source")
        for b in (source,recovery):
            if database and b["database_included"] is not True or not set(addons)<=set(b["addons"]) or not set(folders)<=set(b["folders"]):fail(409,"Both backups must contain every selected restore component")
        if addons:
            current=self.ws({"type":"supervisor/api","endpoint":"/addons","method":"get","timeout":15},timeout=20)
            rows=current.get("addons") if isinstance(current,dict) else None
            if not isinstance(rows,list) or not set(addons)<={r.get("slug") for r in rows if isinstance(r,dict)}:fail(409,"Only already installed Apps can be restored using this selection workflow")
        return {"backup_id":key,"agent_id":agent,"recovery_backup_id":recovery_id,"restore_database":database,"restore_addons":sorted(addons),"restore_folders":sorted(folders),"restore_homeassistant":False,"source":source,"recovery":recovery,"restart_required":database,"encrypted":source["destinations"][agent]["protected"],"note":"Selected restore can overwrite data; the Forge configuration and credentials are excluded. Never retry after a disconnect until the HA Backup status is checked."}

    def _restore_selection_apply(self,plan):
        key=plan["backup_id"];agent=plan["agent_id"];password=None
        if plan["encrypted"]:
            cfg=self.ws({"type":"backup/config/info"},timeout=20)
            settings=cfg.get("config") if isinstance(cfg,dict) else None
            create=settings.get("create_backup") if isinstance(settings,dict) else None
            password=create.get("password") if isinstance(create,dict) else None
            if not isinstance(password,str) or not password:fail(409,"Use HA Backup UI for a source encrypted with a different recovery key")
            try:self.ws({"type":"backup/can_decrypt_on_download","backup_id":key,"agent_id":agent,"password":password},timeout=60)
            except Exception:fail(409,"HA could not verify its configured backup key for this source; use native HA Backup UI")
        if self.backup_data:self.backup_data("selected_restore",key,plan)
        # Never put the backup password in plan, audit, MCP output or journal.
        intent=self.audit("backup_restore_selection",key,"dispatching",plan,durable=True)
        command={"type":"backup/restore","backup_id":key,"agent_id":agent,"restore_homeassistant":False,
                 "restore_database":plan["restore_database"],"restore_addons":plan["restore_addons"],"restore_folders":plan["restore_folders"]}
        if password:command["password"]=password
        try:self.ws(command,timeout=120)
        except Exception:
            event=self.audit("backup_restore_selection",key,"uncertain",{"dispatch_event_id":intent["event_id"]},durable=True)
            return {"status":"outcome_unknown","outcome_unknown":True,"verified":False,"audit_event_id":event["event_id"],"note":"The selected restore may already be running or restarting HA. Check native Backup status; do not retry."}
        event=self.audit("backup_restore_selection",key,"accepted",{"dispatch_event_id":intent["event_id"]},durable=True)
        return {"status":"accepted","outcome_unknown":False,"verified":False,"audit_event_id":event["event_id"],"note":"HA acknowledged the selected restore; check completion in native Backup status. Do not retry the accepted operation."}

    def _themes(self,p):
        strict(p,set(),{"name"})
        value=self.ws({"type":"frontend/get_themes"},timeout=15)
        themes=value.get("themes") if isinstance(value,dict) else None
        if not isinstance(themes,dict) or any(not isinstance(k,str) for k in themes):fail(502,"Frontend theme inventory unavailable")
        result={"names":sorted(themes),"default_theme":value.get("default_theme"),"default_dark_theme":value.get("default_dark_theme"),"scope":"backend_defaults_not_per_user_override"}
        if "name" in p:
            name=p["name"]
            if not isinstance(name,str) or name not in themes:fail(404,"Theme not found")
            result["theme"]=themes[name]
        return result

    def _theme_plan(self,p):
        strict(p,{"action"},{"action","name","name_dark"})
        action=p["action"];before=self._themes({})
        if action=="reload":
            if set(p)!={"action"}:fail(422,"Reload does not accept a theme name")
            # Bind to HA's actual configured files and include structure so an
            # approved reload cannot silently pick up new edits made afterward.
            entries,errors=self.inventory()
            if errors:fail(409,"YAML inventory incomplete")
            if __package__:
                from .yaml_management import Files
            else:
                from yaml_management import Files
            scanner=Files(root=self.root,hash_data=None,audit=None,backup=None,check=None,protected=None,package_protected=None,inventory=None,scan=None,invalidate=None,lock=None)
            includes,_=scanner.includes();directories=[r+"/" for r,x in includes.items() if x["kind"]=="theme"]
            configuration={}
            for relative,path,size in entries:
                if relative=="configuration.yaml" or any(relative.startswith(d) for d in directories):
                    if size>2*1024*1024:fail(409,"Theme source exceeds scan limit")
                    configuration[relative]=self.hash(path.read_text(encoding="utf-8"))
            return {"action":action,"before":before,"configuration":configuration}
        if action!="set_default" or set(p)=={"action"}:fail(422,"Select backend light/dark theme or reload")
        desired={k:p[k] for k in ("name","name_dark") if k in p}
        for name in desired.values():
            if not isinstance(name,str) or name not in {*before["names"],"default","none"}:fail(422,"Select an existing theme name or default")
        return {"action":action,"before":before,"desired":desired}

    def _theme_apply(self,plan):
        action=plan["action"]
        if self.backup_data:self.backup_data("frontend_themes","defaults",plan["before"])
        service="reload_themes" if action=="reload" else "set_theme"
        intent=self.audit("theme_"+action,"frontend","dispatching",plan,durable=True)
        try:
            self.ws({"type":"call_service","domain":"frontend","service":service,"service_data":plan.get("desired",{})},timeout=30)
            after=self._themes({})
            desired=plan.get("desired",{});verified=action=="set_default" and ("name" not in desired or after["default_theme"]==("default" if desired["name"]=="none" else desired["name"])) and ("name_dark" not in desired or after["default_dark_theme"]==(None if desired["name_dark"]=="none" else desired["name_dark"]))
            # Reload acknowledgment and fresh inventory are distinct from a
            # visual guarantee for every frontend/browser with theme override.
            event=self.audit("theme_"+action,"frontend","verified" if verified else "accepted",{"dispatch_event_id":intent["event_id"],"after":after},durable=True)
            return {"status":"ok" if verified else "accepted","verified":verified,"audit_event_id":event["event_id"],"themes":after}
        except Exception as exc:
            self.audit("theme_"+action,"frontend","uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True);raise

    def execute(self,domain,command,payload,confirm_write,require_read):
        if command not in DOMAINS[domain]:fail(404,"Unknown management command")
        if domain=="config_subentries":
            if command=="@subentries":
                if confirm_write:fail(422,"Config Subentry inventory is read-only")
                strict(payload,{"entry_id"},{"entry_id","limit","offset"})
                limit,offset=payload.get("limit",50),payload.get("offset",0)
                if type(limit) is not int or not 1<=limit<=100 or type(offset) is not int or not 0<=offset<=100000:fail(422,"Invalid Config Subentry page")
                parent,rows=self._subentry_rows(payload["entry_id"])
                return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({"parent":parent,"items":rows[offset:offset+limit],"total":len(rows),"offset":offset,"limit":limit})}
            applying=command=="@subentry_apply"
            if applying and (require_read or not confirm_write):fail(403,"Config Subentry rename requires authorized write confirmation")
            if not applying and confirm_write:fail(422,"Plan is read-only")
            if not isinstance(payload,dict):fail(422,"Invalid Config Subentry payload")
            proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
            with CONFIG_LOCK:
                plan=self._subentry_plan(proposed);fingerprint=self.hash(plan)
                if not applying:return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({**plan,"plan_hash":fingerprint})}
                if payload.get("plan_hash")!=fingerprint:fail(409,"Config Subentry plan changed; preview again")
                return self._subentry_apply(plan)
        if domain=="frontend_themes":
            if command=="@themes":
                if confirm_write:fail(422,"Theme inventory is read-only")
                return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact(self._themes(payload))}
            applying=command.endswith("_apply")
            if applying and (require_read or not confirm_write):fail(403,"Theme change requires authorization")
            if not applying and confirm_write:fail(422,"Theme preview is read-only")
            if not isinstance(payload,dict):fail(422,"Invalid theme payload")
            proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
            with CONFIG_LOCK:
                plan=self._theme_plan(proposed);fingerprint=self.hash(plan)
                if not applying:return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({**plan,"plan_hash":fingerprint})}
                if fingerprint!=payload.get("plan_hash"):fail(409,"Theme configuration changed; preview again")
                return self._theme_apply(plan)
        if domain=="event_bus":
            applying=command=="@custom_event_apply"
            if applying and (require_read or not confirm_write):fail(403,"Custom event requires authorized write confirmation")
            if not applying and confirm_write:fail(422,"Plan is read-only")
            if not isinstance(payload,dict):fail(422,"Invalid event payload")
            proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
            with CONFIG_LOCK:
                plan=self._custom_event_plan(proposed);fingerprint=self.hash(plan)
                if not applying:return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({**plan,"plan_hash":fingerprint})}
                if payload.get("plan_hash")!=fingerprint:fail(409,"Custom event plan changed; preview again")
                return self._custom_event_apply(plan)
        if domain=="assist_pipeline":
            if command=="@assist_list":
                if confirm_write or payload!={}:fail(422,"Assist list is read-only and requires no fields")
                return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact(self._assist_list())}
            applying=command=="@assist_apply"
            if applying and (require_read or not confirm_write):fail(403,"Assist operation requires authorized write confirmation")
            if not applying and confirm_write:fail(422,"Assist plan is read-only")
            if not isinstance(payload,dict):fail(422,"Invalid Assist payload")
            proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
            with CONFIG_LOCK:
                plan=self._assist_plan(proposed);fingerprint=self.hash(plan)
                if not applying:return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({**plan,"plan_hash":fingerprint})}
                if payload.get("plan_hash")!=fingerprint:fail(409,"Assist plan changed; preview again")
                return self._assist_apply(plan)
        if domain=="registry_admin":
            applying=command=="@registry_apply"
            if applying and (require_read or not confirm_write):fail(403,"Registry change requires authorized write confirmation")
            if not applying and confirm_write:fail(422,"Plan is read-only")
            if not isinstance(payload,dict):fail(422,"Invalid registry payload")
            proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
            with CONFIG_LOCK:
                plan=self._registry_plan(proposed);fingerprint=self.hash(plan)
                if not applying:return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({**plan,"plan_hash":fingerprint})}
                if payload.get("plan_hash")!=fingerprint:fail(409,"Registry plan changed; preview again")
                return self._registry_apply(plan)
        if domain in CONFIG_DOMAINS:
            if command=="@config_get":
                if confirm_write:fail(422,"Configuration read is read-only")
                strict(payload,set(),{"config_key","entity_id"})
                key,entity=self._config_target(domain,payload)
                current=self._config_get(domain,key)
                if current is None:fail(404,"Configuration not found in HA's UI-editable source")
                return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({"config_key":key,"entity_id":entity,"config":current,"config_hash":self.hash(current)})}
            with CONFIG_LOCK:
                applying=command=="@config_apply"
                if applying and (require_read or not confirm_write):fail(403,"Native configuration change requires authorized write confirmation")
                if not applying and confirm_write:fail(422,"Plan is read-only")
                if not isinstance(payload,dict):fail(422,"Invalid configuration payload")
                proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
                if applying:
                    supplied_hash=payload.get("plan_hash")
                    if not isinstance(supplied_hash,str) or not re.fullmatch(r"[a-f0-9]{64}",supplied_hash):
                        fail(422,"Exact plan_hash from @config_plan required")
                    scope=_config_plan_scope(self.root,domain,supplied_hash)
                    if set(proposed)<={"action","config_key","entity_id"} and proposed.get("action") in (None,"create","update"):
                        proposed=_compact_config_plan(scope,proposed)
                plan=self._config_plan(domain,proposed);fingerprint=self.hash(plan)
                if not applying:
                    visible={**plan,"plan_hash":fingerprint,"apply_payload":{**proposed,"plan_hash":fingerprint}}
                    if plan["action"] in {"create","update"} and "review_protected_conditions" not in proposed and not plan.get("protected_condition_changes"):
                        _remember_config_plan(_config_plan_scope(self.root,domain,fingerprint),proposed)
                        visible["compact_apply_payload"]={"plan_hash":fingerprint}
                    return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact(visible)}
                if supplied_hash!=fingerprint:fail(409,"Native configuration plan changed; preview again")
                _CONFIG_PLANS.pop(scope,None)
                return self._config_apply(plan)
        if command in ("@blueprint_import","@blueprint_render"):
            if confirm_write:fail(422,"Blueprint preview is read-only")
            value=self._blueprint_import(payload) if command=="@blueprint_import" else self._blueprint_render(payload)
            return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact(value)}
        if command in ("@restore_selection_plan","@restore_selection_apply"):
            applying=command.endswith("_apply")
            if applying and (require_read or not confirm_write):fail(403,"Restore requires authorized write confirmation")
            if not applying and confirm_write:fail(422,"Restore preview is read-only")
            if not isinstance(payload,dict):fail(422,"Invalid restore selection")
            proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
            with CONFIG_LOCK:
                plan=self._restore_selection_plan(proposed);fingerprint=self.hash(plan)
                if not applying:return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({**plan,"plan_hash":fingerprint})}
                if payload.get("plan_hash")!=fingerprint:fail(409,"Restore selection changed; preview again")
                return self._restore_selection_apply(plan)
        if command=="@restore_plan":
            if confirm_write:fail(422,"Restore preview is read-only")
            return {"status":"ok","domain":domain,"command":command,"access":"read","result":self._restore_plan(payload)}
        applying=command.endswith("_apply")
        if applying and (require_read or not confirm_write):fail(403,"Management change requires authorized write confirmation")
        if not applying and confirm_write:fail(422,"Plan is read-only")
        if not isinstance(payload,dict):fail(422,"Management payload must be an object")
        proposed={k:v for k,v in payload.items() if k!="plan_hash"} if applying else payload
        if applying and (not isinstance(payload.get("plan_hash"),str) or not re.fullmatch(r"[a-f0-9]{64}",payload["plan_hash"])):fail(422,"Exact plan hash required")
        plan_fn={"calendar":self._calendar_plan,"blueprint":self._blueprint_plan,"backup":self._backup_plan}[domain]
        plan=plan_fn(proposed)
        fingerprint=self.hash(plan)
        if not applying:
            visible=dict(plan)
            if domain=="backup":visible["existing_backup_count"]=len(visible.pop("existing_backups"))
            return {"status":"ok","domain":domain,"command":command,"access":"read","result":self.redact({**visible,"plan_hash":fingerprint})}
        if fingerprint!=payload["plan_hash"]:fail(409,"Management plan changed; preview again before writing")
        return ({"calendar":lambda:self._calendar_apply(plan),"blueprint":lambda:self._blueprint_apply(plan,proposed),"backup":lambda:self._backup_apply(plan)}[domain])()
