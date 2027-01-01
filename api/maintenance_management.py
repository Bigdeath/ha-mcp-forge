"""Typed recorder and logger maintenance via HA's native services and WS API."""
from datetime import datetime,timedelta,timezone
import math,re,threading,time
from fastapi import HTTPException

LOCK=threading.RLock()
STAT=re.compile(r"[A-Za-z0-9_]+[.:][A-Za-z0-9_]+")
LOGGER=re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,12}")
LEVELS={"debug","info","warning","error","critical"}
def fail(code,message):raise HTTPException(code,message)
def strict(p,required,allowed):
    if not isinstance(p,dict) or not set(required)<=set(p)<=set(allowed):fail(422,"Unexpected maintenance parameters")

class Maintenance:
    def __init__(self,*,ws,export,backup_details,backup_data,hash_data,audit,redact):
        self.ws=ws;self.export=export;self.backup_details=backup_details;self.backup_data=backup_data;self.hash=hash_data;self.audit=audit;self.redact=redact
    def info(self):
        raw=self.ws({"type":"recorder/info"},timeout=15)
        if not isinstance(raw,dict) or type(raw.get("recording")) is not bool:fail(502,"Recorder status unavailable")
        result={k:raw[k] for k in ("recording","thread_running","migration_in_progress","migration_is_live","db_in_default_location","backlog","max_backlog") if k in raw and isinstance(raw[k],(int,bool))}
        try:
            value=self.ws({"type":"ha_mcp_forge/recorder_enabled"},timeout=10)
            result["enabled"]=value["enabled"] if isinstance(value,dict) and type(value.get("enabled")) is bool else None
        except Exception:result["enabled"]=None
        return result
    def _sample(self,ident,stamp):
        start=stamp-timedelta(hours=1);end=min(stamp+timedelta(hours=24),datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0))
        return self.export({"statistic_id":ident,"period":"hour","start_time":start.isoformat(),"end_time":end.isoformat()})
    def recorder_plan(self,p):
        strict(p,{"action"},{"action","statistic_id","start_time","adjustment","unit","backup_id","external_backup_reference","confirm_full_backup"})
        action=p["action"];status=self.info()
        if status.get("thread_running") is not True or status.get("migration_in_progress") is True:fail(409,"Recorder not ready or migration in progress")
        if action in ("pause","resume"):
            if set(p)!={"action"} or status["enabled"] is not None and status["enabled"]!=(action=="pause"):fail(409,"Recorder is not in the expected initial state")
            return {"action":action,"recording":status["recording"],"enabled":status["enabled"],"history_gap":action=="pause","note":"PAUSE stops recording new events and states until explicitly resumed. No existing records are deleted." if action=="pause" else "Resume native recording."}
        if action!="adjust_sum":fail(422,"Choose recorder pause, resume or sum adjustment")
        strict(p,{"action","statistic_id","start_time","adjustment","unit"},{"action","statistic_id","start_time","adjustment","unit","backup_id","external_backup_reference","confirm_full_backup"})
        ident=p["statistic_id"];delta=p["adjustment"];unit=p["unit"]
        if not isinstance(ident,str) or not STAT.fullmatch(ident) or len(ident)>140 or type(delta) not in (int,float) or abs(delta)>1e12 or not math.isfinite(delta) or delta==0 or not (unit is None or isinstance(unit,str) and len(unit)<=40):fail(422,"Exact statistic, finite nonzero adjustment and storage unit required")
        try:
            stamp=datetime.fromisoformat(p["start_time"].replace("Z","+00:00"));assert stamp.utcoffset() is not None
            stamp=stamp.astimezone(timezone.utc);assert not(stamp.minute or stamp.second or stamp.microsecond) and stamp<datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
        except (ValueError,TypeError,AttributeError,OverflowError,AssertionError):fail(422,"Use a completed timezone-aware hourly start")
        if "backup_id" in p:
            if "external_backup_reference" in p or "confirm_full_backup" in p:fail(422,"Choose one backup evidence method")
            b=self.backup_details(p["backup_id"])
            if b.get("database_included") is not True or not b.get("destinations"):fail(409,"Selected backup does not contain a successfully saved HA database")
            backup={"backup_id":b["backup_id"],"date":b.get("date"),"destinations":sorted(b["destinations"])}
        else:
            ref=p.get("external_backup_reference")
            if p.get("confirm_full_backup") is not True or not isinstance(ref,str) or not ref.strip() or len(ref)>200:fail(422,"Verified native database backup ID or explicitly confirmed external database backup reference required")
            backup={"external_reference":ref,"externally_confirmed_not_verified_by_forge":True}
        rows,report=self._sample(ident,stamp);metadata=report.get("metadata",{})
        if metadata.get("has_sum") is not True or metadata.get("statistics_unit_of_measurement",metadata.get("unit_of_measurement"))!=unit:fail(409,"Statistic does not have a sum in the selected exact storage unit")
        adjusted=[r for r in rows if r.get("sum") is not None and r["start"]>=stamp.isoformat()]
        if not adjusted:fail(409,"No recorded sum values in the 24-hour preview window after start")
        return {"action":action,"statistic_id":ident,"start_time":stamp.isoformat(),"adjustment":delta,"unit":unit,"backup":backup,"sample":rows,"metadata":metadata,"scope":"All existing statistic sums from the selected start onward, not only the preview window. State values are not adjusted."}
    def recorder_apply(self,plan):
        action=plan["action"]
        if action in ("pause","resume"):
            service="disable" if action=="pause" else "enable"
            intent=self.audit("recorder_"+action,"recorder","dispatching",plan,durable=True)
            try:
                self.ws({"type":"call_service","domain":"recorder","service":service},timeout=20)
                verified=False;after=None
                for _ in range(5):
                    after=self.info();verified=after["enabled"] is not None and after["enabled"]==(action=="resume")
                    if verified or after["enabled"] is None:break
                    time.sleep(.2)
                accepted=after["enabled"] is None
                event=self.audit("recorder_"+action,"recorder","verified" if verified else "accepted" if accepted else "uncertain",{"dispatch_event_id":intent["event_id"],"after":after},durable=True)
                return {"status":"ok" if verified else "accepted" if accepted else "outcome_unknown","verified":verified,"outcome_unknown":not verified and not accepted,"recording":after.get("recording"),"enabled":after.get("enabled"),"audit_event_id":event["event_id"],"note":"Resume recording when finished; data during the pause is not recovered." if action=="pause" else None}
            except Exception as exc:self.audit("recorder_"+action,"recorder","uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True);raise
        ident=plan["statistic_id"];delta=plan["adjustment"];stamp=datetime.fromisoformat(plan["start_time"])
        saved=self.backup_data("recorder_sum_adjustment",ident,plan) if self.backup_data else None
        intent=self.audit("recorder_adjust_sum",ident,"dispatching",{"start_time":plan["start_time"],"adjustment":delta,"unit":plan["unit"],"backup":plan["backup"],"preview_backup":str(saved) if saved else None},durable=True)
        try:
            self.ws({"type":"recorder/adjust_sum_statistics","statistic_id":ident,"start_time":plan["start_time"],"adjustment":delta,"adjustment_unit_of_measurement":plan["unit"]},timeout=30)
            verified=False
            for _ in range(6):
                rows,_report=self._sample(ident,stamp);after={r["start"]:r for r in rows};verified=True
                for old in plan["sample"]:
                    r=after.get(old["start"]);value=old.get("sum")
                    expected=value+delta if value is not None and old["start"]>=plan["start_time"] else value
                    if r is None or r.get("state")!=old.get("state") or (expected is None and r.get("sum") is not None) or (expected is not None and (r.get("sum") is None or not math.isclose(r["sum"],expected,rel_tol=1e-10,abs_tol=1e-8))):verified=False;break
                if verified:break
                time.sleep(.5)
            event=self.audit("recorder_adjust_sum",ident,"verified" if verified else "uncertain",{"dispatch_event_id":intent["event_id"],"preview_rows_verified":len(plan["sample"]) if verified else 0},durable=True)
            return {"status":"ok" if verified else "outcome_unknown","verified":verified,"outcome_unknown":not verified,"sample_verified":verified,"all_historical_rows_verified":False,"audit_event_id":event["event_id"],"note":"Readback covers the exact before/after preview rows; history beyond that sample was not individually verified. Never retry an uncertain additive correction."}
        except Exception as exc:self.audit("recorder_adjust_sum",ident,"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True);raise
    def logger_plan(self,p):
        strict(p,{"logger","level"},{"logger","level"});name=p["logger"];level=p["level"]
        if not isinstance(name,str) or not LOGGER.fullmatch(name) or name in ("root","homeassistant") or len(name)>160 or not isinstance(level,str) or level not in LEVELS:fail(422,"Choose an exact named logger and supported level; global root logging is not a targeted diagnostic")
        return {"logger":name,"level":level,"previous_level":None,"note":"Native HA has no cross-platform runtime logger-level readback. The named change is acknowledged, not independently verified; explicitly restore the previous level after diagnostics."}
    def logger_apply(self,plan):
        intent=self.audit("logger_set_level",plan["logger"],"dispatching",plan,durable=True)
        try:self.ws({"type":"call_service","domain":"logger","service":"set_level","service_data":{plan["logger"]:plan["level"]}},timeout=20)
        except Exception as exc:self.audit("logger_set_level",plan["logger"],"uncertain",{"dispatch_event_id":intent["event_id"]},error=exc,durable=True);raise
        event=self.audit("logger_set_level",plan["logger"],"accepted",{"dispatch_event_id":intent["event_id"],"level":plan["level"]},durable=True)
        return {"status":"accepted","verified":False,"audit_event_id":event["event_id"],"note":plan["note"]}
    def execute(self,domain,command,p,confirm,require_read):
        if command=="@recorder_info":
            if confirm or p!={}:fail(422,"Recorder status is read-only")
            return self.info()
        applying=command.endswith("_apply")
        if applying and (require_read or not confirm):fail(403,"Authorized maintenance change required")
        if not applying and confirm:fail(422,"Maintenance plan is read-only")
        if not isinstance(p,dict):fail(422,"Invalid maintenance payload")
        args={k:v for k,v in p.items() if k!="plan_hash"} if applying else p
        with LOCK:
            plan=self.recorder_plan(args) if domain=="recorder_admin" else self.logger_plan(args);fingerprint=self.hash(plan)
            if not applying:return self.redact({**plan,"plan_hash":fingerprint})
            if p.get("plan_hash")!=fingerprint:fail(409,"Maintenance plan changed; preview again")
            return self.recorder_apply(plan) if domain=="recorder_admin" else self.logger_apply(plan)


def recorded_activity(config_root,p,info):
    """Count actual persisted state rows in a small indexed time window, no SQL input."""
    from pathlib import Path
    import sqlite3,stat
    strict(p,set(),{"minutes","start","end","entity_ids","limit"})
    if info.get("db_in_default_location") is not True or info.get("thread_running") is not True or info.get("migration_in_progress") is True:
        fail(409,"Recorded activity requires the available default Local SQLite Recorder; no external database access")
    limit=p.get("limit",25)
    if type(limit) is not int or not 1<=limit<=100:fail(422,"Activity limit must be 1–100")
    try:
        if "start" in p or "end" in p:
            if "minutes" in p or not {"start","end"}<=set(p):raise ValueError
            start,end=(datetime.fromisoformat(p[k].replace("Z","+00:00")) for k in ("start","end"))
            if start.tzinfo is None or end.tzinfo is None:raise ValueError
        else:
            minutes=p.get("minutes",15)
            if type(minutes) is not int or not 1<=minutes<=60:raise ValueError
            end=datetime.now(timezone.utc);start=end-timedelta(minutes=minutes)
        if not timedelta(0)<end-start<=timedelta(hours=1) or end>datetime.now(timezone.utc)+timedelta(seconds=5):raise ValueError
    except (ValueError,TypeError,AttributeError,OverflowError):fail(422,"Provide a completed timezone-aware window of at most 60 minutes (or minutes 1–60)")
    ids=p.get("entity_ids",[])
    if not isinstance(ids,list) or len(ids)>50 or any(not isinstance(i,str) or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",i) or len(i)>255 for i in ids) or len(set(ids))!=len(ids):fail(422,"Use up to 50 distinct exact entity IDs")
    root=Path(config_root).resolve();path=root/"home-assistant_v2.db"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):raise OSError
        for suffix in ("-wal","-shm"):
            side=Path(str(path)+suffix)
            if side.is_symlink():raise OSError
    except OSError:fail(409,"Default recorder file unavailable or unsafe")
    q="SELECT m.entity_id, COUNT(*) AS n FROM states AS s JOIN states_meta AS m ON m.metadata_id=s.metadata_id WHERE s.last_updated_ts >= ? AND s.last_updated_ts < ?"
    values=[start.timestamp(),end.timestamp()]
    if ids:q+=" AND m.entity_id IN ("+",".join("?" for _ in ids)+")";values.extend(ids)
    q+=" GROUP BY s.metadata_id ORDER BY n DESC,m.entity_id LIMIT ?";values.append(limit)
    from contextlib import closing
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5)) as c:
            c.execute("PRAGMA query_only=ON")
            deadline=time.monotonic()+2
            c.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
            plan=list(c.execute("EXPLAIN QUERY PLAN "+q,values))
            if not any("SEARCH s USING" in str(row) and "last_updated_ts" in str(row) for row in plan):fail(409,"Indexed Recorder time query unavailable; no unbounded scan performed")
            rows=[{"entity_id":i,"recorded_rows":n} for i,n in c.execute(q,values)]
    except sqlite3.Error:fail(503,"Recorder activity query busy, unavailable or exceeded its two-second work budget; use a shorter window")
    return {"start":start.astimezone(timezone.utc).isoformat(),"end":end.astimezone(timezone.utc).isoformat(),"rows":rows,"limit":limit,"scope":"Persisted state rows including attribute changes, not all bus events; excludes unrecorded entities", "database_bytes":path.stat().st_size}


def installed_packages(config_root,p,config,entries,resources,usage=None):
    """Installation inventory without arbitrary filesystem browsing or executing modules."""
    from pathlib import Path
    import json,stat
    from collections import Counter
    from urllib.parse import urlsplit
    strict(p,set(),{"include_usage"})
    if "include_usage" in p and type(p["include_usage"]) is not bool:fail(422,"include_usage must be boolean")
    root=Path(config_root).resolve()
    def checked_dir(parts):
        cur=root
        for part in parts:
            cur=cur/part
            try:
                if not stat.S_ISDIR(cur.lstat().st_mode):return None
            except OSError:return None
        return cur
    def list_dirs(base):
        if base is None:return []
        result=[]
        for i,path in enumerate(base.iterdir()):
            if i>=3000:fail(413,"Installed package inventory exceeds bounded directory limit")
            try:
                if stat.S_ISDIR(path.lstat().st_mode) and re.fullmatch(r"[A-Za-z0-9_.-]{1,160}",path.name) and not path.name.startswith("."):result.append(path)
            except OSError:continue
        return sorted(result)
    loaded={x.split(".",1)[0] for x in config.get("components",[]) if isinstance(x,str)} if isinstance(config,dict) and isinstance(config.get("components"),list) else None
    if not isinstance(entries,list):entries=None
    counts={}
    for e in entries or []:
        if isinstance(e,dict) and isinstance(e.get("domain"),str):counts.setdefault(e["domain"],Counter())[str(e.get("state","unknown"))]+=1
    custom=[]
    for folder in list_dirs(checked_dir(("custom_components",))):
        manifest=folder/"manifest.json"
        try:
            st=manifest.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size>131072:continue
            raw=json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(raw,dict) or raw.get("domain")!=folder.name:continue
        except (OSError,ValueError,UnicodeError):continue
        version=raw.get("version")
        if not isinstance(version,str) or len(version)>128 or not re.fullmatch(r"[A-Za-z0-9_.+-]+",version):version=None
        custom.append({"domain":folder.name,"version":version,"loaded":folder.name in loaded if loaded is not None else None,
                       "entry_states":dict(counts.get(folder.name,{})) if entries is not None else None})
    registered={};non_package=[]
    if not isinstance(resources,list):fail(502,"Registered Lovelace resource inventory unavailable")
    for row in resources:
        if not isinstance(row,dict) or not isinstance(row.get("url"),str):continue
        try:u=urlsplit(row["url"])
        except ValueError:continue
        if u.scheme or u.netloc:continue
        path=u.path
        match=re.fullmatch(r"/(?:local/community|hacsfiles)/([A-Za-z0-9_.-]{1,160})/(.+)",path)
        # Never include query strings (possible credentials) or external URLs.
        if not re.fullmatch(r"/[A-Za-z0-9_./-]{1,512}",path) or ".." in path.split("/"):continue
        if match:registered.setdefault(match.group(1),[]).append({"id":row.get("id"),"path":path,"type":row.get("type")})
        else:non_package.append({"id":row.get("id"),"path":path,"type":row.get("type")})
    frontend=[]
    for folder in list_dirs(checked_dir(("www","community"))):
        total=0;files=0
        for i,f in enumerate(folder.iterdir()):
            if i>=3000:fail(413,"Frontend package directory exceeds bounded inventory limit")
            if f.suffix not in {".js",".mjs",".css"}:continue
            try:
                st=f.lstat()
                if stat.S_ISREG(st.st_mode):total+=st.st_size;files+=1
            except OSError:continue
        frontend.append({"package":folder.name,"direct_asset_files":files,"direct_asset_bytes":total,"registered_resources":registered.pop(folder.name,[])})
    result={"custom_integrations":custom,"frontend_packages":frontend,"registered_without_matching_local_package":registered,"other_local_resources":non_package,
            "counts":{"custom_integrations":len(custom),"frontend_packages":len(frontend),"registered_resources":len(resources)},
            "coverage":{"custom_components_present":checked_dir(("custom_components",)) is not None,"community_directory_present":checked_dir(("www","community")) is not None,"loaded_components_available":loaded is not None,"config_entries_available":entries is not None},
            "note":"Installed files, runtime load, configured entries and registration are separate evidence. No usage determination from offline devices, resource names or lack of static references; dynamic/global modules may still be necessary. Directory sizes include direct JS/MJS/CSS assets only."}
    if p.get("include_usage") is True:result["dashboard_usage"]=usage
    return result
