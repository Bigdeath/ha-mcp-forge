"""Approval ledger: exact operations, small groups, no raw secret/payload."""
import json,sys,tempfile,threading,time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"api"))
from risk_policy import RiskPolicy,classify,classify_plan,digest,TTL,ordinary_radio_parameter,needs_approval

with tempfile.TemporaryDirectory() as work:
    root=Path(work)/"backups";root.mkdir()
    p=RiskPolicy(root)
    assert p.snapshot()["groups"]=={"restart":"confirm","host_restart":"confirm","service_restart":"confirm","updates":"confirm","installations":"confirm","destructive":"confirm","security":"confirm"}
    assert classify("service",{"domain":"light","service":"turn_on","target":{"entity_id":"light.kitchen"}})==[]
    assert classify("helper",{"operation":"patch","domain":"input_boolean"})==[]
    assert classify("dashboard_patch",{"mode":"fragment","pointer":"/views/0/cards/1"})==[]
    body={"domain":"update","service":"install","target":{"entity_id":["update.shelly"]},
          "service_data":{"version":"2.2.2","private":"test-only-secret"}}
    changes=classify("service",body)
    assert changes==[{"group":"updates","kind":"firmware_install","targets":["update.shelly","2.2.2"]}]
    result=p.check("server","actor","operation-1","service",body,changes)
    assert result["state"]=="pending" and TTL==1800 and 1790<=result["expires"]-time.time()<=1800
    assert "test-only-secret" not in json.dumps(p.snapshot())
    # Native notification polling is strictly read-only, even while a write reservation is held.
    from contextlib import closing
    with closing(p.connect()) as writer:
        writer.execute("BEGIN IMMEDIATE")
        rows=p.pending_notifications()["pending"]
        assert len(rows)==1 and rows[0]["id"]==result["id"] and "test-only-secret" not in json.dumps(rows)
        assert p.pending_notifications(result["id"])["pending"]==rows
        assert p.pending_notifications("f"*64)["pending"]==[]
        writer.rollback()

    assert p.check("server","other-actor","operation-1","service",body,changes)["state"]=="conflict"
    switched={**body,"target":{"entity_id":"update.other"}}
    assert p.check("server","actor","operation-1","service",switched,classify("service",switched))["state"]=="conflict"
    assert not p.claim("server","actor","operation-1","service",body,changes)
    assert p.decide(result["id"],True)["pending"][0]["state"]=="approved"
    assert p.pending_notifications()["pending"]==[]
    assert p.check("server","actor","operation-1","service",body,changes)["state"]=="approved"
    with ThreadPoolExecutor(max_workers=2) as pool:
        out=list(pool.map(lambda _:p.claim("server","actor","operation-1","service",body,changes),range(2)))
    assert sorted(out)==[False,True]
    assert p.check("server","actor","operation-1","service",body,changes)["state"]=="consumed"
    p.record_outcome(result["id"],"confirmed","20261226T000000.000000Z-abcd1234")
    archived=p.archive()["items"][0]
    assert archived["state"]=="consumed" and archived["decision"]=="approved" and archived["decided_at"] and archived["used_at"] and archived["outcome"]=="confirmed"
    result=p.check("server","actor","operation-2","service",body,changes)
    p.decide(result["id"],False)
    assert p.check("server","actor","operation-2","service",body,changes)["state"]=="denied"
    assert not p.claim("server","actor","operation-2","service",body,changes)
    archived=p.archive(limit=1)
    assert archived["items"][0]["decision"]=="denied" and archived["items"][0]["outcome"] is None
    older=p.archive(before=archived["next_before"],limit=1)
    assert older["items"][0]["outcome"]=="confirmed"
    page=p.archive_page(limit=1)
    assert page["total"]==2 and page["next_offset"]==1 and page["items"][0]["state"]=="denied"
    next_page=p.archive_page(offset=page["next_offset"],limit=1)
    assert next_page["items"][0]["outcome"]=="confirmed"
    assert p.archive_page(outcome="confirmed",query="update.shelly")["total"]==1
    assert p.archive_page(query="does-not-exist")["total"]==0
    assert p.archive_page(query="fixture' OR 'x'='x")["total"]==0
    assert p.archive_detail(next_page["items"][0]["id"])["changes"][0]["targets"]==["update.shelly","2.2.2"]
    assert p.pending_count()==0
    assert p.archive_page(query="Firmware installieren",match_labels=["firmware_install"])["total"]==2
    assert p.archive_page(query="unmatched",match_targets=["update.shelly"])["total"]==2
    assert p.archive_page(query="test-no-match",match_clients=["not-a-client"])["total"]==0
    rec_body={"component":"recorder","operation":"native_prepend","payload":{"migration":{"source":"sensor.archived_old","target":"sensor.fixture_new"}}}
    rec_changes=classify("system_config",rec_body)
    rec_plan=p.check("server","actor","archive-fixture-migration","system_config",rec_body,rec_changes)
    p.decide(rec_plan["id"],True);assert p.claim("server","actor","archive-fixture-migration","system_config",rec_body,rec_changes)
    p.record_outcome(rec_plan["id"],"confirmed")
    assert ["sensor.archived_old","sensor.fixture_new"] in p.archive_search_targets()["links"]
    assert set(p.archive_search_targets()["ids"])>={"sensor.archived_old","sensor.fixture_new"}


    assert "test-only-secret" not in json.dumps(archived)
    result=p.check("server","actor","operation-3","service",body,changes)
    p.update("updates","allow")
    assert p.check("server","actor","operation-3","service",body,changes)["state"]=="invalidated"
    assert p.check("server","actor","operation-4","service",body,changes)["state"]=="allowed"
    assert p.claim("server","actor","operation-4","service",body,changes)
    assert not p.claim("server","actor","operation-4","service",body,changes)
    p.update("updates","block")
    assert p.check("server","actor","operation-5","service",body,changes)["state"]=="blocked"
    p.update("updates","confirm")
    expired=p.check("server","actor","operation-expired","service",body,changes)
    with p.connect() as c:c.execute("UPDATE forge_risk_request SET expires=? WHERE id=?",(time.time()-1,expired["id"]))
    assert p.check("server","actor","operation-expired","service",body,changes)["state"]=="expired"
    try:p.decide(expired["id"],True)
    except ValueError:pass
    else:raise AssertionError("expired approval accepted")
    batch={"requests":[{"action":"service","payload":body},{"action":"dashboard_manage","payload":{"operation":"delete","url_path":"test-dashboard"}},{"action":"service","payload":{"domain":"light","service":"turn_on"}}]}
    assert {x["group"] for x in classify("write_batch",batch)}=={"updates","destructive"}
    # A previously authenticated exact HA-admin proof already represents
    # local consent, but cannot override a blocked/denied rule.
    result=p.check("server","local-admin","operation-proof","service",body,changes,True)
    assert result["state"]=="approved" and p.claim("server","local-admin","operation-proof","service",body,changes)
    p.update("updates","block")
    assert p.check("server","local-admin","operation-proof-blocked","service",body,changes,True)["state"]=="blocked"
    p.update("updates","confirm")
    update_plan={"domain":"marketplace","payload":{"action":"install","repository_id":"123","version":"2.0"},"preview":{"verified_update":True,"repository":{"installed":True,"installed_version":"1.0"}},"actor":"actor"}
    new_install={**update_plan,"preview":{"verified_update":False,"repository":{"installed":False}}}
    assert classify_plan(update_plan)[0]["group"]=="updates" and classify_plan(new_install)[0]["group"]=="installations"
    p.update("updates","allow");p.update("installations","block")
    with p.connect() as c:
        c.execute("BEGIN IMMEDIATE");assert p.track_plan(c,"b"*64,update_plan,time.time()+300)=="allowed"
        assert p.track_plan(c,"c"*64,new_install,time.time()+300)=="blocked";c.commit()
    p.update("installations","confirm");p.update("updates","confirm")
    uid="20261227T023100.000000Z-abcd1234";boot="d"*64;ev={"backend":"marketplace","repository_id":"123","version":"2.0","issue_id":"restart_required_123_2.0"}
    assert not p.record_update_restart(uid,"actor",boot,ev)
    p.set_restart_after_update(True);assert p.record_update_restart(uid,"actor",boot,ev)
    with p.connect() as c:
        assert p.update_restart_evidence(c,uid,"actor",boot)==ev
        for other,otherboot in [("other",boot),("actor","e"*64)]:
            try:p.update_restart_evidence(c,uid,other,otherboot)
            except ValueError:pass
            else:raise AssertionError("Cross-client/boot restart receipt accepted")
        c.execute("BEGIN IMMEDIATE");assert p.track_plan(c,"e"*64,{"domain":"homeassistant","payload":{"action":"restart_after_update","update_audit_id":uid},"actor":"actor"},time.time()+300)=="allowed"
        p.consume_update_restart(c,uid,"actor",boot);c.commit()
        try:p.update_restart_evidence(c,uid,"actor",boot)
        except ValueError:pass
        else:raise AssertionError("Receipt reusable")
    p.set_restart_after_update(False)
    # Existing critical plan: same DB and transaction as one-use claim.
    plan={"domain":"hacs","payload":{"action":"install","repository_id":"123","version":"v1"},"preview":{"requires_full_backup":True},"actor":"actor"}
    key="a"*64;expires=time.time()+300
    with p.connect() as c:
        c.execute("BEGIN IMMEDIATE");c.execute("INSERT INTO plans VALUES (?,?,?,0)",(key,expires,json.dumps(plan)))
        assert p.track_plan(c,key,plan,expires)=="pending";c.commit()
    with p.connect() as c:assert p.check_plan(c,key,plan)=="pending"
    p.decide(key,True)
    with p.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        assert p.check_plan(c,key,plan)=="approved"
        assert not p.consume_plan(c,key,{**plan,"actor":"other"})
        assert p.consume_plan(c,key,plan)
        c.execute("UPDATE plans SET used=1 WHERE id=?",(key,));c.commit()
    with p.connect() as c:assert not p.consume_plan(c,key,plan)
    # Normal blueprint updates, app log settings and bounded route repair
    # are not destructive merely because they use management endpoints.
    assert not classify("integration",{"domain":"blueprint","command":"@blueprint_apply","payload":{"action":"update"}})
    assert classify("integration",{"domain":"blueprint","command":"@blueprint_apply","payload":{"action":"delete"}})[0]["group"]=="destructive"
    assert not classify("integration",{"domain":"supervisor_apps","command":"@app_apply","payload":{"action":"configure_options","changes":{"log_level":"debug"}}})
    assert classify("integration",{"domain":"supervisor_apps","command":"@app_apply","payload":{"action":"configure_options","changes":{"disableAuth":True}}})[0]["group"]=="security"
    assert not classify("integration",{"domain":"radio_network","command":"@radio_apply","payload":{"action":"rebuild_routes"}})
    assert classify("integration",{"domain":"radio_network","command":"@radio_apply","payload":{"action":"permit_join"}})[0]["group"]=="security"
    assert classify("integration",{"domain":"supervisor_apps","command":"@app_apply","payload":{"action":"restart","slug":"zigbee2mqtt"}})[0]["group"]=="service_restart"
    assert classify("integration",{"domain":"supervisor_apps","command":"@app_apply","payload":{"action":"stop","slug":"zigbee2mqtt"}})[0]["group"]=="destructive"
    assert ordinary_radio_parameter({"metadata":{"label":"Report interval","description":"poll interval"}})
    assert ordinary_radio_parameter({"metadata":{"label":"Power report interval"}})
    assert not ordinary_radio_parameter({"metadata":{"label":"Power limit report"}})
    assert not ordinary_radio_parameter({"metadata":{"label":"Parameter 129"}})
    protected={"group":"destructive","kind":"protected_condition_update","targets":["fixture"],"ordinary_verified":True}
    assert not needs_approval(protected)
    assert needs_approval({**protected,"kind":"backup_delete"})
    p.update("destructive","block")
    safe_body={"domain":"script","command":"@config_apply","payload":{"review_protected_conditions":True,"action":"update"}}
    assert p.check("server","actor","safe-conditional","integration",safe_body,[protected])["state"]=="allowed"
    assert p.claim("server","actor","safe-conditional","integration",safe_body,[protected])
    assert not p.claim("server","actor","safe-conditional","integration",safe_body,[protected])
    assert p.check("server","actor","unknown-conditional","integration",safe_body,[{**protected,"ordinary_verified":False}])["state"]=="blocked"
    p.update("destructive","confirm")
    # Adding a JS resource is different from editing ordinary dashboard cards.
    assert classify_plan({"domain":"lovelace","payload":{"action":"create","url":"/x"}})[0]["group"]=="installations"
    assert classify_plan({"domain":"lovelace","payload":{"action":"delete","resource_id":"abc"}})[0]["group"]=="destructive"
    assert classify_plan({"domain":"homeassistant","payload":{"action":"restart"}})[0]["group"]=="restart"
    print("PASS: three critical groups, exact actor/target/request binding, approval/denial/expiry, policy changes, concurrent claiming, batch classification and existing plan integration")

# Existing three-group installations retain their effective risk settings.
# Fresh installations have a separate, permissive routine service restart.
with tempfile.TemporaryDirectory() as work:
    import sqlite3,os
    root=Path(work)/"backups";root.mkdir()
    folder=Path(work)/"critical_plans";folder.mkdir(mode=0o700)
    db=folder/"plans.sqlite3"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE forge_risk_group(group_name TEXT PRIMARY KEY,mode TEXT NOT NULL)")
        con.executemany("INSERT INTO forge_risk_group VALUES (?,?)",[("restart","block"),("updates","allow"),("destructive","confirm")])
    os.chmod(db,0o600)
    migrated=RiskPolicy(root)
    assert migrated.snapshot()["groups"]=={"restart":"block","host_restart":"block","service_restart":"block","updates":"allow","installations":"confirm","destructive":"confirm","security":"confirm"}
    migrated.update("service_restart","allow")
    migrated.update("restart","allow")
    assert migrated.snapshot()["groups"]["host_restart"]=="block"
    with migrated.connect() as con:
        assert dict(con.execute("SELECT group_name,mode FROM forge_risk_group"))["restart"]=="block"
    print("PASS: existing settings migrate without relaxing host/security rules; legacy rollback remains conservative")
