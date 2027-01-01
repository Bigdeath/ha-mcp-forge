"""Contract tests for fixed HAOS app operations (mock Supervisor, no live apps)."""
from unittest.mock import patch
from fastapi import HTTPException
from supervisor_management import Apps
import json,hashlib


def reject(code,fn,*args,**kwargs):
    try:fn(*args,**kwargs)
    except HTTPException as e:assert e.status_code==code,(e.status_code,e.detail);return
    raise AssertionError("Unexpected Supervisor app operation")

state={"core_mqtt":{"slug":"core_mqtt","name":"Fixture MQTT","state":"started","version":"1.0","version_latest":"1.1","available":True,
                    "system_managed":False,"watchdog":False,"auto_update":False,"boot":"auto","options":{"password":"secret-fixture","log_level":"warning","advanced":{"report_interval":30,"password":"nested-secret"}},
                    "schema":[{"name":"password","type":"password","default":"secret-fixture"},{"name":"log_level","type":"string"},{"name":"advanced","type":"schema","schema":[{"name":"report_interval","type":"integer"},{"name":"password","type":"password"}]}]}}
store={"core_new":{"slug":"core_new","name":"Fixture new app","version":"2.0","available":True,"docker_api":False,"installed":False}}
calls=[]
repos={"core":{"slug":"core","name":"Core","source":"core","url":"https://github.com/home-assistant/addons","maintainer":"HA"}}
def ws(msg,**kwargs):
    if msg["type"]=="config/entity_registry/list":return [{"entity_id":"update.fixture_mqtt","platform":"hassio","unique_id":"core_mqtt_version_latest","disabled_by":None}]
    if msg["type"]=="backup/details":return {"backup":{"backup_id":"backup-fixture","addons":[{"slug":"core_mqtt"}],"agent_ids":["local"]},"agent_errors":{}}
    assert msg["type"]=="supervisor/api"
    path=msg["endpoint"];method=msg["method"];calls.append((path,method,msg.get("data")))
    if path=="/store" and method=="get":return {"repositories":list(repos.values()),"addons":list(store.values())}
    if path=="/store/repositories" and method=="post":
        repos["repo_fixture"]={"slug":"repo_fixture","source":msg["data"]["repository"],"name":"Fixture repo"};return {}
    if path=="/store/repositories/repo_fixture" and method=="delete":
        repos.pop("repo_fixture");return {}
    if path=="/store/repositories/repo_fixture/repair" and method=="post":return {}
    if method=="get":
        if path=="/addons":return {"addons":list(state.values())}
        if path=="/store/addons":return {"addons":list(store.values())}
        if path.startswith("/addons/") and path.endswith("/info"):return state[path.split("/")[2]]
        if path.startswith("/store/addons/") and path.endswith("/availability"):return {}
        if path.startswith("/store/addons/"):return store[path.split("/")[3]]
        if path.endswith("/stats"):return {"cpu_percent":2,"memory_usage":20,"arbitrary_secret":"bad"}
    slug=path.split("/")[-2];op=path.split("/")[-1]
    if op=="install":state[slug]={**store[slug],"installed":True,"state":"stopped"};return {"job_id":"test-job"}
    if op=="update":assert msg["data"]["backup"] is True;state[slug]["version"]=state[slug]["version_latest"];return {"job_id":"test-job"}
    if op=="start":state[slug]["state"]="started";return {}
    if op=="stop":state[slug]["state"]="stopped";return {}
    if op=="restart":return {}
    if op=="validate":return {"valid":msg["data"].get("log_level") in ("warning","debug"),"message":"secret-fixture"}
    if op=="options":state[slug].update(msg["data"]);return {}
    if op=="uninstall":assert msg["data"]["remove_config"] is False;state.pop(slug);return {}
    raise AssertionError(msg)

def request(method,path,data=None,**kwargs):
    calls.append((path,method,data))
    if path=="/api/states/update.fixture_mqtt" and method=="GET":
        row=state["core_mqtt"];return {"entity_id":"update.fixture_mqtt","state":"on" if row["version"]!=row["version_latest"] else "off","attributes":{"installed_version":row["version"],"latest_version":row["version_latest"],"in_progress":False}}
    assert method=="POST" and path=="/api/services/update/install" and data=={"entity_id":"update.fixture_mqtt","backup":True};state["core_mqtt"]["version"]=state["core_mqtt"]["version_latest"];return []
def audit(*args,**kwargs):return {"event_id":"20261225T123456.123456Z-abcdef01"}
def hash_data(data):return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
manager=Apps(config=lambda:{"components":["hassio"]},ws=ws,hash_data=hash_data,audit=audit,redact=lambda x:x,
             backup_data=lambda *args:"test-backup",log_tail=lambda slug,lines:"info: one\nerror: password=log-secret",request=request)
def plan(p):return manager.execute("@app_plan",p,False,True)
def apply(p,h,**kw):return manager.execute("@app_apply",{**p,"plan_hash":h,**kw},True,False)
assert manager.execute("@apps",{},False,True)["apps"][0]["slug"]=="core_mqtt"
assert "secret-fixture" not in json.dumps(manager.execute("@app_info",{"slug":"core_mqtt"},False,True))
assert "log-secret" not in json.dumps(manager.execute("@app_logs",{"slug":"core_mqtt"},False,True))
assert manager.execute("@app_stats",{"slug":"core_mqtt"},False,True)=={"cpu_percent":2,"memory_usage":20}
reject(422,plan,{"action":"restart","slug":"../bad"})
reject(404,plan,{"action":"stop","slug":"nonexistent"})
reject(422,plan,{"action":"configure","slug":"core_mqtt","changes":{"network":{}}})
assert manager.execute("@app_info",{"slug":"core_mqtt"},False,True)["editable_options"]=={"log_level":"warning","advanced.report_interval":30}
reject(422,plan,{"action":"configure_options","slug":"core_mqtt","changes":{"password":"new-pass"}})
reject(422,plan,{"action":"configure_options","slug":"core_mqtt","changes":{"log_level":"bad"}})
p={"action":"configure_options","slug":"core_mqtt","changes":{"log_level":"debug"}}
# Validation is a POST to native read-like preview; options are persisted only after apply.
preview=plan(p);assert "secret-fixture" not in json.dumps(preview)
state["core_mqtt"]["options"]["password"]="updated-secret";reject(409,apply,p,preview["plan_hash"])
preview=plan(p);answer=apply(p,preview["plan_hash"]);assert answer["verified"] and answer["app"]["changed_options"]=={"log_level":"debug"}
assert state["core_mqtt"]["options"]["password"]=="updated-secret" and "updated-secret" not in json.dumps(answer)
p={"action":"configure_options","slug":"core_mqtt","changes":{"advanced.report_interval":60}}
assert apply(p,plan(p)["plan_hash"])["verified"]
assert state["core_mqtt"]["options"]["advanced"]=={"report_interval":60,"password":"nested-secret"}
reject(422,plan,{"action":"configure_options","slug":"core_mqtt","changes":{"advanced.password":"no"}})
p={"action":"install","slug":"core_new","version":"2.0"};h=plan(p)["plan_hash"]
reject(403,apply,p,h)
reject(409,apply,p,"0"*64,confirm_third_party_code=True)
assert apply(p,h,confirm_third_party_code=True)["verified"]
p={"action":"start","slug":"core_new"};assert apply(p,plan(p)["plan_hash"])["verified"]
p={"action":"update","slug":"core_mqtt","version":"1.1"}
with patch.object(manager,"ws",side_effect=lambda msg,**kw:[] if msg["type"]=="config/entity_registry/list" else ws(msg,**kw)):
    reject(409,plan,p)
with patch.object(manager,"request",return_value={"entity_id":"update.fixture_mqtt","state":"on","attributes":{"installed_version":"0.9","latest_version":"1.1"}}):
    reject(409,plan,p)
h=plan(p)["plan_hash"];assert plan(p)["update_entity_id"]=="update.fixture_mqtt"
state["core_mqtt"]["version_latest"]="1.2";reject(409,apply,p,h,confirm_third_party_code=True)
state["core_mqtt"]["version_latest"]="1.1";assert apply(p,plan(p)["plan_hash"],confirm_third_party_code=True)["verified"]
assert ("/api/services/update/install","POST",{"entity_id":"update.fixture_mqtt","backup":True}) in calls
assert not any(path=="/store/addons/core_mqtt/update" and method=="post" for path,method,_ in calls)
p={"action":"configure","slug":"core_mqtt","changes":{"watchdog":True}};assert apply(p,plan(p)["plan_hash"])["verified"]
p={"action":"stop","slug":"core_mqtt"};assert apply(p,plan(p)["plan_hash"])["verified"]
p={"action":"uninstall","slug":"core_mqtt","backup_id":"backup-fixture"};assert apply(p,plan(p)["plan_hash"])["verified"]
def repo_plan(p):return manager.execute("@repository_plan",p,False,True)
def repo_apply(p,h,**kw):return manager.execute("@repository_apply",{**p,"plan_hash":h,**kw},True,False)
p={"action":"add","url":"https://github.com/example/forge-fixture"}
h=repo_plan(p)["plan_hash"]
reject(403,repo_apply,p,h)
reject(422,repo_plan,{"action":"add","url":"http://127.0.0.1/secret"})
reject(422,repo_plan,{"action":"add","url":"https://token@github.com/org/repo"})
assert repo_apply(p,h,confirm_third_party_code=True)["verified"]
reject(409,repo_plan,p)
p={"action":"repair","slug":"repo_fixture"}
h=repo_plan(p)["plan_hash"];assert repo_apply(p,h,confirm_third_party_code=True)["status"]=="accepted"
p={"action":"remove","slug":"repo_fixture"}
state["repo_fixture_demo"]={"slug":"repo_fixture_demo","repository":"repo_fixture"}
reject(409,repo_plan,p);state.pop("repo_fixture_demo")
assert repo_apply(p,repo_plan(p)["plan_hash"])["verified"]
with patch.object(manager,"config",return_value={"components":[]}):
    assert manager.execute("@apps",{},False,True)["status"]=="not_available_on_current_ha"
    reject(409,plan,{"action":"stop","slug":"core_new"})
print("PASS: fixed Supervisor app store/lifecycle/settings/logs, no arbitrary route or unknown version, explicit code consent and backup-bound uninstall")
