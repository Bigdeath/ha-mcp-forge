"""Local OAuth inventory, revocation and inactive registration cleanup."""
import sqlite3,sys,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"api"))
from oauth_admin import _client_handle,oauth_client_inventory,oauth_client_policy,oauth_client_read_only,set_oauth_client_profile,revoke_oauth_client,remove_inactive_oauth_client
from telemetry import event_metadata

with tempfile.TemporaryDirectory() as work:
    root=Path(work);db=root/"mcp_oauth.sqlite";now=int(time.time())
    with sqlite3.connect(db) as c:
        c.executescript('''CREATE TABLE clients(client_id TEXT PRIMARY KEY,redirects TEXT,created INTEGER);
        CREATE TABLE grants(secret_hash TEXT PRIMARY KEY,kind TEXT,client_id TEXT,expires INTEGER);
        CREATE TABLE logins(login_id TEXT PRIMARY KEY,client_id TEXT,expires INTEGER);
        CREATE TABLE login_attempts(login_id TEXT PRIMARY KEY,attempts INTEGER);
        CREATE TABLE token_families(secret_hash TEXT PRIMARY KEY,client_id TEXT);
        CREATE TABLE forge_native_keys(client_id TEXT PRIMARY KEY,signing_key TEXT);
        CREATE TABLE forge_channel_clients(client_id TEXT PRIMARY KEY);''')
        for name in ('active','old','refresh','pending','newlogin'):
            c.execute('INSERT INTO clients VALUES(?,?,?)',(name,'https://'+name+'.example/callback',now))
        for name,kind,expiry in [('active','access',now+60),('refresh','refresh',now+60),('pending','code',now+60),('old','access',now-60)]:
            c.execute('INSERT INTO grants VALUES(?,?,?,?)',(name,kind,name,expiry))
        c.execute('INSERT INTO logins VALUES(?,?,?)',('login','newlogin',now+60))
        c.execute('INSERT INTO forge_native_keys VALUES(?,?)',('old','never-return'))
    rows={r['provider']:r for r in oauth_client_inventory(root)}
    assert rows['refresh.example']['refresh_grants']==1 and rows['pending.example']['pending_grants']==1 and rows['newlogin.example']['pending_grants']==1
    assert not oauth_client_read_only(root,"active")
    p=set_oauth_client_profile(root,_client_handle("active"),"Fixture display",True)
    assert p["read_only"] and oauth_client_read_only(root,"active") and not oauth_client_read_only(root,"refresh")
    assert next(r for r in oauth_client_inventory(root) if r["client"]==p["client"])["label"]=="Fixture display"
    set_oauth_client_profile(root,_client_handle("active"),"Limited",True,["sensor.test"])
    assert oauth_client_policy(root,"active")=={"read_only":True,"entities":["sensor.test"]}
    try:set_oauth_client_profile(root,_client_handle("active"),"Limited",False)
    except ValueError:pass
    else:raise AssertionError("Legacy admin save cleared scope")
    set_oauth_client_profile(root,_client_handle("active"),"Fixture display",False,[])
    assert not oauth_client_read_only(root,"active")
    for name in ('active','refresh','pending','newlogin'):
        try:remove_inactive_oauth_client(root,_client_handle(name))
        except ValueError:pass
        else:raise AssertionError('Live registration removed')
    assert remove_inactive_oauth_client(root,_client_handle('old'))['removed']
    assert len(oauth_client_inventory(root))==4
    assert revoke_oauth_client(root,_client_handle('active'))['revoked_grants']==1
    assert remove_inactive_oauth_client(root,_client_handle('active'))['removed']
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT COUNT(*) FROM forge_native_keys').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM grants').fetchone()[0]==2
    meta=event_metadata({'method':'tools/call','params':{'name':'ha_read_batch','arguments':{'body':{'requests':[{'type':'state','entity_id':'light.test'},{'type':'state','q':'secret-test'},{'type':'secret-test'},{'type':{'secret':'test'}}]}}}},{'ha_read_batch'},{'ha_read_batch'})
    assert '2 × state' in meta['operation'] and '2 × other' in meta['operation'] and 'secret-test' not in str(meta)
# Tokens overlapping in a refresh are one login if they share the family.
with tempfile.TemporaryDirectory() as work:
    root=Path(work);db=root/"mcp_oauth.sqlite";now=int(time.time())
    with sqlite3.connect(db) as c:
        c.executescript("""CREATE TABLE clients(client_id TEXT PRIMARY KEY,redirects TEXT,created INTEGER);CREATE TABLE grants(secret_hash TEXT PRIMARY KEY,kind TEXT,client_id TEXT,resource TEXT,expires INTEGER);CREATE TABLE logins(login_id TEXT PRIMARY KEY,client_id TEXT,expires INTEGER);CREATE TABLE token_families(secret_hash TEXT PRIMARY KEY,family TEXT,client_id TEXT,resource TEXT,expires INTEGER,spent INTEGER);CREATE TABLE forge_native_keys(client_id TEXT PRIMARY KEY,signing_key TEXT);CREATE TABLE forge_channel_clients(client_id TEXT PRIMARY KEY);""")
        c.execute("INSERT INTO clients VALUES(?,?,?)",("client","https://ha.example/callback",now))
        c.execute("INSERT INTO forge_native_keys VALUES(?,?)",("client","never-show"))
        for ident,kind,family in [("access1","access","one"),("access2","access","one"),("refresh1","refresh","one"),("access3","access","two"),("legacy","access",None)]:
            c.execute("INSERT INTO grants VALUES(?,?,?,?,?)",(ident,kind,"client","resource",now+120))
            if family:c.execute("INSERT INTO token_families VALUES(?,?,?,?,?,0)",(ident,family,"client","resource",now+120))
    row=oauth_client_inventory(root)[0]
    assert row["access_grants"]==4 and row["session_count"]==2 and row["unassigned_tokens"]==1 and row["client_kind"]=="ha_forge",row
    assert "never-show" not in str(row) and "access1" not in str(row)
# Exercise the exact audit projection in isolation; raw text and credentials
# must not appear in the detail view even if present in older audit records.
import ast,re
source=Path(__file__).resolve().parents[2]/"api/app.py"
fn=next(n for n in ast.parse(source.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=="admin_activity_audit")
ref="20261225T010539.043649Z-571ac660"
fixture={"event_id":ref,"action":"service_call","target":"light.turn_on","status":"success","details":{"target":{"entity_id":["light.kitchen","invalid secret"]},"service_data":{"brightness_pct":50,"description":"private-note","password":"secret-password","message":"private-message","value":"private-text"}}}
ns={"Any":__import__("typing").Any,"re":re,"json":__import__("json"),"SENSITIVE_KEYWORDS":{"password","token","secret","api_key","authorization"},"_read_audit_event":lambda event:fixture,"_redact_known_secrets":lambda value:value}
redactor=next(n for n in ast.parse(source.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=="_redact_sensitive")
exec(compile(ast.Module(body=[redactor],type_ignores=[]),str(source),"exec"),ns)
exec(compile(ast.Module(body=[fn],type_ignores=[]),str(source),"exec"),ns)
audit=ns["admin_activity_audit"](ref)
assert audit["entity_ids"]==["light.kitchen"] and audit["parameters"]=={"brightness_pct":50} and "description" in audit["changed_fields"]
assert audit["audit_details"]["service_data"]["description"]=="private-note" and audit["audit_details"]["service_data"]["message"]=="private-message"
assert "secret-password" not in str(audit) and audit["audit_details"]["service_data"]["password"]=="***REDACTED***"
fixture["details"]["service_data"]["description"]="OAuth token is an estimate.\napi_key: test-credential-1234567\nBearer sample-secret-token"
audit=ns["admin_activity_audit"](ref)
assert "OAuth token is an estimate." in str(audit) and "test-credential-1234567" not in str(audit) and "sample-secret-token" not in str(audit)
# Verify nonmatching audit lines are not JSON-decoded and coincidental IDs in
# another field cannot select the wrong event.
with tempfile.TemporaryDirectory() as work:
    audit_file=Path(work)/"audit.jsonl"
    with audit_file.open("wb") as stream:
        for i in range(1000):stream.write((ns["json"].dumps({"event_id":"unrelated-"+str(i),"details":"x"*512})+"\n").encode())
        stream.write((ns["json"].dumps({"event_id":"other","details":ref})+"\n").encode())
        stream.write((ns["json"].dumps({"event_id":ref,"details":"wanted"})+"\n").encode())
    counter=[];original_json=ns["json"]
    class CountingJSON:
        JSONDecodeError=original_json.JSONDecodeError
        @staticmethod
        def loads(line):counter.append(1);return original_json.loads(line)
    read_audit=next(n for n in ast.parse(source.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=="_read_audit_event")
    read_ns={"Any":__import__("typing").Any,"AUDIT_FILE":audit_file,"json":CountingJSON}
    exec(compile(ast.Module(body=[read_audit],type_ignores=[]),str(source),"exec"),read_ns)
    assert read_ns["_read_audit_event"](ref)["details"]=="wanted" and len(counter)==2
    assert read_ns["_read_audit_event"]("unknown") is None and len(counter)==2
# Stable telemetry pages retain all matching records under concurrent inserts.
from telemetry import TelemetryStore
with tempfile.TemporaryDirectory() as work:
    store=TelemetryStore(Path(work)/"telemetry.sqlite");store.start()
    stamp=int(time.time()*1000);client="a"*20;other="b"*20
    def row(i,who=client,access="read",result="ok"):
        return (stamp+i,who,"tools/call","ha_read_batch",access,result,200,1,1,1,'["sensor.test"]',"literal_%" if i==3 else "state",None,None)
    with sqlite3.connect(store.path) as c:
        for i in range(120):store._insert(c,row(i,other if i%2 else client,"write" if i%3==0 else "read","error" if i==3 else "ok"))
    first=store.activity_page(50);assert len(first["items"])==50 and first["total_matching"]==120 and first["next_before_id"] is not None
    with sqlite3.connect(store.path) as c:store._insert(c,row(121))
    second=store.activity_page(50,first["next_before_id"]);third=store.activity_page(50,second["next_before_id"])
    all_ids=[x["id"] for p in (first,second,third) for x in p["items"]];assert len(all_ids)==len(set(all_ids))==120 and third["next_before_id"] is None
    assert store.activity_page(50,client=other)["total_matching"]==60
    assert store.activity_page(50,access="error",query="literal_%")["total_matching"]==1
    assert store.activity_page(50,query="literal_?")["total_matching"]==0
    for invalid in (0,-1,2**63,True):
        try:store.activity_page(before_id=invalid)
        except ValueError:pass
        else:raise AssertionError("Invalid cursor accepted")
    assert store.snapshot(include_recent=False)["recent"]==[] and store.snapshot()["recent"]
    # Real local-day boundary and current-month aggregate; no prior-day values
    # in the last-ten sample, even for requests just before UTC midnight.
    from unittest.mock import patch
    from datetime import datetime, timezone
    def ts(text):return int(datetime.fromisoformat(text).timestamp()*1000)
    latency_store=TelemetryStore(Path(work)/"latency.sqlite");latency_store.start()
    with sqlite3.connect(latency_store.path) as c:
        def measurement(when,duration):
            v=list(row(0));v[0]=ts(when);v[7]=duration;latency_store._insert(c,tuple(v))
        measurement("2026-12-27T22:59:00+00:00",900)
        for n in range(12):measurement(f"2026-12-27T23:{n:02d}:00+00:00",n+1)
    with patch("telemetry.time.time",return_value=ts("2026-12-28T00:01:00+00:00")/1000):
        metrics=latency_store.snapshot(include_recent=False,time_zone="Europe/Berlin");latency=metrics["latency"]
        assert metrics["rates"]["day"]==12 and metrics["rates"]["week"]==12 and metrics["rates"]["month"]==13,metrics["rates"]
        assert latency["today_last10"]=={"count":10,"mean":7.5},latency
        assert latency["month"]["count"]==13 and abs(latency["month"]["mean"]-978/13)<1e-8,latency
    with patch("telemetry.time.time",return_value=ts("2026-12-29T00:01:00+00:00")/1000):
        assert latency_store.snapshot(time_zone="Europe/Berlin")["latency"]["today_last10"]=={"count":0,"mean":None}
    latency_store.stop()
    assert store.activity_request(first["items"][0]["id"])["request"] is None
    msg={'method':'tools/call','params':{'name':'ha_read_batch','arguments':{'body':{'requests':[{'type':'integration','domain':'forge_knowledge','command':'@knowledge_list','payload':{'q':'PRIVATE_SECRET','limit':10}},{'type':'state','entity_id':'sensor.fixture'}]}}}}
    detail=event_metadata(msg,{'ha_read_batch'},{'ha_read_batch'})['request_details']
    assert detail['requests'][0]['domain']=='forge_knowledge' and detail['requests'][0]['command']=='@knowledge_list' and detail['requests'][1]['entity_id']=='sensor.fixture'
    assert detail['requests'][0]['payload_selectors']['omitted_fields']==['q'] and 'PRIVATE_SECRET' not in str(detail)
    from telemetry import _request_details,MAX_REQUEST_DETAILS
    import json
    ids=["sensor."+"x"*110+str(i) for i in range(40)]
    huge={"entity_ids":ids,"target":{"entity_id":ids},"payload":{"entity_ids":ids},"requests":[{"type":"state","entity_ids":ids}]*150}
    bounded=_request_details(huge);assert len(json.dumps(bounded,separators=(",",":")))<=MAX_REQUEST_DETAILS and bounded["request_count"]==150 and bounded["omitted_requests"]>0

    import json
    with sqlite3.connect(store.path) as c:store._insert(c,(*row(122),json.dumps(detail)))
    listed=store.activity_page(10,query='@knowledge_list')['items'][0];assert listed['has_request_details'] and 'request_details' not in listed
    assert store.activity_request(listed['id'])['request']==detail
    for invalid in (False,0,-1,'1',2**63):
        try:store.activity_request(invalid)
        except ValueError:pass
        else:raise AssertionError('Invalid activity ID accepted')
    store.stop()
    # Simulate the old schema; startup adds the optional detail column without rewriting entries.
    with sqlite3.connect(store.path) as c:c.execute('ALTER TABLE recent DROP COLUMN request_details')
    store.start();assert len(store.activity_page(100)['items'])==100
    assert not store.activity_page(1)['items'][0]['has_request_details'];store.stop()
print('PASS: local client isolation, audit metadata and lookup, complete bounded activity pagination with literal search and stable cursors')
