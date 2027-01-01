"""Small declarative read-only state query, never evaluates user code."""
from __future__ import annotations
import math,re
from collections import defaultdict
from fastapi import HTTPException

EXACT={"entity_id","domain","state","friendly_name","area_id","area_name","device_id","device_name","platform"}
META={"area_id","area_name","device_id","device_name","platform"}
ATTR=re.compile(r"attributes\.[a-zA-Z0-9_]{1,80}")
SENSITIVE=re.compile(r"token|passw|secret|credential|api_?key|private_?key|authorization|cookie|url",re.I)
ENTITY=re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
OPS={"eq","ne","lt","lte","gt","gte","contains","in","exists"}
AGGS={"count","sum","min","max","avg"}

def fail(message):raise HTTPException(422,message)

def field(value):
    if not isinstance(value,str) or not (value in EXACT or ATTR.fullmatch(value) and not SENSITIVE.search(value)):
        fail("Unsupported state query field")
    return value

def numeric(value):
    if type(value) not in (int,float,str):return None
    try:
        n=float(value)
        return n if math.isfinite(n) else None
    except (ValueError,TypeError,OverflowError):return None

def scalar(value):
    if type(value) in (str,int,float,bool,type(None)):
        if isinstance(value,str):return value
        if isinstance(value,float) and not math.isfinite(value):return None
        return value
    return None

def compare(left,operator,right):
    if operator=="exists":return (left is not None)==right
    if left is None:return False
    if operator in {"lt","lte","gt","gte"}:
        a,b=numeric(left),numeric(right)
        if a is None or b is None:return False
        return {"lt":a<b,"lte":a<=b,"gt":a>b,"gte":a>=b}[operator]
    if operator=="contains":return isinstance(left,str) and right.casefold() in left.casefold()
    if operator=="in":return any(type(left) is type(v) and left==v for v in right)
    return (type(left) is type(right) and left==right) if operator=="eq" else (type(left) is not type(right) or left!=right)

def validate(params):
    allowed={"domain","q","where","fields","aggregate","aggregates","group_by","sort_by","descending","all","limit","cursor","summary_only"}
    if set(params)-allowed:fail("Unknown state query parameter")
    if "all" in params and type(params["all"]) is not bool:fail("all must be boolean")
    domain=params.get("domain");q=params.get("q")
    if domain is not None and (not isinstance(domain,str) or not re.fullmatch(r"[a-z0-9_]{1,80}",domain)):fail("Invalid entity domain")
    if q is not None and (not isinstance(q,str) or not q.strip() or len(q)>128):fail("Invalid state query search")
    where=params.get("where",[])
    if not isinstance(where,list) or len(where)>12:fail("Invalid filter list")
    for clause in where:
        if not isinstance(clause,dict) or set(clause)!={"field","op","value"}:fail("Each filter requires field, op and value")
        field(clause["field"]);operator=clause["op"];value=clause["value"]
        if not isinstance(operator,str) or operator not in OPS:fail("Unsupported comparison")
        if operator in {"lt","lte","gt","gte"} and numeric(value) is None:fail("Numeric comparison requires a finite number")
        if operator=="exists" and type(value) is not bool:fail("exists expects boolean")
        if operator=="contains" and (not isinstance(value,str) or len(value)>256):fail("contains expects short text")
        if operator=="in" and (not isinstance(value,list) or len(value)>40 or any(type(v) not in (str,int,float,bool,type(None)) or isinstance(v,str) and len(v)>256 for v in value)):fail("Invalid membership list")
        if operator in {"eq","ne"} and (type(value) not in (str,int,float,bool,type(None)) or isinstance(value,str) and len(value)>256):fail("Equality expects a scalar")
    if not domain and not q and not where and params.get("all") is not True:fail("Specify domain, search, filters or explicitly all=true")
    fields=params.get("fields",["entity_id","friendly_name","state"])
    if not isinstance(fields,list) or not 1<=len(fields)<=20:fail("Invalid field projection")
    fields=list(dict.fromkeys(field(v) for v in fields))
    agg=params.get("aggregate")
    metrics=params.get("aggregates")
    if agg is not None and metrics is not None:fail("Choose aggregate or aggregates, not both")
    def check_agg(spec):
        if not isinstance(spec,dict) or set(spec)-{"op","field"} or not isinstance(spec.get("op"),str) or spec.get("op") not in AGGS:fail("Invalid aggregation")
        if spec["op"]!="count":
            if "field" not in spec:fail("Numeric aggregation requires field")
            field(spec["field"])
        elif "field" in spec:fail("count counts matching entities, omit field")
    if agg is not None:check_agg(agg)
    if metrics is not None:
        if not isinstance(metrics,list) or not 1<=len(metrics)<=6:fail("Provide one to six named aggregates")
        aliases=set()
        for metric in metrics:
            if not isinstance(metric,dict) or not isinstance(metric.get("name"),str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,39}",metric["name"]) or metric["name"] in aliases or SENSITIVE.search(metric["name"]):fail("Unique valid aggregation names required")
            aliases.add(metric["name"]);check_agg({k:v for k,v in metric.items() if k!="name"})
    group=params.get("group_by")
    if group is not None:
        if agg is None and metrics is None:fail("group_by requires aggregation")
        field(group)
    sort=params.get("sort_by")
    if sort is not None:
        if agg is not None or metrics is not None:fail("Sort individual states only")
        field(sort)
    if "descending" in params and type(params["descending"]) is not bool:fail("descending must be boolean")
    needed=set(fields)|{x["field"] for x in where}|({group} if group else set())|({sort} if sort else set())
    needed.update(spec["field"] for spec in (metrics or ([agg] if agg else [])) if "field" in spec)
    return fields,needed

def query(params,states,registries=None,redact=lambda x:x):
    fields,needed=validate(params);domain=params.get("domain");q=params.get("q")
    if not isinstance(states,list):raise HTTPException(502,"State inventory unavailable")
    if needed&META:
        if not isinstance(registries,(list,tuple)) or len(registries)!=3 or any(not isinstance(x,list) for x in registries):
            raise HTTPException(502,"Location inventory unavailable")
        entities,devices,areas=registries
        er={r.get("entity_id"):r for r in entities if isinstance(r,dict)}
        dr={r.get("id"):r for r in devices if isinstance(r,dict)}
        ar={r.get("area_id"):r for r in areas if isinstance(r,dict)}
    else:er=dr=ar={}
    rows=[]
    for state in states:
        if not isinstance(state,dict):continue
        ident=state.get("entity_id")
        if not isinstance(ident,str) or not ENTITY.fullmatch(ident):continue
        prefix=ident.split(".",1)[0]
        if domain and prefix!=domain:continue
        attr=state.get("attributes") or {};attr=attr if isinstance(attr,dict) else {}
        name=scalar(attr.get("friendly_name")) or ident
        if q and q.casefold() not in ident.casefold() and q.casefold() not in str(name).casefold():continue
        entry=er.get(ident,{});device=dr.get(entry.get("device_id"),{});area=entry.get("area_id") or device.get("area_id")
        row={"entity_id":ident,"domain":prefix,"state":scalar(state.get("state")),"friendly_name":name,
             "area_id":area,"area_name":ar.get(area,{}).get("name"),"device_id":entry.get("device_id"),
             "device_name":device.get("name_by_user") or device.get("name"),"platform":entry.get("platform")}
        for key in needed:
            if key.startswith("attributes."):row[key]=scalar(attr.get(key[11:]))
        if all(compare(row.get(clause["field"]),clause["op"],clause["value"]) for clause in params.get("where",[])):rows.append(row)
    result={"mode":"state_query","source_count":len(states),"matched_count":len(rows)}
    agg=params.get("aggregate");metrics=params.get("aggregates")
    if agg or metrics:
        group=params.get("group_by")
        buckets=defaultdict(list)
        for row in rows:buckets[row.get(group) if group else None].append(row)
        if not group and not rows:buckets[None]=[]
        def aggregate(items,spec):
            if spec["op"]=="count":return {"value":len(items),"matched":len(items)}
            nums=[n for row in items if (n:=numeric(row.get(spec["field"]))) is not None]
            value=None
            if nums:
                try:value={"sum":lambda:math.fsum(nums),"min":lambda:min(nums),"max":lambda:max(nums),"avg":lambda:math.fsum(nums)/len(nums)}[spec["op"]]()
                except OverflowError:pass
                if value is not None and not math.isfinite(value):value=None
            return {"value":value,"matched":len(items),"numeric_count":len(nums),"excluded":len(items)-len(nums)}
        if metrics:
            def named(items):return {spec["name"]:aggregate(items,spec) for spec in metrics}
            if not group:return redact({**result,"metrics":named(buckets[None])})
            return redact({**result,"group_by":group,"items":[{"group":key,"matched":len(items),"metrics":named(items)} for key,items in sorted(buckets.items(),key=lambda x:str(x[0]))]})
        if not group:return redact({**result,"aggregation":agg["op"],**aggregate(buckets[None],agg)})
        return redact({**result,"aggregation":agg["op"],"group_by":group,"items":[{"group":key,**aggregate(items,agg)} for key,items in sorted(buckets.items(),key=lambda x:str(x[0]))]})
    sort=params.get("sort_by")
    if sort:
        def key(row):
            value=row.get(sort);n=numeric(value)
            return (0,n,row["entity_id"]) if n is not None else (1,str(value),row["entity_id"])
        rows.sort(key=key,reverse=params.get("descending",False))
    else:rows.sort(key=lambda r:r["entity_id"])
    truncated=0;items=[]
    for row in rows:
        item={}
        for k in fields:
            value=scalar(row.get(k))
            if isinstance(value,str) and len(value)>256:
                truncated+=1;value=value[:256]
            item[k]=value
        items.append(item)
    return redact({**result,"fields":fields,"truncated_values":truncated,"items":items})
