"""Private metadata-only MCP statistics; no raw messages or credentials."""
from __future__ import annotations
from contextlib import closing
from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import hashlib,json,os,queue,re,sqlite3,threading,time
from pathlib import Path

STEPS={"second":1,"minute":60,"hour":3600,"day":86400}
KEEP={"second":900,"minute":7*86400,"hour":90*86400,"day":730*86400}
METHODS={"initialize","notifications/initialized","ping","tools/list","tools/call","server/discover","resources/list","resources/read","prompts/list","prompts/get"}
ENTITY=re.compile(r"[a-z0-9_]{1,63}\.[a-z0-9_]{1,127}")
IDENT=re.compile(r"[a-z][a-z0-9_]{0,47}")
MAX_RECENT=10000
MAX_REQUEST_DETAILS=8192
DETAIL_IDENT=re.compile(r"@?[a-z][a-z0-9_/:.-]{0,95}")
READ_TYPES=frozenset({"config_files","config_file","config_search","automation","info","services","todo","state","search_states","entity_registry","devices","areas","labels","floors","capabilities","template","history","logbook","system_log","error_log","traces","trace","dashboard","audit","integrations","integration","storage_inventory","energy","registry_diagnostics","write_journal","dependencies","calendar","backups","blueprints","state_query"})
DETAIL_FIELDS=("domain","command","operation","action","service","kind","mode")
DETAIL_FLAGS=("summary_only","confirm_write","confirm","full")
DETAIL_NUMBERS=("limit","offset","window_hours","request_offset","max_concurrency")
HIDDEN_FIELDS=frozenset({"q","query","template","params","where","payload","service_data","old_text","new_text","value","data","body","password","token","secret","credentials","authorization","api_key","key","url","uri"})
RECENT_COLUMNS="id,ts_ms,client,method,tool,access,result,status,duration_ms,estimated_input,estimated_output,targets,operation,audit_ref,journal_ref,(request_details IS NOT NULL) AS has_request_details"

def _request_part(body):
    """Strictly project structured operation selectors, not arbitrary request text."""
    if not isinstance(body,dict):return {}
    result={k:body[k] for k in DETAIL_FIELDS if isinstance(body.get(k),str) and DETAIL_IDENT.fullmatch(body[k])}
    if "type" in body:result["type"]=body["type"] if isinstance(body["type"],str) and body["type"] in READ_TYPES else "other"
    for key in DETAIL_FLAGS:
        if type(body.get(key)) is bool:result[key]=body[key]
    for key in DETAIL_NUMBERS:
        value=body.get(key)
        if type(value) is int and 0<=value<=10**7:result[key]=value
    def entity_values(value):
        rows=value if isinstance(value,list) else [value]
        return [v for v in rows[:8] if isinstance(v,str) and ENTITY.fullmatch(v)]
    for key in ("entity_id","entity_ids"):
        values=entity_values(body.get(key))
        if values:result[key]=values[0] if key=="entity_id" and len(values)==1 else values
        if isinstance(body.get(key),list) and len(body[key])>8:result[key+"_omitted"]=len(body[key])-8
    target=body.get("target")
    if isinstance(target,dict):
        ids=entity_values(target.get("entity_id"))
        if ids:result["target"]={"entity_id":ids}
        if isinstance(target.get("entity_id"),list) and len(target["entity_id"])>8:
            result.setdefault("target",{})["entity_id_omitted"]=len(target["entity_id"])-8
    hidden=sorted(k for k in HIDDEN_FIELDS if k in body)
    if hidden:result["omitted_fields"]=hidden
    return result

def _request_details(body):
    result={"parameters":_request_part(body)}
    if isinstance(body.get("payload"),dict):
        nested=_request_part(body["payload"])
        if nested:result["parameters"]["payload_selectors"]=nested
    def size(value):return len(json.dumps(value,ensure_ascii=True,separators=(",",":")))
    if size(result)>MAX_REQUEST_DETAILS-256:
        result["parameters"]={k:v for k,v in result["parameters"].items() if k in DETAIL_FIELDS or k in DETAIL_FLAGS or k in DETAIL_NUMBERS}
        result["parameters_truncated"]=True
    requests=body.get("requests")
    if isinstance(requests,list):
        result["request_count"]=len(requests);result["requests"]=[]
        for entry in requests[:100]:
            child=_request_part(entry)
            if isinstance(entry,dict) and isinstance(entry.get("payload"),dict):
                nested=_request_part(entry["payload"])
                if nested:child["payload_selectors"]=nested
            result["requests"].append(child)
            if size(result)>MAX_REQUEST_DETAILS-64:
                result["requests"].pop();break
        result["omitted_requests"]=len(requests)-len(result["requests"])
    return result


def client_handle(value):
    return hashlib.sha256(value.encode()).hexdigest()[:20] if isinstance(value,str) and value else "unidentified"

def event_metadata(message,known,read):
    method=message.get("method")
    result={"method":method if isinstance(method,str) and method in METHODS else "unknown","tool":None,"access":"protocol","targets":[],"operation":None}
    params=message.get("params")
    if method!="tools/call" or not isinstance(params,dict):return result
    name=params.get("name")
    if not isinstance(name,str) or name not in known:return {**result,"tool":"unknown","access":"unknown"}
    args=params.get("arguments");body=args.get("body") if isinstance(args,dict) else {}
    if not isinstance(body,dict):body={}
    targets=[]
    def add(value):
        if isinstance(value,list):
            for item in value[:5]:add(item)
        elif isinstance(value,str) and ENTITY.fullmatch(value) and value not in targets and len(targets)<5:targets.append(value)
    add(body.get("entity_id"))
    if isinstance(body.get("target"),dict):add(body["target"].get("entity_id"))
    for entry in (body.get("requests") or [])[:5] if isinstance(body.get("requests"),list) else []:
        if isinstance(entry,dict):
            add(entry.get("entity_id"))
            if isinstance(entry.get("payload"),dict) and isinstance(entry["payload"].get("target"),dict):
                add(entry["payload"]["target"].get("entity_id"))
    parts=[]
    for field in ("domain","service" if name=="ha_service" else "operation"):
        value=body.get(field)
        if isinstance(value,str) and IDENT.fullmatch(value):parts.append(value)
    # Record bounded batch types/counts only, never queries, templates or values.
    if name=="ha_read_batch" and isinstance(body.get("requests"),list):
        from collections import Counter
        allowed=READ_TYPES
        requests=body["requests"]
        counts=Counter(r.get("type") if isinstance(r,dict) and isinstance(r.get("type"),str) and r["type"] in allowed else "other" for r in requests[:100])
        parts.append(", ".join(f"{count} × {kind}" for kind,count in sorted(counts.items()))[:256])
    command=body.get("command")
    if isinstance(command,str) and re.fullmatch(r"@?[a-z][a-z0-9_/]{0,63}",command):parts.append(command)
    return {**result,"tool":name,"access":"read" if name in read else "write","targets":targets,
            "operation":" / ".join(parts) or None,"image":name=="ha_image_read","request_details":_request_details(body)}

class TelemetryStore:
    def __init__(self,path):
        self.path=Path(path);self.queue=queue.Queue(2048);self.stop_event=threading.Event()
        self.thread=None;self.dropped=0;self.error=None;self.cleanup_at=0;self.lock=threading.Lock()
    def start(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        if self.path.is_symlink():raise ValueError("Unsafe telemetry database")
        self.path.touch(mode=0o600,exist_ok=True);os.chmod(self.path,0o600)
        with closing(sqlite3.connect(self.path,timeout=10)) as c:
            c.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS recent(id INTEGER PRIMARY KEY,ts_ms INTEGER,client TEXT,method TEXT,tool TEXT,
              access TEXT,result TEXT,status INTEGER,duration_ms REAL,estimated_input INTEGER,estimated_output INTEGER,
              targets TEXT,operation TEXT,audit_ref TEXT,journal_ref TEXT,request_details TEXT);
            CREATE INDEX IF NOT EXISTS recent_ts ON recent(ts_ms);
            CREATE TABLE IF NOT EXISTS aggregate(period TEXT,stamp INTEGER,client TEXT,count INTEGER,failures INTEGER,
              estimated_input INTEGER,estimated_output INTEGER,duration_sum REAL,PRIMARY KEY(period,stamp,client));
            CREATE INDEX IF NOT EXISTS aggregate_stamp ON aggregate(stamp);
            CREATE TABLE IF NOT EXISTS last_success(client TEXT PRIMARY KEY, ts_ms INTEGER NOT NULL);
            INSERT INTO last_success SELECT client,MAX(ts_ms) FROM recent WHERE result='ok' GROUP BY client
              ON CONFLICT(client) DO UPDATE SET ts_ms=MAX(ts_ms,excluded.ts_ms);
            """)
            if "request_details" not in {row[1] for row in c.execute("PRAGMA table_info(recent)")}:
                c.execute("ALTER TABLE recent ADD COLUMN request_details TEXT")
                c.commit()
        if self.thread is not None:raise RuntimeError("Telemetry already running")
        self.stop_event.clear()
        self.thread=threading.Thread(target=self._run,daemon=True,name="forge-telemetry");self.thread.start()
    def submit(self,row):
        try:self.queue.put_nowait(row)
        except queue.Full:
            with self.lock:self.dropped+=1
    def blocked(self):
        self.submit((int(time.time()*1000),"unidentified","unknown",None,"blocked","error",503,0,0,0,"[]",None,None,None))
    def _run(self):
        with closing(sqlite3.connect(self.path,timeout=10)) as c:
            while not self.stop_event.is_set() or not self.queue.empty():
                try:row=self.queue.get(timeout=.25)
                except queue.Empty:continue
                rows=[row]
                for _ in range(63):
                    try:rows.append(self.queue.get_nowait())
                    except queue.Empty:break
                try:
                    with c:
                        for row in rows:self._insert(c,row)
                        now=int(time.time())
                        if now-self.cleanup_at>=60:self._cleanup(c,now);self.cleanup_at=now
                except (sqlite3.Error,ValueError,TypeError):
                    with self.lock:self.error="storage_error";self.dropped+=len(rows)
                finally:
                    for _ in rows:self.queue.task_done()
    @staticmethod
    def _insert(c,row):
        if len(row)==14:row=(*row,None)
        c.execute("INSERT INTO recent(ts_ms,client,method,tool,access,result,status,duration_ms,estimated_input,estimated_output,targets,operation,audit_ref,journal_ref,request_details) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",row)
        ms,client,_,_,_,outcome,_,duration,ei,eo,*_=row
        if outcome=="ok":
            c.execute("INSERT INTO last_success VALUES (?,?) ON CONFLICT(client) DO UPDATE SET ts_ms=MAX(ts_ms,excluded.ts_ms)",(client,ms))
        now=ms//1000;dt=datetime.fromtimestamp(now,timezone.utc)
        stamps={k:now//step*step for k,step in STEPS.items()};stamps.update(month=int(datetime(dt.year,dt.month,1,tzinfo=timezone.utc).timestamp()),total=0)
        for period,stamp in stamps.items():
            for ident in ("*",client):
                c.execute("""INSERT INTO aggregate VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(period,stamp,client) DO UPDATE SET
                 count=count+1,failures=failures+excluded.failures,estimated_input=estimated_input+excluded.estimated_input,
                 estimated_output=estimated_output+excluded.estimated_output,duration_sum=duration_sum+excluded.duration_sum""",
                 (period,stamp,ident,1,int(outcome not in ("ok","pending")),ei,eo,duration))
    @staticmethod
    def _cleanup(c,now):
        c.execute("DELETE FROM recent WHERE ts_ms<?",(1000*(now-30*86400),))
        c.execute("DELETE FROM recent WHERE id NOT IN (SELECT id FROM recent ORDER BY id DESC LIMIT ?)",(MAX_RECENT,))
        for k,age in KEEP.items():c.execute("DELETE FROM aggregate WHERE period=? AND stamp<?",(k,now-age))
        excess=c.execute("SELECT max(count(*)-250000,0) FROM aggregate WHERE client!='*'").fetchone()[0]
        if excess:c.execute("DELETE FROM aggregate WHERE rowid IN (SELECT rowid FROM aggregate WHERE client!='*' ORDER BY stamp LIMIT ?)",(excess,))
    def snapshot(self,period="minute",limit=60,include_recent=True,time_zone="UTC"):
        if period not in {*STEPS,"week","month"} or type(limit) is not int or not 1<=limit<=500 or type(include_recent) is not bool:raise ValueError("Invalid statistics range")
        now=int(time.time());dt=datetime.fromtimestamp(now,timezone.utc)
        stamps={k:now//step*step for k,step in STEPS.items()};stamps["month"]=int(datetime(dt.year,dt.month,1,tzinfo=timezone.utc).timestamp())
        if period=="week":cutoff=now-7*86400*min(limit,13)
        elif period=="month":
            y,m=divmod(dt.year*12+dt.month-1-(limit-1),12);cutoff=int(datetime(y,m+1,1,tzinfo=timezone.utc).timestamp())
        else:cutoff=stamps[period]-(limit-1)*STEPS[period]
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as c:
            c.row_factory=sqlite3.Row
            series=[dict(r) for r in c.execute("SELECT * FROM aggregate WHERE client='*' AND period=? AND stamp>=? ORDER BY stamp",(period,cutoff))]
            row=c.execute("SELECT * FROM aggregate WHERE period='total' AND client='*'").fetchone()
            total=dict(row) if row else None
            recent=[dict(r) for r in c.execute(f"SELECT {RECENT_COLUMNS} FROM recent ORDER BY id DESC LIMIT 50")] if include_recent else []
            for row in recent:row["targets"]=json.loads(row["targets"])
            rates={}
            for k,stamp in stamps.items():
                row=c.execute("SELECT count FROM aggregate WHERE client='*' AND period=? AND stamp=?",(k,stamp)).fetchone()
                rates[k]=row[0] if row else 0
            try:zone=ZoneInfo(time_zone)
            except (ZoneInfoNotFoundError,TypeError,ValueError):zone=timezone.utc
            local=datetime.fromtimestamp(now,zone)
            midnight=int(local.replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
            month_start=int(local.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp())
            count,mean=c.execute("SELECT COUNT(*),AVG(duration_ms) FROM (SELECT duration_ms FROM recent WHERE ts_ms>=? ORDER BY ts_ms DESC,id DESC LIMIT 10)",(midnight*1000,)).fetchone()
            latency={"today_last10":{"count":count,"mean":mean},"month":{"count":0,"mean":None}}
            # Aggregate complete local calendar periods from the retained hours.
            # A partial-hour start uses retained minutes, never a guessed count.
            def since_start(start):
                boundary=((start+3599)//3600)*3600
                if boundary!=start and (start%60 or start<now-KEEP["minute"]):return None,None,None,None
                columns="COALESCE(SUM(count),0),COALESCE(SUM(duration_sum),0),COALESCE(SUM(estimated_input),0),COALESCE(SUM(estimated_output),0)"
                values=c.execute(f"SELECT {columns} FROM aggregate WHERE client='*' AND period='hour' AND stamp>=?",(boundary,)).fetchone()
                if boundary!=start:
                    extra=c.execute(f"SELECT {columns} FROM aggregate WHERE client='*' AND period='minute' AND stamp>=? AND stamp<?",(start,boundary)).fetchone()
                    values=tuple(a+b for a,b in zip(values,extra))
                return values
            week_start=int((local-timedelta(days=local.weekday())).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
            rates["day"],*_=since_start(midnight)
            rates["week"],*_=since_start(week_start)
            month_count,month_sum,month_input,month_output=since_start(month_start)
            month_tokens={"estimated_input":month_input,"estimated_output":month_output}
            rates["month"]=month_count
            latency["month"]={"count":month_count or 0,"mean":month_sum/month_count if month_count else None}
            bucket_stamps=None
            if period in ("day","week","month"):
                start=local.replace(hour=0,minute=0,second=0,microsecond=0)
                if period=="week":start-=timedelta(days=start.weekday())
                elif period=="month":start=start.replace(day=1)
                def previous(d):
                    if period=="day":return d-timedelta(days=1)
                    if period=="week":return d-timedelta(days=7)
                    return (d-timedelta(days=1)).replace(day=1)
                bounds=[int(start.timestamp())]
                for _ in range(min(limit,60)-1):
                    start=previous(start);stamp=int(start.timestamp())
                    # Only use complete retained aggregate data. Never invent older partial hours.
                    if stamp < now-KEEP["hour"] or stamp%3600 and stamp<now-KEEP["minute"]:break
                    bounds.append(stamp)
                bounds.reverse();bucket_stamps=bounds;series=[];client_totals={}
                for start,end in zip(bounds,bounds[1:]+[now+1]):
                    left=((start+3599)//3600)*3600
                    right=(end//3600)*3600 if end<=now else end
                    segments=[]
                    if left<right:segments.append(("hour",left,right))
                    if start<left:segments.append(("minute",start,min(left,end)))
                    if end<=now and right<end and right>=left:segments.append(("minute",right,end))
                    tally={}
                    if any(kind=="minute" and begin<now-KEEP["minute"] for kind,begin,stop in segments):
                        continue
                    for kind,begin,stop in segments:
                        if stop<=begin:continue
                        for row in c.execute("""SELECT client,SUM(count),SUM(failures),SUM(estimated_input),SUM(estimated_output),SUM(duration_sum)
                          FROM aggregate WHERE period=? AND stamp>=? AND stamp<? GROUP BY client""",(kind,begin,stop)):
                            acc=tally.setdefault(row[0],[0]*5)
                            for i,value in enumerate(row[1:]):acc[i]+=value
                    total_bucket=tally.pop("*",[0]*5)
                    series.append(dict(zip(("count","failures","estimated_input","estimated_output","duration_sum"),total_bucket),stamp=start))
                    for client,values in tally.items():
                        acc=client_totals.setdefault(client,[0]*5)
                        for i,value in enumerate(values):acc[i]+=value
                clients=[dict(zip(("count","failures","estimated_input","estimated_output","duration_sum"),v),client=k)
                         for k,v in sorted(client_totals.items(),key=lambda x:-x[1][0])[:100]]
            else:
                clients=[dict(r) for r in c.execute("""SELECT client,SUM(count) count,SUM(failures) failures,
                  SUM(estimated_input) estimated_input,SUM(estimated_output) estimated_output FROM aggregate
                  WHERE client!='*' AND period=? AND stamp>=? GROUP BY client ORDER BY count DESC LIMIT 100""",(period,cutoff))]
        return {"period":period,"series":series,"bucket_stamps":bucket_stamps,"total":total,"month_tokens":month_tokens,"latency":latency,"recent":recent,"rates":rates,"window_clients":clients,
                "status":{"dropped":self.dropped,"error":self.error},"estimation":"wire_bytes_divided_by_4_not_model_usage"}
    def access_counts(self):
        """One bounded aggregate query, plus retained last successful request."""
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
            totals={client:{"requests":count} for client,count in c.execute("SELECT client,count FROM aggregate WHERE period='total' AND stamp=0 AND client!='*'")}
            for client,stamp in c.execute("SELECT client,ts_ms FROM last_success"):
                totals.setdefault(client,{})["last_successful_access"]=datetime.fromtimestamp(stamp/1000,timezone.utc).isoformat()
        return totals
    def diagnostic_counts(self,time_zone="UTC"):
        """Fixed-size aggregate query for HA entities, no recent activity or client data."""
        now=int(time.time());dt=datetime.fromtimestamp(now,timezone.utc)
        stamps={k:now//STEPS[k]*STEPS[k] for k in ("minute","hour","day")}
        stamps["month"]=int(datetime(dt.year,dt.month,1,tzinfo=timezone.utc).timestamp())
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
            total=c.execute("SELECT count,failures,estimated_input,estimated_output FROM aggregate WHERE period='total' AND stamp=0 AND client='*'").fetchone() or (0,0,0,0)
            result=dict(zip(("requests_total","failures_total","estimated_input_total","estimated_output_total"),total))
            for period,stamp in stamps.items():
                row=c.execute("SELECT count,duration_sum FROM aggregate WHERE period=? AND stamp=? AND client='*'",(period,stamp)).fetchone()
                result["requests_"+period]=row[0] if row else 0
                if period=="minute":
                    result["mean_processing_time_ms"]=round(row[1]/row[0],2) if row and row[0] else None
            # Local calendar counters use the same local boundaries as the dashboard.
            try:zone=ZoneInfo(time_zone)
            except (ZoneInfoNotFoundError,TypeError,ValueError):zone=timezone.utc
            local=datetime.fromtimestamp(now,zone)
            for period,d in (("day",local.replace(hour=0,minute=0,second=0,microsecond=0)),("month",local.replace(day=1,hour=0,minute=0,second=0,microsecond=0))):
                start=int(d.timestamp());boundary=((start+3599)//3600)*3600
                if start!=boundary and (start%60 or start<now-KEEP["minute"]):result["requests_"+period]=None;continue
                value=c.execute("SELECT COALESCE(SUM(count),0) FROM aggregate WHERE client='*' AND period='hour' AND stamp>=?",(boundary,)).fetchone()[0]
                if start!=boundary:value+=c.execute("SELECT COALESCE(SUM(count),0) FROM aggregate WHERE client='*' AND period='minute' AND stamp>=? AND stamp<?",(start,boundary)).fetchone()[0]
                result["requests_"+period]=value
            last=c.execute("SELECT MAX(ts_ms) FROM last_success").fetchone()
            if last and last[0] is None:last=None
            result["last_successful_access"]=datetime.fromtimestamp(last[0]/1000,timezone.utc).isoformat() if last else None
        with self.lock:result["discarded_statistics"]=self.dropped
        return result

    def activity_page(self,limit=50,before_id=None,client=None,access="all",query=""):
        """Stable descending activity pagination over the bounded local retention store."""
        if type(limit) is not int or not 1<=limit<=100 or (before_id is not None and (type(before_id) is not int or not 1<=before_id<=2**63-1)):
            raise ValueError("Invalid activity page")
        if client is not None and (not isinstance(client,str) or not re.fullmatch(r"(?:[a-f0-9]{20}|unidentified)",client)):
            raise ValueError("Invalid activity client")
        if not isinstance(access,str) or access not in {"all","read","write","error"} or not isinstance(query,str) or len(query)>128:
            raise ValueError("Invalid activity filter")
        clauses=[];params=[]
        if client is not None:clauses.append("client=?");params.append(client)
        if access=="error":clauses.append("result NOT IN ('ok','pending')")
        elif access in {"read","write"}:clauses.append("access=?");params.append(access)
        if query.strip():
            # Treat user text as literal data, never a SQL wildcard or expression.
            needle=query.strip().lower().replace("!","!!").replace("%","!%").replace("_","!_")
            clauses.append("(lower(coalesce(tool,'')||' '||coalesce(method,'')||' '||coalesce(operation,'')||' '||coalesce(targets,'')||' '||coalesce(request_details,'')||' '||client) LIKE ? ESCAPE '!')")
            params.append("%"+needle+"%")
        where=" WHERE "+" AND ".join(clauses) if clauses else ""
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as c:
            c.row_factory=sqlite3.Row
            total=c.execute("SELECT count(*) FROM recent"+where,params).fetchone()[0]
            clients=[r[0] for r in c.execute("SELECT client FROM recent GROUP BY client ORDER BY max(id) DESC")]
            if before_id is not None:where+=(" AND " if where else " WHERE ")+"id<?";params.append(before_id)
            rows=[dict(r) for r in c.execute(f"SELECT {RECENT_COLUMNS} FROM recent"+where+" ORDER BY id DESC LIMIT ?",[*params,limit+1])]
            has_more=len(rows)>limit;rows=rows[:limit]
            for row in rows:row["targets"]=json.loads(row["targets"])
        return {"items":rows,"total_matching":total,"clients":clients,"next_before_id":rows[-1]["id"] if has_more and rows else None,"retention_days":30,"retention_max":MAX_RECENT}

    def activity_request(self,row_id):
        if type(row_id) is not int or not 1<=row_id<=2**63-1:raise ValueError("Invalid activity id")
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as c:
            row=c.execute("SELECT request_details FROM recent WHERE id=?",(row_id,)).fetchone()
        return {"request":json.loads(row[0]) if row and row[0] else None}

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(10)
            if self.thread.is_alive():raise RuntimeError("Statistics writer did not drain")
            self.thread=None

class TelemetryMiddleware:
    def __init__(self,app,store,paths):
        self.app,self.store,self.paths=app,store,frozenset(paths)
    async def __call__(self,scope,receive,send):
        if scope.get("type")!="http" or scope.get("path") not in self.paths:
            return await self.app(scope,receive,send)
        started=time.perf_counter();stamp=int(time.time()*1000);ib=ob=0;status=500
        async def counted_receive():
            nonlocal ib
            msg=await receive()
            if msg["type"]=="http.request":ib+=len(msg.get("body",b""))
            return msg
        async def counted_send(msg):
            nonlocal status,ob
            if msg["type"]=="http.response.start":status=msg["status"]
            elif msg["type"]=="http.response.body":ob+=len(msg.get("body",b""))
            await send(msg)
        try:await self.app(scope,counted_receive,counted_send)
        finally:
            meta=scope.get("forge_telemetry",{});state=scope.get("state",{})
            self.store.submit((stamp,state.get("forge_access_handle") or client_handle(state.get("forge_client_id")),meta.get("method","unknown"),meta.get("tool"),
                meta.get("access","unknown"),meta.get("outcome") or ("error" if status>=400 or meta.get("error") else "ok"),status,
                round((time.perf_counter()-started)*1000,3),(ib+3)//4,0 if meta.get("image") else (ob+3)//4,
                json.dumps(meta.get("targets",[]),ensure_ascii=True),meta.get("operation"),meta.get("audit_ref"),meta.get("journal_ref"),json.dumps(meta["request_details"],ensure_ascii=True,separators=(",",":")) if "request_details" in meta else None))
