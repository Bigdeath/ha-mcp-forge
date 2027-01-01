"""Fixed platform management contracts, no real updates or hardware actions."""
import hashlib,json,base64,tempfile,os
from pathlib import Path
from fastapi import HTTPException
from platform_management import Platform,SYSTEM_IDS
from risk_policy import classify

def reject(code,fn,*args):
    try:fn(*args)
    except HTTPException as e:assert e.status_code==code,(e.status_code,e.detail);return
    raise AssertionError('Expected rejection')

components=['hassio','zha','matter','zwave_js','thread']
entities=[{'platform':'hassio','unique_id':uid,'entity_id':'update.fixture_'+k} for k,uid in SYSTEM_IDS.items()]+[{'platform':'other','unique_id':SYSTEM_IDS['core'],'entity_id':'update.impostor'}]
states={k:{'state':'on','attributes':{'installed_version':'1.0','latest_version':'2.0','in_progress':False,'supported_features':1 if k=='supervisor' else 15}} for k in SYSTEM_IDS}
devices=[{'id':'zwave-device','identifiers':[['zwave_js','1-2']],'name':'test zwave','config_entries':['network1']},{'id':'matter-device','identifiers':[['matter','fixture-device']],'name':'test matter','config_entries':['matter1']}]
radio_entries=[{'domain':d,'entry_id':i,'state':'loaded','title':'Fixture'} for d,i in [('zha','zha1'),('zwave_js','network1'),('matter','matter1')]]
rows=[{'dataset_id':'old','network_name':'Fixture A','preferred':True,'network_key':'forbidden'}, {'dataset_id':'new','network_name':'Fixture B','preferred':False,'network_key':'forbidden'}]
backups=[{'backup_id':'fixture-backup','homeassistant_included':True,'agents':{'local':{}},'failed_agent_ids':[]}]
log=[];fail_dispatch=False;parameter_value=1;private_backups=[]
zha_current={"metadata":{"backup_time":"fixture-date"},"network_info":{"channel":15,"pan_id":"1234","extended_pan_id":"abcd","network_key":{"key":"private-network-secret"}},"node_info":{"ieee":"fixture-ieee"}}
zha_saved={**zha_current,"network_info":{**zha_current["network_info"],"channel":20}}

def request(method,path,**kw):
    assert method=='GET';return states[path.removeprefix('/api/states/update.fixture_')]
def ws(cmd,**kw):
    global fail_dispatch,parameter_value,zha_current
    name=cmd['type'];log.append(cmd)
    if name=='config/entity_registry/list':return entities
    if name=='config/device_registry/list':return devices
    if name=='config_entries/get':return radio_entries
    if name=='backup/info':return {'state':'idle','agent_errors':{},'backups':backups}
    if name=='thread/list_datasets':return {'datasets':rows}
    if name=='thread/set_preferred_dataset':
        for row in rows:row['preferred']=row['dataset_id']==cmd['dataset_id']
        return None
    if name=='zha/network/settings':return {'radio_type':'fixture','settings':zha_current}
    if name=='zha/network/backups/list':return [zha_saved]
    if name=='zha/network/backups/create':return {'is_complete':True,'backup':zha_current}
    if name=='zha/network/backups/restore':
        assert cmd["backup"]==zha_saved and not cmd["ezsp_force_write_eui64"]
        zha_current=zha_saved;return {}

    if name=='zha/devices/clusters':return [{'id':6,'endpoint_id':1,'name':'OnOff','type':'in'}]
    if name=='zwave_js/get_config_parameters':return {'value1':{'property':1,'property_key':None,'endpoint':0,'value':parameter_value,'metadata':{'label':'Fixture parameter','description':'fixture','min':0,'max':5,'writeable':True,'readable':True}},'secret':{'property':2,'endpoint':0,'value':1234,'metadata':{'label':'PIN code','writeable':True,'readable':True}}}
    if name=='zwave_js/set_config_parameter':parameter_value=cmd['value'];return {'status':'success'}
    if name=='zha/devices':return [{'ieee':'11:22:33:44:55:66:77:88','name':'fixture','lqi':90,'network_key':'secret-fixture'}]
    if name=='matter/ping_node':return {'192.0.2.1':True,'secret':'redacted'}
    if name=='zwave_js/network_status':return {'controller':{'home_id':123,'firmware_version':'1.0','own_node_id':1,'nodes':[{'node_id':1,'status':'alive','dsk':'forbidden'}]},'client':{'state':'connected','ws_server_url':'ws://secret-fixture'}}
    if name=='zwave_js/node_status':return {'node_id':2,'status':'alive'}
    if name in ('call_service','matter/interview_node','zwave_js/refresh_node_values','zwave_js/rebuild_node_routes'):
        if fail_dispatch:raise TimeoutError('fixture disconnect')
        return None
    raise AssertionError(cmd)

def audit(*a,**kw):return {'event_id':'fixture-event'}
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
m=Platform(config=lambda:{'components':components},request=request,ws=ws,hash_data=digest,audit=audit,redact=lambda x:x,backup_data=lambda *a:private_backups.append(a) or 'fixture-backup')
def read(d,c,p):return m.execute(d,c,p,False,True)
def plan(d,c,p):return read(d,c,p)['plan_hash']
def apply(d,c,p,h):return m.execute(d,c,{**p,'plan_hash':h},True,False)
D='system_updates';P='@system_plan';A='@system_apply'
assert len(read(D,'@system_updates',{})['updates'])==3
p={'component':'core','version':'2.0'};h=plan(D,P,p)
reject(403,m.execute,D,A,{**p,'plan_hash':h},False,False)
reject(409,apply,D,A,p,'0'*64)
states['core']['attributes']['latest_version']='3.0';reject(409,apply,D,A,p,h);states['core']['attributes']['latest_version']='2.0'
assert apply(D,A,p,h)['status']=='accepted';assert log[-1]['target']['entity_id']=='update.fixture_core' and log[-1]['service_data']=={'version':'2.0','backup':True}
fail_dispatch=True;assert apply(D,A,p,h)['outcome_unknown'];fail_dispatch=False
p={'component':'supervisor','version':'2.0'};h=plan(D,P,p);backups.clear();reject(409,apply,D,A,p,h)
backups.append({'backup_id':'fixture-backup','homeassistant_included':True,'agents':{'local':{}},'failed_agent_ids':[]});assert apply(D,A,p,h)['status']=='accepted' and log[-1]['service_data']=={}
components.remove('hassio');assert not read(D,'@system_updates',{})['supported'];reject(409,plan,D,P,p);components.append('hassio')
assert classify('integration',{'domain':D,'command':A,'payload':p})[0]['group']=='updates'
D='radio_network';P='@radio_plan';A='@radio_apply'
# An ignored discovery still appears in the HA components list, but is
# not a loaded controller. Reject before touching the radio command.
radio_entries[0].update(state="not_loaded",source="ignore")
before=len(log);reject(409,read,D,"@radio_status",{"radio":"zha"})
assert all(not cmd["type"].startswith("zha/") for cmd in log[before:])
radio_entries[0].update(state="loaded",source="user")
for radio,payload in [('zha',{}),('matter',{'device_id':'matter-device'}),('zwave_js',{'entry_id':'network1'}),('thread',{})]:
    text=json.dumps(read(D,'@radio_status',{'radio':radio,**payload}));assert 'secret-fixture' not in text and 'forbidden' not in text,text
reject(404,read,D,'@radio_status',{'radio':'matter','device_id':'zwave-device'})
reject(422,plan,D,P,{'radio':'zha','action':'permit_join','seconds':999})
reject(422,plan,D,P,{'radio':'zha','action':'permit_join','seconds':True})
reject(422,plan,D,P,{'radio':'zha','action':'permit_join','install_code':'secret'})
p={'radio':'zha','action':'permit_join','seconds':60};assert apply(D,A,p,plan(D,P,p))['status']=='accepted' and log[-1]['service_data']=={'duration':60}
assert classify('integration',{'domain':D,'command':A,'payload':p})[0]['group']=='security'
p={'radio':'thread','action':'set_preferred','dataset_id':'new'};assert apply(D,A,p,plan(D,P,p))['verified'];reject(409,plan,D,P,p)
p={'radio':'matter','action':'interview','device_id':'matter-device'};assert apply(D,A,p,plan(D,P,p))['status']=='accepted'
p={'radio':'zwave_js','action':'rebuild_routes','device_id':'zwave-device'};assert apply(D,A,p,plan(D,P,p))['status']=='accepted'
assert 'forbidden' not in json.dumps(read(D,'@radio_status',{'radio':'zha','mode':'network'}))
assert 'forbidden' not in json.dumps(read(D,'@radio_status',{'radio':'zha','mode':'backups'}))
assert read(D,'@radio_status',{'radio':'zha','mode':'clusters','ieee':'11:22:33:44:55:66:77:88'})['clusters'][0]['id']==6
p={'radio':'zha','action':'network_backup'};answer=apply(D,A,p,plan(D,P,p));assert answer['verified'] and 'private-network-secret' not in json.dumps(answer) and 'private-network-secret' in json.dumps(private_backups)
selected=read(D,"@radio_status",{"radio":"zha","mode":"backups"})["backups"][0]
assert "private-network-secret" not in json.dumps(selected)
p={"radio":"zha","action":"network_restore","backup_id":selected["backup_id"]}
reject(404,plan,D,P,{**p,"backup_id":"0"*64})
h=plan(D,P,p)
assert classify("integration",{"domain":D,"command":A,"payload":p})[0]["group"]=="destructive"
assert apply(D,A,p,h)["verified"] and zha_current["network_info"]["channel"]==20
assert len(read(D,'@radio_status',{'radio':'zwave_js','mode':'parameters','device_id':'zwave-device'})['parameters'])==1
p={'radio':'zwave_js','action':'set_parameter','device_id':'zwave-device','property':1,'value':3};h=plan(D,P,p)
reject(409,plan,D,P,{**p,'value':9});assert apply(D,A,p,h)['verified'] and parameter_value==3;reject(409,apply,D,A,p,h)
with tempfile.TemporaryDirectory() as work:
    root=Path(work);call_count=0;restored=[]
    def save(kind,entry,row):
        folder=root/kind/entry;folder.mkdir(parents=True,exist_ok=True)
        suffix=len(list(folder.glob("*.json")))+1
        path=folder/("20261226-024500-"+str(suffix).zfill(6)+".json")
        path.write_text(json.dumps(row));path.chmod(0o600)
        return path
    private=base64.b64encode(b"fixture NVM bytes").decode()
    def stream(entry,op,data):
        assert entry=="network1"
        if op=="backup":return private
        assert data==private;restored.append(data);return True
    m.backup_root=root;m.backup=save;m.nvm=stream
    p={"radio":"zwave_js","action":"nvm_backup","entry_id":"network1"}
    answer=apply(D,A,p,plan(D,P,p));assert answer["verified"] and private not in json.dumps(answer)
    ident=answer["backup_id"]
    assert read(D,"@radio_status",{"radio":"zwave_js","mode":"nvm_backups","entry_id":"network1"})["backups"][0]["backup_id"]==ident
    p={"radio":"zwave_js","action":"nvm_restore","entry_id":"network1","backup_id":ident}
    assert classify("integration",{"domain":D,"command":A,"payload":p})[0]["group"]=="destructive"
    answer=apply(D,A,p,plan(D,P,p));assert answer["status"]=="accepted" and not answer["verified"] and restored==[private]
    assert answer["recovery_backup_id"]!=ident
print('PASS: typed system update targets, native backups, version-bound plan, interrupted dispatch, radio status and device ownership, bounded join, verified Thread preference; no credentials')
