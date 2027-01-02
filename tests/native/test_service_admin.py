import base64,json,os,sys,tempfile,threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"api"))
USER="custom-user";PASSWORD="fixture-password";TOKEN="fixture-node-token"
class Service(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        if self.path.startswith("/api/"):
            expect="Basic "+base64.b64encode((USER+":"+PASSWORD).encode()).decode()
            if self.headers.get("Authorization")!=expect:self.send_response(401);self.end_headers();return
            result={"/api/health":{"status":"healthy","version":"2.2.0","services":{"homeAssistant":{"connected":True}}},
                "/api/matter/bridges":[{"id":"only","name":"Fixture","status":"running","filter":{"include":[],"exclude":[]}}]}.get(self.path)
        elif self.path=="/auth/login":result={"type":"credentials"}
        elif self.path=="/flows":
            if self.headers.get("Authorization")!="Bearer "+TOKEN:self.send_response(401);self.end_headers();return
            result={"rev":"test-rev","flows":[{"id":"test","type":"tab"}]}
        else:result=None
        if result is None:self.send_response(404);self.end_headers();return
        raw=json.dumps(result).encode();self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
    def do_POST(self):raise AssertionError("Unexpected mutation")
server=ThreadingHTTPServer(("127.0.0.1",0),Service)
thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
url="http://127.0.0.1:"+str(server.server_port)
try:
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)/"backups";root.mkdir();os.environ.update(BACKUP_ROOT=str(root))
        import service_admin as a
        def fields(**kw):return {"url":url,"username":"","password":"","token":"","keep_credentials":False,
            "allow_write":False,**kw}
        def denied(name,**kw):
            try:a.configure(root,name,fields(**kw))
            except Exception:return
            raise AssertionError("Invalid service setup accepted")
        denied("matter_hub",username=USER,password=PASSWORD,confirm_binding=False)
        denied("matter_hub",username=USER,password="wrong")
        assert not (root.parent/"matter-hub.json").exists()
        assert a.configure(root,"matter_hub",fields(username=USER,password=PASSWORD))["bridge_count"]==1
        saved=(root.parent/"matter-hub.json").read_bytes()
        denied("matter_hub",url="http://192.0.2.1",keep_credentials=True)
        assert (root.parent/"matter-hub.json").read_bytes()==saved
        assert a.configure(root,"matter_hub",fields(keep_credentials=True))["configured"]
        assert a.configure(root,"matter_hub",fields(keep_credentials=True,confirm_binding=True))["configured"]
        denied("matter_hub",url="http://192.0.2.1",username=USER,password=PASSWORD)
        denied("matter_hub",allow_write=True,username=USER,password=PASSWORD)
        denied("nodered")
        assert a.configure(root,"nodered",fields(token=TOKEN,allow_write=True))["node_count"]==1
        cfg=lambda:{"components":["hassio"]}
        def ws(msg):
            assert msg["type"]=="supervisor/api" and msg["method"]=="get"
            if msg["endpoint"]=="/addons":return {"addons":[{"slug":"fixture_zigbee2mqtt","installed":True,"version":"1","state":"started"},{"slug":"fixture_nodered","installed":True,"version":"1","state":"started"}]}
            assert msg["endpoint"]=="/addons/fixture_nodered/info"
            return {"hostname":"fixture-nodered","network":{"1880/tcp":None},"options":{"password":PASSWORD}}

        info=a.inventory(root,cfg,ws);data=json.dumps(info)
        assert PASSWORD not in data and TOKEN not in data and USER not in data
        assert len(info["supervisor_candidates"])==2
        assert next(x for x in info["supervisor_candidates"] if x["service"]=="nodered")["suggested_url"]=="http://fixture-nodered:1880"
        assert info["zigbee2mqtt"]["source"]=="supervisor"
        assert info["connections"]["matter_hub"]["allow_write"] is False and info["connections"]["nodered"]["allow_write"] is True
        assert info["connections"]["nodered"]["package_changes"] is False
        # Private legacy migration is tested only when that deliberately
        # excluded module is present. The native connection and redaction
        # checks above/below always run on the public product.
        from importlib.util import find_spec
        if find_spec("migration") is not None:
            # Move only settings and existing exact scopes through the private
            # migration contract. Source files, previous journal and OAuth remain.
            import migration,image_reads,image_access
            from risk_policy import RiskPolicy
            old_policy=RiskPolicy(root);old_policy.update("host_restart","block")
            image_access._atomic_private_json(root.parent/"image-reads.json",image_reads.validate_policy({"screenshots":["fixture-dashboard"]}))
            a._atomic_json(root.parent/"nodered.json",{**a._old(root,"nodered"),"allow_runtime_control":True})
            definition={"title":"Fixture state query","inputs":{},"steps":[{"id":"test","type":"state","params":{"entity_id":"sensor.fixture","fields":["state"]}}],"outputs":["test"]}
            a._atomic_json(root.parent/"forge-workflows.json",{"test":definition})
            snapshot=migration.export_profile(root,old_policy)
            assert snapshot["connections"]["nodered"]["token"]==TOKEN
            newroot=Path(work)/"native"/"backups";newroot.mkdir(mode=0o700,parents=True)
            target_policy=RiskPolicy(newroot)
            report=migration.import_profile(newroot,target_policy,snapshot)
            assert report["connections"]=={"matter_hub":"verified","nodered":"verified"},report
            assert TOKEN not in json.dumps(report) and PASSWORD not in json.dumps(report)
            assert target_policy.policy_modes()["host_restart"]=="block"
            assert json.loads((newroot.parent/"nodered.json").read_text())["allow_runtime_control"]
            assert (newroot.parent/"nodered.json").stat().st_mode&0o077==0
            assert image_reads.read_policy(newroot.parent/"image-reads.json")["screenshots"]==["fixture-dashboard"]
            assert (root.parent/"matter-hub.json").read_bytes()==saved
            assert not (newroot/"mcp_oauth.sqlite").exists()
            assert report["workflows"]==1 and json.loads((newroot.parent/"forge-workflows.json").read_text())=={"test":definition}
            assert migration.import_profile(newroot,target_policy,snapshot)==report
            print("PASS: verified migration of existing rules, image grants and authenticated external services; old state retained, no OAuth transfer")
        a.disconnect(root,"matter_hub");a.disconnect(root,"nodered")
        assert not a.inventory(root,cfg,ws)["connections"]["matter_hub"]["configured"]
        print("PASS: optional connections, custom username, credential binding, bounded reads, HAOS candidates, local-only removal")
finally:server.shutdown();server.server_close()

# Explicit local log source allowlist, including rotation and negative paths.
from service_admin import log_change,log_sources,log_tail
import re
with tempfile.TemporaryDirectory() as work:
    root=Path(work);backups=root/"backups";backups.mkdir()
    log=root/"service.log";log.write_text("first\nsecret=hidden\nlast\n")
    ident=log_change(backups,"add","","Service",str(log))["id"]
    marker=re.compile("(?i)secret")
    assert log_sources(backups)==[{"id":ident,"name":"Service","available":True}]
    assert log_tail(backups,{"id":ident},lambda s:s,marker)["lines"]==["first","[REDACTED]","last"]
    rotated=root/"service.log.1";log.rename(rotated);log.write_text("new log\n")
    assert log_tail(backups,{"id":ident},lambda s:s,marker)["lines"]==["new log"]
    log.unlink();log.symlink_to(rotated)
    try:log_tail(backups,{"id":ident},lambda s:s,marker)
    except OSError:pass
    else:raise AssertionError("Symlink rotation accepted")
    log.unlink();os.mkfifo(log)
    try:log_tail(backups,{"id":ident},lambda s:s,marker)
    except ValueError:pass
    else:raise AssertionError("FIFO accepted")
    log.unlink();os.link(rotated,log)
    try:log_tail(backups,{"id":ident},lambda s:s,marker)
    except ValueError:pass
    else:raise AssertionError("Hardlink accepted")
    log.unlink();log.write_text("x"*150000+"\nlast\n")
    assert log_tail(backups,{"id":ident},lambda s:s,marker)["truncated"]
    log_change(backups,"remove",ident,"","")
    assert log.exists() and not log_sources(backups)
    try:log_tail(backups,{"id":ident},lambda s:s,marker)
    except PermissionError:pass
    else:raise AssertionError("Revoked log accepted")
    print("PASS: approved log rotation, redaction, bounded read, no symlinks/FIFOs/hardlinks, revocation")

with tempfile.TemporaryDirectory() as work:
    from service_admin import log_candidates,z2m_log_policy,z2m_log_set
    root=Path(work);backups=root/"backups";backups.mkdir();config=root/"config";config.mkdir();share=root/"share";share.mkdir()
    log=config/"home-assistant.log";log.write_text("okay\n")
    z=config/"zigbee2mqtt"/"log"/"2027-01-01";z.mkdir(parents=True);historic=z/"log.log";historic.write_text("older\n")
    (config/"secret.log").write_text("no");(config/"linked.log").symlink_to(log);(config/"outside").symlink_to(root);(config/"note.txt").write_text("not a log")
    (share/"extra.log").write_text("extra\n");(config/".hidden").mkdir();(config/".hidden"/"internal.log").write_text("no")
    files=log_candidates(backups,config,share)["files"]
    assert {row["path"] for row in files} >= {str(log),str(historic),str(share/"extra.log")}
    assert all(not any(x in row["path"] for x in ("secret.log","linked.log",".hidden","note.txt","outside")) for row in files)
    assert not log_sources(backups)
    ident=log_change(backups,"add","","Main",str(log))["id"]
    assert all(row["path"]!=str(log) for row in log_candidates(backups,config,share)["files"])
    log_change(backups,"disable",ident,"","")
    assert not log_sources(backups) and log_sources(backups,admin=True)[0]["enabled"] is False
    try:log_tail(backups,{"id":ident},lambda s:s,re.compile("secret"))
    except PermissionError:pass
    else:raise AssertionError("Disabled source returned log")
    assert log_change(backups,"enable",ident,"","")["id"]==ident
    assert log_tail(backups,{"id":ident},lambda s:s,re.compile("secret"))["lines"]==["okay"]
    assert z2m_log_policy(backups)=={"history":True,"live":True}
    assert z2m_log_set(backups,"live",False)=={"history":True,"live":False}
    assert z2m_log_set(backups,"history",False)=={"history":False,"live":False}
    assert z2m_log_set(backups,"live",True)=={"history":False,"live":True}
    print("PASS: bounded admin log selection, no implicit approval, independent saved/live policy and disable/re-enable")
