"""Exact Recorder and named logger operations; independent fake HA fixture."""
import hashlib,json
from datetime import datetime,timezone,timedelta
from fastapi import HTTPException
from maintenance_management import Maintenance
from risk_policy import classify

def reject(code,fn,*args):
    try:fn(*args)
    except HTTPException as e:assert e.status_code==code,(e.status_code,e.detail);return
    raise AssertionError('Expected rejection')
now=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)-timedelta(hours=5)
rows=[{'start':(now+timedelta(hours=i)).isoformat(),'sum':float(i*10),'state':float(i*10)} for i in range(3)]
state={'recording':True,'thread_running':True,'migration_in_progress':False};calls=[]
def ws(cmd,**kw):
    calls.append(cmd);name=cmd['type']
    if name=='recorder/info':return {**state,'recording':True}
    if name=='ha_mcp_forge/recorder_enabled':return {'enabled':state['recording']}
    if name=='call_service' and cmd['domain']=='recorder':state['recording']=cmd['service']=='enable';return None
    if name=='call_service' and cmd['domain']=='logger':return None
    if name=='recorder/adjust_sum_statistics':
        for row in rows:
            if row['start']>=cmd['start_time']:row['sum']+=cmd['adjustment']
        return None
    raise AssertionError(cmd)
m=Maintenance(ws=ws,export=lambda p:([dict(x) for x in rows],{'metadata':{'has_sum':True,'statistics_unit_of_measurement':'kWh'}}),backup_details=lambda k:{'backup_id':k,'database_included':k=='valid','date':'2026-12-25','destinations':{'local':{}}},backup_data=lambda *a:'fixture-backup',hash_data=lambda x:hashlib.sha256(json.dumps(x,sort_keys=True).encode()).hexdigest(),audit=lambda *a,**kw:{'event_id':'fixture'},redact=lambda x:x)
def plan(d,c,x):return m.execute(d,c,x,False,True)['plan_hash']
def apply(d,c,x,h):return m.execute(d,c,{**x,'plan_hash':h},True,False)
D='recorder_admin';P='@recorder_plan';A='@recorder_apply'
p={'action':'pause'};h=plan(D,P,p);reject(403,m.execute,D,A,{**p,'plan_hash':h},False,False);assert apply(D,A,p,h)['verified'] and not state['recording'];reject(409,plan,D,P,p)
p={'action':'resume'};assert apply(D,A,p,plan(D,P,p))['verified'] and state['recording']
p={'action':'adjust_sum','statistic_id':'fixture:energy','start_time':rows[1]['start'],'adjustment':5,'unit':'kWh','backup_id':'valid'}
reject(409,plan,D,P,{**p,'backup_id':'missing'});reject(409,plan,D,P,{**p,'unit':'Wh'});reject(422,plan,D,P,{**p,'adjustment':0});h=plan(D,P,p);reject(409,apply,D,A,p,'0'*64)
assert apply(D,A,p,h)['sample_verified'] and [r['sum'] for r in rows]==[0,15,25] and [r['state'] for r in rows]==[0,10,20]
reject(409,apply,D,A,p,h);assert classify('integration',{'domain':D,'command':A,'payload':p})[0]['group']=='destructive'
D='logger_admin';P='@logger_plan';A='@logger_apply';p={'logger':'homeassistant.components.zha','level':'debug'}
reject(422,plan,D,P,{'logger':'root','level':'debug'});assert apply(D,A,p,plan(D,P,p))['status']=='accepted';assert calls[-1]['service_data']=={p['logger']:p['level']}
print('PASS: recorder pause/resume state readback, backup-bound exact sampled sum adjustment, no replay, logger named scope')
