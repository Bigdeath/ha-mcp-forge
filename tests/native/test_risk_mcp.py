"""Actual Forge MCP dispatch and original downstream validation, no live HA."""
import os,sys,tempfile
from pathlib import Path
from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"api"))
with tempfile.TemporaryDirectory() as work:
    root=Path(work);conf=root/"ha";conf.mkdir();backup=root/"backups";backup.mkdir()
    os.environ.update(CONFIG_ROOT=str(conf),BACKUP_ROOT=str(backup),HA_URL="http://ha.invalid:8123",
        HA_TOKEN="test-only",API_KEY="a"*64,MCP_SERVER_ID="policy-test")
    for key in ("MCP_PUBLIC_ORIGIN","MCP_OAUTH_LOGIN_SECRET","MCP_FORGE_NATIVE_KEY","MCP_FORGE_CALLBACK_URI"):
        os.environ.pop(key,None)
    import app as m
    calls=[]
    switches={"light.kitchen":"off"}
    backup_state="idle";valid=True
    repairs_calls=[];boot_info={"running":False,"process_started_at":0}
    def ws(command,timeout=60):
        if command=={"type":"ha_mcp_forge/boot_status"}:return dict(boot_info)
        if command=={"type":"repairs/list_issues"}:return {"issues":[{"domain":"fixture_host","issue_id":"reboot_required_fixture","is_fixable":True,"translation_key":"reboot_required","created":"2026-01-01"}]}
        if command=={"type":"backup/info"}:return {"state":backup_state}
        if command.get("type")=="call_service":
            calls.append(command)
            if command.get("domain")=="light":
                switches[command["target"]["entity_id"]]="on"
            return {"context":{"id":"fixture"}}
        raise AssertionError(command)
    m.ha_ws_command=ws
    def ha(method,path,payload=None,**kw):
        if path=="/api/repairs/issues/fix":
            repairs_calls.append((method,path,payload));return {"type":"form","flow_id":"fixture-flow","handler":"fixture_host","step_id":"confirm","data_schema":[]}
        if path=="/api/repairs/issues/fix/fixture-flow":
            if method=="GET":return {"type":"form","flow_id":"fixture-flow","handler":"fixture_host","step_id":"confirm","data_schema":[]}
            repairs_calls.append((method,path,payload));return {"type":"create_entry","flow_id":"fixture-flow","handler":"fixture_host"}
        if path.startswith("/api/states/"):
            ent=path.removeprefix("/api/states/")
            return {"entity_id":ent,"state":switches.get(ent,"on"),"attributes":{}}
        return {"version":"2026.12.3","components":["backup","homeassistant"]}
    m.ha_request=ha
    m.get_state=lambda entity:{"entity_id":entity,"state":switches.get(entity,"on"),"attributes":{}}
    m.check_config=lambda:{"result":"valid" if valid else "invalid"}
    offered="2.2.2"
    def firmware_plan(req):
        from risk_policy import APPROVED_FIRMWARE
        expected={ent:offered for ent in m._firmware_update_targets(req)}
        assert APPROVED_FIRMWARE.get() is None or APPROVED_FIRMWARE.get()==expected
        return expected
    m._firmware_update_plan=firmware_plan
    m._firmware_update_result=lambda expected:{"verified":True,"firmware_verification":[{"entity_id":x,"status":"confirmed"} for x in expected]}
    policy=m.activate_critical_policy()
    auth={"Authorization":"Bearer "+"a"*64}
    with TestClient(m.app) as c:
        def tool(name,body,oid=None):
            args={"target_server":"policy-test","body":body}
            if oid:args["operation_id"]=oid
            r=c.post("/mcp",headers=auth,json={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}})
            assert "result" in r.json(),(r.status_code,r.text)
            result=r.json()["result"]
            import json
            data=result.get("structuredContent") or json.loads(result["content"][0]["text"])
            return result["isError"],data
        normal={"domain":"light","service":"turn_on","target":{"entity_id":"light.kitchen"}}
        assert not tool("ha_service",normal,"policy-normal-light-01")[0]
        assert len(calls)==1
        firmware={"domain":"update","service":"install","target":{"entity_id":"update.shelly"},"service_data":{"version":"2.2.2"}}
        err,plan=tool("ha_service",firmware,"policy-firmware-01")
        assert err and plan["status"]=="admin_approval_required" and not plan["dispatched_this_request"]
        assert plan["changes"][0]["firmware_versions"]==[{"entity_id":"update.shelly","version":"2.2.2"}]
        assert len(calls)==1
        err,_=tool("ha_service",firmware,"policy-firmware-01")
        assert err and len(calls)==1
        policy.decide(plan["approval_id"],True)
        changed={**firmware,"target":{"entity_id":"update.other"}}
        err,data=tool("ha_service",changed,"policy-firmware-01")
        assert err and data["status"]=="critical_conflict"
        err,data=tool("ha_service",firmware,"policy-firmware-01")
        assert not err and len(calls)==2,(err,data)
        assert not tool("ha_service",firmware,"policy-firmware-01")[0] and len(calls)==2
        err,plan=tool("ha_service",firmware,"policy-firmware-stale")
        assert err and plan["status"]=="admin_approval_required"
        policy.decide(plan["approval_id"],True);offered="2.2.3"
        err,data=tool("ha_service",firmware,"policy-firmware-stale")
        assert err and data["status"]=="critical_stale_preview" and len(calls)==2
        offered="2.2.2"
        policy.update("updates","block")
        err,data=tool("ha_service",firmware,"policy-firmware-02")
        assert err and data["status"]=="critical_blocked" and len(calls)==2
        err,data=tool("ha_write_preflight",{"action":"service","payload":firmware})
        assert err and data["policy_validation"]=="blocked_by_admin"
        policy.update("updates","allow")
        assert not tool("ha_service",firmware,"policy-firmware-03")[0] and len(calls)==3
        policy.update("updates","confirm")
        batch={"confirm_write":True,"requests":[{"action":"service","payload":firmware},{"action":"service","payload":normal}]}
        err,data=tool("ha_write_batch",batch,"policy-batch-01")
        assert err and data["status"]=="admin_approval_required" and len(calls)==3
        policy.decide(data["approval_id"],True)
        err,data=tool("ha_write_batch",batch,"policy-batch-01")
        assert not err and len(calls)==5,(err,data)
        # Exact restart plan, actual HA call mocked and only one dispatch possible.
        payload={"domain":"homeassistant","command":"@critical_prepare","payload":{"action":"restart"},"confirm_write":False}
        err,plan=tool("ha_integration",payload,"policy-restart-prepare")
        assert not err,(err,plan)
        plan=plan.get("upstream_response",plan)
        assert plan["admin_approval_required"],plan
        pending=next(x for x in policy.snapshot()["pending"] if x["kind"]=="plan" and x["changes"][0]["group"]=="restart")
        execute={"domain":"homeassistant","command":"@critical_execute","payload":{"plan_id":plan["plan_id"]},"confirm_write":True}
        err,_=tool("ha_integration",execute,"policy-restart-not-approved")
        assert err and len(calls)==5
        policy.decide(pending["id"],True)
        backup_state="create_backup"
        err,_=tool("ha_integration",execute,"policy-restart-backup-running")
        assert err and len(calls)==5
        backup_state="idle";valid=False
        err,_=tool("ha_integration",execute,"policy-restart-config-invalid")
        assert err and len(calls)==5
        valid=True
        err,data=tool("ha_integration",execute,"policy-restart-approved")
        assert len(calls)==6 and calls[-1]["service"]=="restart",(err,data)
        err,_=tool("ha_integration",execute,"policy-restart-duplicate")
        assert err and len(calls)==6
        # Live device metadata, not localized entity name alone, governs a press.
        buttons={"button.host":"restart","button.locate":"identify","button.reset":"restart"}
        original_get=m.get_state
        m.get_state=lambda entity:{"entity_id":entity,"state":"unknown","attributes":{"device_class":buttons[entity],"friendly_name":"Fixture"}} if entity in buttons else original_get(entity)
        m.get_entity_registry=lambda entity:{"entity_id":entity,"platform":"fixture","unique_id":entity,"device_id":"fixture","original_device_class":buttons[entity],"disabled_by":None}
        host={"domain":"button","service":"press","target":{"entity_id":"button.host"}}
        locate={"domain":"button","service":"press","target":{"entity_id":"button.locate"}}
        err,plan=tool("ha_write_preflight",{"action":"service","payload":host});assert not err and plan["requires_local_confirmation"] and plan["critical_policy"]=={"restart":"confirm"},plan
        err,plan=tool("ha_service",host,"policy-host-restart-01");assert err and plan["status"]=="admin_approval_required" and len(calls)==6,plan
        # No direct REST bypass, nor broad area targeting of buttons.
        assert c.post("/ha/service",headers=auth,json=host).status_code==403
        bad={"domain":"button","service":"press","target":{"area_id":"fixture"}}
        assert tool("ha_service",bad,"policy-host-area-01")[0] and len(calls)==6
        policy.decide(plan["approval_id"],True)
        assert not tool("ha_service",host,"policy-host-restart-01")[0] and len(calls)==7
        assert not tool("ha_service",host,"policy-host-restart-01")[0] and len(calls)==7
        policy.update("restart","block")
        assert tool("ha_service",host,"policy-host-blocked-01")[0] and len(calls)==7
        assert not tool("ha_service",locate,"policy-ordinary-button-01")[0] and len(calls)==8
        policy.update("restart","confirm")
        mixed={"confirm_write":True,"requests":[{"action":"service","payload":host},{"action":"service","payload":locate}]}
        err,plan=tool("ha_write_batch",mixed,"policy-host-batch-01");assert err and plan["status"]=="admin_approval_required" and len(calls)==8,plan
        policy.decide(plan["approval_id"],True)
        err,result=tool("ha_write_batch",mixed,"policy-host-batch-01");assert not err and len(calls)==10,(err,result)
        repair={"operation":"fix_start","domain":"fixture_host","issue_id":"reboot_required_fixture"}
        err,p=tool("ha_write_preflight",{"action":"repairs","payload":repair});assert not err and p["critical_policy"]=={"restart":"confirm"},p
        err,p=tool("ha_repairs",repair,"policy-repair-start-01");assert err and p["status"]=="admin_approval_required" and not repairs_calls,p
        policy.decide(p["approval_id"],True)
        err,p=tool("ha_repairs",repair,"policy-repair-start-01");assert not err and len(repairs_calls)==1,p
        submit={"operation":"fix_submit","flow_id":"fixture-flow","user_input":{}}
        err,p=tool("ha_write_preflight",{"action":"repairs","payload":submit});assert not err and p["requires_approval"] and p["critical_policy"]=={"restart":"confirm"},p
        err,p=tool("ha_repairs",submit,"policy-repair-finish-01");assert err and len(repairs_calls)==1,p
        policy.decide(p["approval_id"],True)
        err,p=tool("ha_repairs",submit,"policy-repair-finish-01");assert not err and len(repairs_calls)==2,p
        # A healthy same process or arbitrary older restart cannot close a
        # journal entry. Exact dispatch + newer running HA process can.
        import time
        from mcp_write_guard import AUDIT_JOURNAL_ID
        status,key=m.app.state.write_guard.reserve("policy-test","integration","restart-journal-fixture",execute);assert status=="first"
        token=AUDIT_JOURNAL_ID.set(key)
        try:evt=m.audit_event("homeassistant_restart","homeassistant.restart","dispatching",{"action":"restart","plan_verified":True},durable=True)
        finally:AUDIT_JOURNAL_ID.reset(token)
        m.app.state.write_guard.mark_uncertain(key,"upstream_exception")
        boot_info.update(running=True,process_started_at=time.time()-100);m._reconcile_observed_restart();assert any(x["journal_id"]==key for x in m.app.state.write_guard.unresolved())
        time.sleep(0.01);boot_info.update(process_started_at=time.time());m._reconcile_observed_restart();assert not any(x["journal_id"]==key for x in m.app.state.write_guard.unresolved())
        assert m.app.state.write_guard.reserve("policy-test","integration","restart-journal-fixture",execute)[0]=="replay"
        print("PASS: normal and critical buttons, repair start/submit, direct REST and batch guards, and correlated HA process restart recovery")
        # Two exact independent Recorder migrations share one existing batch
        # approval. Synthetic handler only: original per-item plan checks are
        # separately covered by the Recorder regression suite.
        recorder_calls=[]
        def fake_prepend(req):
            target=req.payload["migration"]["target"];recorder_calls.append(target)
            if target=="sensor.new_b":return {"status":"outcome_unknown","verified":False,"outcome_unknown":True}
            return {"status":"changed","verified":True,"statistic_id":target,"plan_hash":req.payload["expected_hash"]}
        m._native_prepend_import=fake_prepend
        def child(suffix):return {"action":"system_config","payload":{"component":"recorder","operation":"native_prepend","payload":{"migration":{"source":"sensor.old_"+suffix,"target":"sensor.new_"+suffix,"start_time":"2026-01-01T00:00:00Z","end_time":"2026-01-02T00:00:00Z"},"expected_hash":"a"*64,"confirm_migration":True,"confirm_full_backup":True,"backup_reference":"fixture full backup"}}}
        rec_batch={"confirm_write":True,"requests":[child("a"),child("b"),child("c")]}
        err,_=tool("ha_write_batch",{"confirm_write":True,"requests":[child("a"),child("a")]},"policy-rec-duplicate");assert err and not recorder_calls
        err,plan=tool("ha_write_batch",rec_batch,"policy-rec-batch");assert err and plan["status"]=="admin_approval_required" and len(plan["changes"])==3 and not recorder_calls,plan
        policy.decide(plan["approval_id"],True)
        changed={"confirm_write":True,"requests":[child("a"),child("c"),child("b")]}
        err,_=tool("ha_write_batch",changed,"policy-rec-batch");assert err and not recorder_calls
        err,result=tool("ha_write_batch",rec_batch,"policy-rec-batch");assert err and recorder_calls==["sensor.new_a","sensor.new_b"],result
        err,_=tool("ha_write_batch",rec_batch,"policy-rec-batch");assert err and recorder_calls==["sensor.new_a","sensor.new_b"]
        print("PASS: one exact Recorder batch approval, duplicate target rejection, stop at uncertain child and no replay")
        # The real raw Recorder clear endpoint can time out even after HA has
        # committed. Keep that evidence, independently verify exact absence.
        import json
        sent=[];metadata_pending=False
        class ClearSocket:
            def __init__(self):self.responses=iter([{"type":"auth_required"},{"type":"auth_ok"},{"id":1,"type":"result","success":False,"error":{"code":"timeout","message":"clear_statistics timed out"}}])
            def send(self,value):
                cmd=json.loads(value)
                if cmd.get("type")=="recorder/clear_statistics":sent.append(cmd)
            def recv(self):return json.dumps(next(self.responses))
            def close(self):pass
        m.websocket.create_connection=lambda *a,**k:ClearSocket()
        def verify_ws(cmd,timeout=60):
            assert cmd["type"]=="recorder/get_statistics_metadata"
            return [{"statistic_id":cmd["statistic_ids"][0]}] if metadata_pending else []
        m._ha_ws_command_uncached=verify_ws
        clear={"component":"recorder","operation":"clear_statistics","payload":{"statistic_ids":["sensor.old_a","sensor.old_b"]},"confirm_delete":True}
        err,plan=tool("ha_system_config",clear,"policy-clear-timeout-confirmed");assert err and plan["status"]=="admin_approval_required" and not sent
        policy.decide(plan["approval_id"],True)
        err,done=tool("ha_system_config",clear,"policy-clear-timeout-confirmed");assert not err and done["verification"]["status"]=="confirmed" and done["upstream_response"]["home_assistant_error"]["code"]=="timeout" and len(sent)==1,done
        assert policy.archive_detail(plan["approval_id"])["outcome"]=="confirmed"
        err,_=tool("ha_system_config",clear,"policy-clear-timeout-confirmed");assert not err and len(sent)==1
        metadata_pending=True
        err,plan=tool("ha_system_config",clear,"policy-clear-timeout-unknown");assert err and plan["status"]=="admin_approval_required";policy.decide(plan["approval_id"],True)
        err,done=tool("ha_system_config",clear,"policy-clear-timeout-unknown");assert err and done["upstream_response"]["status"]=="outcome_unknown" and len(sent)==2,done
        assert policy.archive_detail(plan["approval_id"])["outcome"]=="outcome_unknown"
        print("PASS: actual Recorder clear MCP timeout with proven absence vs uncertain result; one dispatch each")
