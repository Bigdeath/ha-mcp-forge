#!/usr/bin/env python3
"""Native HA management protocol tests; fixture never contacts actual HA."""
import hashlib,json,os,tempfile
from pathlib import Path
from unittest.mock import patch
from fastapi import HTTPException
with tempfile.TemporaryDirectory() as work:
    root=Path(work);conf=root/'config';conf.mkdir();backup=root/'backups';backup.mkdir()
    os.environ.update(CONFIG_ROOT=str(conf),BACKUP_ROOT=str(backup),HA_URL='http://ha.invalid:8123',HA_TOKEN='test-only-token',API_KEY='test-only-api-key',MCP_SERVER_ID='native-management-test')
    import app as api
    from native_management import Manager
    from datetime import datetime
    event={'summary':'Fixture appointment','start':'2027-01-03T10:00:00+01:00','end':'2027-01-03T11:00:00+01:00'}
    entries=[];blueprints={};calls=[];audits=[]
    def request(method,path,**kwargs):
        assert method=='GET'
        if path=='/api/states/calendar.test':return {'attributes':{'supported_features':7}}
        if path=='/api/calendars/calendar.test':return [dict(x) for x in entries]
        raise AssertionError(path)
    def ws(command,**kwargs):
        kind=command['type'];calls.append(kind)
        if kind.startswith('calendar/event/'):
            action=kind.rsplit('/',1)[1]
            if action=='delete':entries[:]=[e for e in entries if e['uid']!=command['uid']]
            else:
                value=dict(command['event']);value['start']=value.pop('dtstart');value['end']=value.pop('dtend');value['uid']=command.get('uid','fixture-uid')
                if action=='update':entries[:]=[e for e in entries if e['uid']!=value['uid']]
                entries.append(value)
            return None
        if kind=='blueprint/list':return dict(blueprints)
        if kind=='blueprint/save':
            path=conf/'blueprints'/command['domain']/command['path'];path.parent.mkdir(parents=True,exist_ok=True);path.write_text(command['yaml'])
            blueprints[command['path']]={'metadata':{'name':'Fixture blueprint','domain':command['domain']}}
            return {'overrides_existing':command['allow_override']}
        if kind=='blueprint/delete':
            (conf/'blueprints'/command['domain']/command['path']).unlink();del blueprints[command['path']];return None
        if kind=='backup/info':return {'backups':[{'backup_id':'fixture-backup'}],'agent_errors':{},'state':'idle'}
        if kind=='backup/config/info':return {'config':{'automatic_backups_configured':True,'create_backup':{'agent_ids':['local'],'password':'backup-test-password','include_database':True}}}
        if kind=='backup/generate_with_automatic_settings':return {'backup_id':'new-backup'}
        if kind=='backup/details':return {'backup':{'backup_id':'fixture-backup','name':'Fixture','password':'private-test-password'},'agent_errors':{}}
        raise AssertionError(command)
    def audit(action,target,status,details,**kw):
        audits.append((action,status));return {'event_id':'20261225T123456.123456Z-abcdef01'}
    mgr=Manager(request=request,ws=ws,hash_data=api.config_hash,audit=audit,root=conf,backup=api.backup_file,
                check=lambda:{'result':'valid'},protected=api._yaml_protected_blocks,inventory=api._yaml_path_inventory,
                scan=api._scan_yaml_literal,redact=api._redact_sensitive)
    def plan(domain,kind,p):return mgr.execute(domain,kind,p,False,True)['result']
    def apply(domain,kind,p,h):return mgr.execute(domain,kind,{**p,'plan_hash':h},True,False)
    def reject(expected,fn,*args):
        try:fn(*args)
        except HTTPException as e:assert e.status_code==expected,(e.status_code,e.detail)
        else:raise AssertionError('unexpected successful request')
    p={'action':'create','entity_id':'calendar.test','event':event}
    create=plan('calendar','@event_plan',p);assert calls==[]
    reject(409,apply,'calendar','@event_apply',p,'0'*64)
    reject(403,mgr.execute,'calendar','@event_apply',{**p,'plan_hash':create['plan_hash']},False,False)
    assert apply('calendar','@event_apply',p,create['plan_hash'])['verified']
    assert entries[0]['summary']==event['summary']
    p={'action':'update','entity_id':'calendar.test','uid':'fixture-uid','window_start':'2027-01-03T00:00:00+01:00','window_end':'2027-01-04T00:00:00+01:00','event':{'summary':'Edited fixture'}}
    change=plan('calendar','@event_plan',p);assert change['event']['start']==event['start']
    assert apply('calendar','@event_apply',p,change['plan_hash'])['verified']
    p.pop('event');p['action']='delete'
    delete=plan('calendar','@event_plan',p)
    entries[0]['summary']='External edit';reject(409,apply,'calendar','@event_apply',p,delete['plan_hash'])
    delete=plan('calendar','@event_plan',p)
    assert apply('calendar','@event_apply',p,delete['plan_hash'])['verified'] and entries==[]
    reject(422,plan,'calendar','@event_plan',{'action':'create','entity_id':'calendar.test','event':{'summary':'x','start':'2027-01-03T10:00:00','end':'2027-01-03T11:00:00'}})
    reject(422,plan,'calendar','@event_plan',{'action':'create','entity_id':'light.test','event':event})
    text='''blueprint:
  name: Fixture blueprint
  domain: automation
  input:
    trigger_entity:
      name: Trigger
      selector:
        entity: {}
triggers:
  - trigger: state
    entity_id: !input trigger_entity
actions:
  - action: light.turn_off
    target:
      entity_id: light.fixture
'''
    # Bounded import of public sources only, never HA includes or arbitrary hosts.
    import httpx
    real_client=httpx.Client
    def transport(req):
        assert req.headers.get('authorization') is None
        if req.url.host=='raw.githubusercontent.com':return httpx.Response(200,stream=httpx.ByteStream(text.encode()))
        assert req.url.host=='community.home-assistant.io'
        return httpx.Response(200,stream=httpx.ByteStream(json.dumps({'post_stream':{'posts':[{'cooked':'<code class="lang-yaml">'+text+'</code>'}]}}).encode()))
    with patch('httpx.Client',side_effect=lambda **kw:real_client(transport=httpx.MockTransport(transport),**kw)):
        result=plan('blueprint','@blueprint_import',{'url':'https://github.com/example/repo/blob/main/fixture.yaml'})
        assert result['yaml']==text and result['path']=='example/repo/fixture.yaml' and not result['exists']
        result=plan('blueprint','@blueprint_import',{'url':'https://community.home-assistant.io/t/fixture/1234'})
        assert result['yaml']==text and result['path']=='community/fixture-1234.yaml'
    for url in ('http://127.0.0.1/fixture.yaml','https://github.com@127.0.0.1/fixture.yaml','https://raw.githubusercontent.com/example/repo/../secrets.yaml','https://raw.githubusercontent.com/example/repo/main/fixture.yaml?token=x'):
        reject(422,plan,'blueprint','@blueprint_import',{'url':url})
    with patch('httpx.Client',side_effect=lambda **kw:real_client(transport=httpx.MockTransport(lambda req:httpx.Response(200,stream=httpx.ByteStream(text.replace('light.fixture','!include secrets.yaml').encode()))),**kw)):
        reject(422,plan,'blueprint','@blueprint_import',{'url':'https://github.com/example/repo/blob/main/fixture.yaml'})
    p={'action':'create','domain':'automation','path':'forge/fixture.yaml','yaml':text}
    preview=plan('blueprint','@blueprint_plan',p)
    assert apply('blueprint','@blueprint_apply',p,preview['plan_hash'])['verified']
    reject(403,plan,'blueprint','@blueprint_plan',{**p,'path':'forge/unsafe.yaml','yaml':text.replace('light.turn_off','shell_command.bad')})
    reject(422,plan,'blueprint','@blueprint_plan',{**p,'path':'../escape.yaml'})
    reject(422,plan,'blueprint','@blueprint_plan',{**p,'path':'forge/secret.yaml','yaml':text.replace('light.fixture','!secret private')})
    p['action']='update';p['yaml']=text.replace('light.fixture','light.changed')
    preview=plan('blueprint','@blueprint_plan',p)
    assert apply('blueprint','@blueprint_apply',p,preview['plan_hash'])['backup_created']
    p.pop('yaml');p['action']='delete'
    (conf/'automations.yaml').write_text('use_blueprint:\n  path: forge/fixture.yaml\n')
    reject(409,plan,'blueprint','@blueprint_plan',p)
    (conf/'automations.yaml').unlink();preview=plan('blueprint','@blueprint_plan',p)
    assert apply('blueprint','@blueprint_apply',p,preview['plan_hash'])['verified']
    p={'action':'create'};preview=plan('backup','@backup_plan',p)
    assert preview['existing_backup_count']==1 and 'backup-test-password' not in str(preview)
    answer=apply('backup','@backup_apply',p,preview['plan_hash']);assert answer['status']=='accepted' and not answer['verified']
    result=plan('backup','@restore_plan',{'backup_id':'fixture-backup'})
    assert not result['restore_execution_available'] and 'private-test-password' not in str(result) and 'backup/restore' not in calls
    assert 'blueprint/save' in calls and 'calendar/event/create' in calls and all(s in {'dispatching','verified','accepted'} for _,s in audits)
    print('PASS: calendar create/update/delete readback, stale window rejection, blueprint native create/update/delete/reference guard, backup creation acknowledgment and restore preview')

# Protected-condition changes are a separate narrowly defined approved route.
from copy import deepcopy
from risk_policy import classify
base={"sequence":[{"condition":"template","value_template":"{{ false }}"},{"action":"{{ target_service }}","target":{"entity_id":"input_boolean.test"}}]}
approved=deepcopy(base);approved["sequence"][0]["value_template"]="{{ true }}"
assert Manager._conditional_review(base,approved)==[{"path":"/sequence/0/value_template","before":"{{ false }}","after":"{{ true }}"}]
for modified in (
    {"sequence":[*base["sequence"],{"action":"light.turn_on"}]},
    {"sequence":[approved["sequence"][0],{"action":"shell_command.bad"}]},
    {"sequence":[{"condition":"template","value_template":"{{ password }}"},base["sequence"][1]]},
    {"sequence":[approved["sequence"][0],{"action":"{{ target_service }}","target":{"entity_id":"switch.test"}}]},
):
    reject(403,Manager._conditional_review,base,modified)
body={"domain":"script","command":"@config_apply","payload":{"action":"update","review_protected_conditions":True,"config_key":"fixture","plan_hash":"a"*64},"confirm_write":True}
assert classify("integration",body)==[{"group":"destructive","kind":"protected_condition_update","targets":["fixture"]}]
reject(403,lambda:api._integration_execute("script","@config_apply",body["payload"],confirm_write=True))
print("PASS: protected condition review restricts changed fields and requires exact critical-policy authorization")

# A generic notification retry, not a fixture_primary-specific name or a UI-selector
# allowlist. The instruction is automatically ordinary only with a finite
# recipient-list equality and unchanged bounded executable steps.
guard="(reminder_tag == 'daily_reminder' and destinations == ['notify.fixture_phone'])"
old_guard="{{ reminder_tag == 'other_reminder'\n   and original_flag }}"
old_until="{{ wait.completed or repeat.index >= 4 or\n   old_answered }}"
old_log="{{ not wait.completed and\n   not old_answered }}"
notification_action={"action":"{{ delivery_service }}","continue_on_error":True,"data":{"title":"{{ title }}","message":"{{ text }}","data":"{{ dict(push_daten, confirmation=true) }}"}}
cfg={"sequence":[{"if":[{"condition":"template","value_template":old_guard}],
    "then":[{"repeat":{"for_each":"{{ destinations }}","sequence":[{"variables":{"delivery_service":"{{ repeat.item }}"}},
        {"repeat":{"sequence":[notification_action,{"wait_for_trigger":[{"trigger":"event","event_type":"mobile_app_notification_received"}],"timeout":{"seconds":12},"continue_on_timeout":True}],"until":[{"condition":"template","value_template":old_until}]}},
        {"if":[{"condition":"template","value_template":old_log}],"then":[{"action":"system_log.write","data":{"message":"receipt not confirmed"}}]}]}}],
    "else":[{"repeat":{"for_each":"{{ destinations }}","sequence":[{"action":"{{ repeat.item }}","data":{"message":"{{ text }}"}}]}}]}]}
desired=deepcopy(cfg);branch=desired["sequence"][0];branch["if"][0]["value_template"]="{{ (reminder_tag == 'other_reminder' and original_flag) or "+guard+" }}"
seq=branch["then"][0]["repeat"]["sequence"]
seq[1]["repeat"]["until"][0]["value_template"]="{{ wait.completed or repeat.index >= 4 or ("+guard+" and daily_answered) or (not "+guard+" and old_answered) }}"
seq[2]["if"][0]["value_template"]="{{ not wait.completed and (("+guard+" and not daily_answered) or (not "+guard+" and not old_answered)) }}"
changes=Manager._conditional_review(cfg,desired)
assert Manager._ordinary_notification_conditions(cfg,desired,changes),changes
# Selector options alone, arbitrary service expressions, escaping variables,
# unbounded retries, or unrelated condition changes never earn an exemption.
bad=deepcopy(desired);bad["sequence"][0]["if"][0]["value_template"]="{{ reminder_tag == 'other_reminder' or reminder_tag == 'daily_reminder' }}"
assert not Manager._ordinary_notification_conditions(cfg,bad,Manager._conditional_review(cfg,bad))
bad_old=deepcopy(cfg);bad_new=deepcopy(desired)
for value in (bad_old,bad_new):value["sequence"][0]["then"][0]["repeat"]["sequence"][1]["repeat"]["sequence"][0]["action"]="{{ uncontrolled_service }}"
assert not Manager._ordinary_notification_conditions(bad_old,bad_new,Manager._conditional_review(bad_old,bad_new))
bad_old=deepcopy(cfg);bad_new=deepcopy(desired)
for value in (bad_old,bad_new):value["sequence"].append({"action":"{{ delivery_service }}"})
assert not Manager._ordinary_notification_conditions(bad_old,bad_new,Manager._conditional_review(bad_old,bad_new))
bad=deepcopy(desired);bad["sequence"][0]["then"][0]["repeat"]["sequence"][1]["repeat"]["until"][0]["value_template"]="{{ wait.completed }}"
assert not Manager._ordinary_notification_conditions(cfg,bad,Manager._conditional_review(cfg,bad))
bad_old=deepcopy(cfg);bad_new=deepcopy(desired)
for value in (bad_old,bad_new):value["sequence"][0]["then"][0]["repeat"]["sequence"][2]["then"][0]["action"]="shell_command.irreversible"
assert not Manager._ordinary_notification_conditions(bad_old,bad_new,Manager._conditional_review(bad_old,bad_new))
assert api._ordinary_test_run({"actions":[{"action":"light.turn_on","target":{"entity_id":"light.fixture"}}]})
assert not api._ordinary_test_run({"actions":[{"action":"light.turn_on","target":{"area_id":"all"}}]})
assert not api._ordinary_test_run({"actions":[{"action":"notify.fixture","data":{"message":"command_broadcast_intent"}}]})
assert not api._ordinary_test_run({"actions":[{"action":"switch.turn_off","target":{"entity_id":"switch.fixture"}}]})
print("PASS: finite notification recipient scope, bounded retries, unchanged actions; unknown dynamic actions stay critical")
bad_old=deepcopy(cfg);bad_new=deepcopy(desired)
for value in (bad_old,bad_new):value["sequence"].append({"action":"shell_command.irreversible"})
assert not Manager._ordinary_notification_conditions(bad_old,bad_new,Manager._conditional_review(bad_old,bad_new))
bad_old=deepcopy(cfg);bad_new=deepcopy(desired)
for value in (bad_old,bad_new):value["sequence"].append({"variables":{"destinations":["shell_command.bad"]}})
assert not Manager._ordinary_notification_conditions(bad_old,bad_new,Manager._conditional_review(bad_old,bad_new))
