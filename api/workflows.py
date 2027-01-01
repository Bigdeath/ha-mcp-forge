"""Saved declarative Forge workflows. No arbitrary Python or implicit writes."""
from __future__ import annotations
import json,re,threading,hashlib
from pathlib import Path
from fastapi import HTTPException
if __package__:
    from .persistence import _atomic_json
    from .state_query import compare,numeric
    from .service_admin import _read
else:
    from persistence import _atomic_json
    from state_query import compare,numeric
    from service_admin import _read

NAME=re.compile(r"[a-z][a-z0-9_-]{0,63}")
SENSITIVE=re.compile(r"password|passwd|secret|token|credential|api_?key|private_?key|authorization|cookie",re.I)
ENTITY=re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
READ_TYPES={"state","state_query"}
# Writes are prepared and returned to the caller; they are never executed here.
WRITE_ACTIONS={"service","helper","registry","dashboard_patch","dashboard_manage","integration"}
COMMANDS=("@workflow_list","@workflow_get","@workflow_run","@workflow_plan","@workflow_apply")
LOCK=threading.RLock()

def fail(code,message):raise HTTPException(code,message)
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

def validate_value(value,depth=0):
    if depth>12:fail(422,"Workflow data nesting exceeds limit")
    if isinstance(value,dict):
        if len(value)>80:fail(422,"Workflow object too large")
        for key,item in value.items():
            if not isinstance(key,str) or len(key)>128 or (key!="$input" and SENSITIVE.search(key)):fail(422,"Sensitive or invalid workflow field")
            validate_value(item,depth+1)
    elif isinstance(value,list):
        if len(value)>100:fail(422,"Workflow list too large")
        for v in value:validate_value(v,depth+1)
    elif isinstance(value,str):
        if len(value)>2048 or SENSITIVE.search(value):fail(422,"Sensitive or oversized workflow text")
    elif type(value) not in (int,float,bool,type(None)):fail(422,"Unsupported workflow value")

def references(value,inputs):
    if isinstance(value,dict):
        if "$input" in value:
            if set(value)!={"$input"} or not isinstance(value["$input"],str) or value["$input"] not in inputs:fail(422,"Unknown workflow input")
        else:
            for v in value.values():references(v,inputs)
    elif isinstance(value,list):
        for v in value:references(v,inputs)

def check_definition(definition):
    if not isinstance(definition,dict) or set(definition)!={"title","inputs","steps","outputs"}:fail(422,"Workflow requires title, inputs, steps and outputs")
    validate_value(definition)
    if len(json.dumps(definition).encode())>16384:fail(413,"Workflow definition exceeds limit")
    if not isinstance(definition["title"],str) or not definition["title"].strip() or len(definition["title"])>120:fail(422,"Invalid workflow title")
    inputs=definition["inputs"]
    if not isinstance(inputs,dict) or len(inputs)>12 or any(not NAME.fullmatch(k) or not isinstance(v,str) or v not in {"text","number","boolean","entity_id"} for k,v in inputs.items()):fail(422,"Invalid input schema")
    steps=definition["steps"]
    if not isinstance(steps,list) or not 1<=len(steps)<=12:fail(422,"Workflow needs 1-12 ordered steps")
    seen=set();write_seen=False
    for step in steps:
        if not isinstance(step,dict) or set(step)-{"id","type","params","when"} or not {"id","type","params"}<=set(step):fail(422,"Invalid workflow step")
        ident=step["id"];kind=step["type"];params=step["params"]
        if not isinstance(ident,str) or not NAME.fullmatch(ident) or ident in seen or not isinstance(params,dict):fail(422,"Invalid step identity")
        if isinstance(kind,str) and kind in READ_TYPES:
            if write_seen:fail(422,"Read steps must precede prepared writes")
            if set(params)&{"cursor","request_offset","type","request_id","params"}:fail(422,"Workflow reads cannot set transport fields or external cursors")
            if kind=="state" and (set(params)!={"entity_id","fields"} or not params.get("fields")):fail(422,"Exact state workflows require entity_id and explicit fields")
        elif kind=="prepare_write":
            write_seen=True
            if set(params)!={"action","payload"} or not isinstance(params["action"],str) or params["action"] not in WRITE_ACTIONS or not isinstance(params["payload"],dict):fail(422,"Unsupported prepared write")
        else:fail(422,"Unsupported workflow step type")
        condition=step.get("when")
        if condition is not None:
            if not isinstance(condition,dict) or set(condition)!={"step","field","op","value"} or not isinstance(condition["step"],str) or condition["step"] not in seen or not isinstance(condition["field"],str) or condition["field"] not in {"state","value","matched_count","source_count","numeric_count","excluded"} or not isinstance(condition["op"],str) or condition["op"] not in {"eq","ne","lt","lte","gt","gte","contains","exists"}:fail(422,"Condition must reference a previous scalar result")
        references(params,inputs)
        if condition:references(condition["value"],inputs)
        seen.add(ident)
    outputs=definition["outputs"]
    if not isinstance(outputs,list) or len(outputs)>6 or any(not isinstance(x,str) or x not in seen for x in outputs) or len(set(outputs))!=len(outputs):fail(422,"Invalid workflow output selection")
    return definition

def input_values(schema,values):
    if not isinstance(values,dict) or set(values)!=set(schema):fail(422,"Supply the declared workflow inputs exactly")
    for key,kind in schema.items():
        value=values[key]
        if kind=="text" and (not isinstance(value,str) or len(value)>256 or SENSITIVE.search(value)):fail(422,"Invalid workflow text input")
        if kind=="number" and (type(value) not in (int,float) or numeric(value) is None):fail(422,"Invalid numeric input")
        if kind=="boolean" and type(value) is not bool:fail(422,"Invalid boolean input")
        if kind=="entity_id" and (not isinstance(value,str) or not ENTITY.fullmatch(value)):fail(422,"Invalid entity input")
    return values

def substitute(value,values):
    if isinstance(value,dict):
        if "$input" in value:return values[value["$input"]]
        return {k:substitute(v,values) for k,v in value.items()}
    if isinstance(value,list):return [substitute(v,values) for v in value]
    return value

class Workflows:
    def __init__(self,root,read,validate_batch,backup,audit):
        self.path=Path(root).parent/"forge-workflows.json";self.read=read;self.validate_batch=validate_batch;self.backup=backup;self.audit=audit
    def load(self):
        raw=_read(self.path)
        if raw is None:return {}
        if len(raw)>256*1024:fail(503,"Saved workflows exceed limit")
        try:
            data=json.loads(raw)
            if not isinstance(data,dict) or len(data)>50 or any(not NAME.fullmatch(k) for k in data):raise ValueError
            for v in data.values():check_definition(v)
            return data
        except (ValueError,TypeError,HTTPException):fail(503,"Saved workflow store invalid")
    def plan(self,p):
        if not isinstance(p,dict) or set(p)-{"action","name","definition","expected_hash"}:fail(422,"Invalid workflow plan")
        action=p.get("action");name=p.get("name")
        if not isinstance(action,str) or action not in {"create","update","delete"} or not isinstance(name,str) or not NAME.fullmatch(name):fail(422,"Invalid workflow operation")
        store=self.load();before=store.get(name)
        if action=="create" and before is not None:fail(409,"Workflow name exists")
        if action!="create" and (before is None or p.get("expected_hash")!=digest(before)):fail(409,"Workflow missing or changed")
        if action=="delete":
            if "definition" in p:fail(422,"Unexpected delete definition")
            after=None
        else:after=check_definition(p.get("definition"))
        plan={"action":action,"name":name,"before":before,"after":after,"store_hash":digest(store)}
        return {**plan,"plan_hash":digest(plan)}
    def apply(self,p):
        if not isinstance(p,dict) or "plan_hash" not in p:fail(422,"Exact workflow plan required")
        with LOCK:
            plan=self.plan({k:v for k,v in p.items() if k!="plan_hash"})
            if plan["plan_hash"]!=p["plan_hash"]:fail(409,"Workflow plan changed")
            store=self.load()
            if digest(store)!=plan["store_hash"]:fail(409,"Workflow store changed")
            name=plan["name"];backup=self.backup("forge_workflows",name,{"before":plan["before"]})
            if plan["after"] is None:store.pop(name)
            else:store[name]=plan["after"]
            if len(store)>50 or len(json.dumps(store).encode())>256*1024:fail(413,"Workflow store exceeds limit")
            _atomic_json(self.path,store)
            if self.load()!=store:fail(502,"Workflow persistence not verified")
            report={"name":name,"operation":plan["action"],"verified":True,"hash":digest(plan["after"]) if plan["after"] is not None else None,"backup":str(Path(backup).name)}
            report["audit_event_id"]=self.audit("forge_workflow",name,"verified",report,durable=True)["event_id"]
            return report
    def run(self,p):
        if not isinstance(p,dict) or set(p)!={"name","inputs"}:fail(422,"Workflow run requires name and inputs")
        if not isinstance(p["name"],str):fail(422,"Invalid workflow name")
        definition=self.load().get(p["name"])
        if definition is None:fail(404,"Workflow not found")
        values=input_values(definition["inputs"],p["inputs"])
        results={};writes=[];skipped=[]
        for step in definition["steps"]:
            ident=step["id"];condition=step.get("when")
            if condition:
                source=results.get(condition["step"],{})
                value=source.get(condition["field"])
                operand=substitute(condition["value"],values)
                if condition["op"]=="contains" and not isinstance(operand,str):fail(422,"contains condition expects text")
                if not compare(value,condition["op"],operand):
                    skipped.append(ident);continue
            params=substitute(step["params"],values);validate_value(params)
            if step["type"]=="prepare_write":
                writes.append(params);results[ident]={"prepared":True};continue
            result=self.read({**params,"type":step["type"]})
            if not isinstance(result,dict):fail(502,"Workflow expected structured read result")
            if isinstance(result.get("items"),list):
                size=params.get("limit",40)
                if type(size) is not int or not 1<=size<=100:fail(422,"Workflow read limit must be 1-100")
                total=len(result["items"]);result={**result,"items":result["items"][:size],"omitted_items":max(0,total-size)}
            if len(json.dumps(result).encode())>32768:fail(413,"Workflow step too large; request a narrower projection")
            results[ident]=result
        output={"name":p["name"],"mode":"preview","results":{k:results[k] for k in definition["outputs"] if k in results},"skipped":skipped,"writes_executed":False}
        if writes:
            batch={"confirm_write":True,"requests":writes}
            self.validate_batch(batch)
            output["prepared_write_batch"]=batch
            output["next_step"]="Review and execute via ha_write_batch with a unique operation_id; normal authorization still applies."
        return output
    def execute(self,command,p,confirm,require_read):
        if command not in COMMANDS:fail(422,"Unsupported workflow command")
        if command=="@workflow_apply":
            if require_read or not confirm:fail(403,"Explicit write confirmation required")
            return self.apply(p)
        if confirm:fail(422,"Workflow read/preview is read-only")
        if command=="@workflow_list":
            if p:fail(422,"Unexpected workflow list parameter")
            return [{"name":k,"title":v["title"],"steps":len(v["steps"]),"inputs":v["inputs"],"hash":digest(v)} for k,v in sorted(self.load().items())]
        if command=="@workflow_get":
            if set(p)!={"name"} or not isinstance(p["name"],str):fail(422,"Workflow name required")
            definition=self.load().get(p["name"])
            if definition is None:fail(404,"Workflow not found")
            return {"name":p["name"],"definition":definition,"hash":digest(definition)}
        if command=="@workflow_run":return self.run(p)
        return self.plan(p)
