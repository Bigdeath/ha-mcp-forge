#!/usr/bin/env python3
"""Exact installed update vs new install, actor/boot/repair-bound HA restart."""
import copy,os,tempfile
from pathlib import Path
from unittest.mock import patch

with tempfile.TemporaryDirectory() as work:
    root=Path(work);config=root/'config';config.mkdir();backups=root/'backups';backups.mkdir()
    pkg=config/'custom_components/example';pkg.mkdir(parents=True);(pkg/'manifest.json').write_text('{}')
    os.environ.update(CONFIG_ROOT=str(config),BACKUP_ROOT=str(backups),HA_URL='http://ha.invalid:8123',HA_TOKEN='fake-test-token',API_KEY='fake-test-key',MCP_SERVER_ID='fixture')
    import app as api
    policy=api.activate_critical_policy();policy.update('updates','allow');policy.update('installations','block');policy.update('restart','block');policy.set_restart_after_update(True)
    api.app.state.native_boot_id='a'*64
    installed={'id':'42','full_name':'example/integration','domain':'example','category':'integration','installed':True,'installed_version':'v1.0','available_version':'v2.0','custom':True,'local_path':'/config/custom_components/example','can_install':True,'releases':['v1.0','v2.0'],'default_branch':'main'}
    new={**installed,'id':'43','full_name':'example/new','domain':'new','installed':False,'installed_version':None,'local_path':'/config/custom_components/new'}
    repos={'42':installed,'43':new};issues=[];calls=[]
    def ws(command,**kwargs):
        name=command['type']
        if name=='marketplace/repository/info':return copy.deepcopy(repos[command['repository_id']])
        if name=='repairs/list_issues':return {'issues':copy.deepcopy(issues)}
        if name=='marketplace/repository/install':
            calls.append(name);row=repos[command['repository']];row['installed']=True;row['installed_version']=command['version']
            issues.append({'domain':'marketplace','issue_id':f"restart_required_{row['id']}_{command['version']}",'is_fixable':True});return {}
        if name=='call_service' and command['domain']=='homeassistant' and command['service']=='restart':calls.append('restart');return {}
        raise AssertionError(command)
    def rpc(domain,command,payload,confirm=False,actor='client-a'):
        return api._critical_action(domain,command,payload,confirm,actor=actor)
    def denied(fn):
        try:fn()
        except api.HTTPException as e:assert e.status_code in {403,409},e.detail
        else:raise AssertionError('unsafe operation admitted')
    with patch.object(api,'ha_ws_command',side_effect=ws),patch.object(api,'ha_request',return_value={'version':'2026.12.3','components':[]}),patch.object(api,'check_config',return_value={'result':'valid'}):
        first=rpc('marketplace','@critical_prepare',{'action':'install','repository_id':'43','version':'v2.0'})
        assert first['status']=='blocked_by_admin'
        denied(lambda:rpc('marketplace','@critical_execute',{'plan_id':first['plan_id'],'confirm_full_backup':True,'confirm_marketplace_warning':True},True))
        plan=rpc('marketplace','@critical_prepare',{'action':'install','repository_id':'42','version':'v2.0'})
        assert plan['status']=='ready_to_execute' and plan['plan']['preview']['verified_update']
        done=rpc('marketplace','@critical_execute',{'plan_id':plan['plan_id'],'confirm_full_backup':True},True)
        assert done['verified'] and done['restart_after_update']['update_audit_id']==done['audit_event_id']
        receipt=done['restart_after_update']
        denied(lambda:rpc('homeassistant','@critical_prepare',receipt,actor='client-b'))
        normal=rpc('homeassistant','@critical_prepare',{'action':'restart'})
        assert normal['status']=='blocked_by_admin'
        # Wrong boot: a prior Home Assistant start cannot authorize another reboot.
        api.app.state.native_boot_id='b'*64
        denied(lambda:rpc('homeassistant','@critical_prepare',receipt))
        api.app.state.native_boot_id='a'*64
        after=rpc('homeassistant','@critical_prepare',receipt)
        assert after['status']=='ready_to_execute' and not after['admin_approval_required']
        # The exact repair must still be present, including at the execute step.
        saved=issues.pop();denied(lambda:rpc('homeassistant','@critical_execute',{'plan_id':after['plan_id']},True))
        issues.append(saved)
        result=rpc('homeassistant','@critical_execute',{'plan_id':after['plan_id']},True)
        assert result['status']=='restart_requested' and calls==['marketplace/repository/install','restart']
        denied(lambda:rpc('homeassistant','@critical_prepare',receipt))
        print('PASS: allowed existing update, blocked new install, exact one-use verified repair restart; client/boot/issue scope and general restart block retained')
