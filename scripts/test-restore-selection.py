"""Selected restore contracts; no production backups or devices are accessed."""
from pathlib import Path
import tempfile,json,hashlib
from fastapi import HTTPException
from native_management import Manager
from risk_policy import classify

def reject(code,fn,*args):
    try:fn(*args)
    except HTTPException as e:assert e.status_code==code,(e.status_code,e.detail);return
    raise AssertionError('Expected rejection')

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);components=['recorder'];calls=[];audits=[];interrupt=False;bad_password=False
    def row(id,date):return {'backup_id':id,'date':date,'name':id,'homeassistant_included':True,'database_included':True,'addons':[{'slug':'core_mqtt'}],'folders':['media','share'],'agents':{'local.agent':{'protected':False,'size':120}},'failed_agent_ids':[],'failed_addons':[],'failed_folders':[]}
    backups={'a':row('a','2026-12-24T12:00:00+00:00'),'b':row('b','2026-12-25T12:00:00+00:00')}
    def request(method,path,**kwargs):assert path=='/api/config';return {'components':components}
    def ws(command,**kwargs):
        kind=command['type'];calls.append(command)
        if kind=='backup/info':return {'state':'idle','agent_errors':{},'backups':list(backups.values())}
        if kind=='backup/details':return {'backup':backups.get(command['backup_id']),'agent_errors':{}}
        if kind=='backup/config/info':return {'config':{'create_backup':{'password':'fixture-key'}}}
        if kind=='backup/can_decrypt_on_download':
            assert command['password']=='fixture-key'
            if bad_password:raise ValueError('bad password')
            return None
        if kind=='supervisor/api':return {'addons':[{'slug':'core_mqtt'}]}
        if kind=='backup/restore':
            assert command['restore_homeassistant'] is False
            if interrupt:raise TimeoutError('restore disconnected')
            return None
        raise AssertionError(command)
    def audit(action,target,status,details,**kw):audits.append((action,status,details));return {'event_id':'fixture'}
    m=Manager(request=request,ws=ws,hash_data=lambda x:hashlib.sha256(json.dumps(x,sort_keys=True).encode()).hexdigest(),audit=audit,root=root,backup=lambda *a:None,check=lambda:{'result':'valid'},protected=lambda *a,**kw:{},inventory=lambda:([],[]),scan=lambda *a:(0,''),redact=lambda x:x,backup_data=lambda *a:None)
    D='backup';P='@restore_selection_plan';A='@restore_selection_apply'
    def plan(p):return m.execute(D,P,p,False,True)['result']
    def apply(p,h):return m.execute(D,A,{**p,'plan_hash':h},True,False)
    p={'backup_id':'a','agent_id':'local.agent','recovery_backup_id':'b','restore_database':True}
    h=plan(p)['plan_hash'];assert 'fixture-key' not in str(plan(p))
    reject(409,apply,p,'0'*64)
    reject(403,m.execute,D,A,{**p,'plan_hash':h},False,False)
    reject(422,plan,{**p,'recovery_backup_id':'a'})
    reject(422,plan,{**p,'restore_homeassistant':True})
    backups['b']['database_included']=False;reject(409,apply,p,h);backups['b']['database_included']=True
    assert apply(p,h)['status']=='accepted';assert calls[-1]['restore_database'] and not calls[-1]['restore_homeassistant']
    interrupt=True;assert apply(p,h)['outcome_unknown'];interrupt=False
    assert {x['group'] for x in classify('integration',{'domain':D,'command':A,'payload':p})}=={'destructive','restart'}
    (root/'.HA_RESTORE').write_text('{}');reject(409,plan,p);(root/'.HA_RESTORE').unlink()
    backups['a']['agents']['local.agent']['protected']=True;h=plan(p)['plan_hash'];bad_password=True;reject(409,apply,p,h);bad_password=False
    assert apply(p,h)['status']=='accepted';assert calls[-1]['password']=='fixture-key' and 'fixture-key' not in json.dumps(audits)
    components.append('hassio');reject(409,plan,p)
    p={'backup_id':'a','agent_id':'local.agent','recovery_backup_id':'b','restore_addons':['core_mqtt'],'restore_folders':['share']}
    assert apply(p,plan(p)['plan_hash'])['status']=='accepted';assert calls[-1]['restore_addons']==['core_mqtt'] and calls[-1]['restore_folders']==['share']
    backups['b']['failed_addons']=[{'slug':'core_mqtt'}];reject(409,plan,p)
    reject(422,plan,{**p,'restore_folders':['ssl']})
    reject(403,plan,{**p,'restore_addons':['local_ha_mcp_forge']})
print('PASS: selected restore coverage, newer backup, platform restrictions, restart policy, encryption key isolation, interruption, exact selection')
