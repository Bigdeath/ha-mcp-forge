#!/usr/bin/env python3
"""Validated declarative reusable reads, guarded write preparation and revision binding."""
import tempfile
from pathlib import Path
from unittest.mock import Mock
from fastapi import HTTPException
from workflows import Workflows
with tempfile.TemporaryDirectory() as work:
    root=Path(work)/"backups";root.mkdir()
    read=Mock(return_value={"mode":"state_query","matched_count":3,"items":[{"entity_id":"sensor.x","state":"10"}]})
    preflight=Mock()
    workflows=Workflows(root,read,preflight,lambda *a:root/"backup.json",lambda *a,**k:{"event_id":"fixture"})
    definition={"title":"Battery check","inputs":{"threshold":"number","target":"entity_id"},"steps":[
        {"id":"battery","type":"state_query","params":{"domain":"sensor","where":[{"field":"state","op":"lt","value":{"$input":"threshold"}}],"fields":["entity_id","state"]}},
        {"id":"prepare","type":"prepare_write","params":{"action":"service","payload":{"domain":"input_boolean","service":"turn_on","target":{"entity_id":{"$input":"target"}}}},"when":{"step":"battery","field":"matched_count","op":"gt","value":0}}],
        "outputs":["battery"]}
    body={"action":"create","name":"battery-check","definition":definition}
    plan=workflows.plan(body)
    assert workflows.apply({**body,"plan_hash":plan["plan_hash"]})["verified"]
    result=workflows.run({"name":"battery-check","inputs":{"threshold":20,"target":"input_boolean.fixture"}})
    assert not result["writes_executed"] and result["prepared_write_batch"]["requests"][0]["payload"]["target"]["entity_id"]=="input_boolean.fixture"
    assert read.call_args.args[0]["where"][0]["value"]==20
    assert preflight.call_count==1 and read.call_count==1
    read.return_value={"mode":"state_query","matched_count":0,"items":[]}
    result=workflows.run({"name":"battery-check","inputs":{"threshold":2,"target":"input_boolean.fixture"}})
    assert result["skipped"]==["prepare"] and "prepared_write_batch" not in result and preflight.call_count==1
    current=workflows.execute("@workflow_get",{"name":"battery-check"},False,True)
    stale={"action":"delete","name":"battery-check","expected_hash":"0"*64}
    try:workflows.plan(stale)
    except HTTPException as e:assert e.status_code==409
    else:raise AssertionError("Stale workflow deletion accepted")
    for bad in [{"id":"hidden","type":"state","params":{"entity_id":"sensor.x","fields":["state"],"type":"integration"}},
                {"id":"bad","type":"python","params":{"code":"print(1)"}},
                {"id":"bad","type":"state","params":{"entity_id":{"$input":"not-declared"},"fields":["state"]}}]:
        try:workflows.plan({"action":"create","name":"bad","definition":{**definition,"steps":[bad],"outputs":[]}})
        except HTTPException as e:assert e.status_code==422
        else:raise AssertionError("Unexpected workflow accepted")
    delete={"action":"delete","name":"battery-check","expected_hash":current["hash"]}
    plan=workflows.plan(delete);assert workflows.apply({**delete,"plan_hash":plan["plan_hash"]})["verified"]
    assert workflows.load()=={}
    print("PASS: reusable parameterized read, comparison condition, validated write preview never executed, stale revision, disallowed code and transport override")
