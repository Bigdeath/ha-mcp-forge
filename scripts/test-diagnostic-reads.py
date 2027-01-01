#!/usr/bin/env python3
"""Exercise the actual integration-read entry point with bounded protocol fixtures."""
import os,tempfile,json
from unittest.mock import patch
from fastapi import HTTPException
with tempfile.TemporaryDirectory() as work:
    os.environ.update(CONFIG_ROOT=work,BACKUP_ROOT=work,HA_URL="http://ha.invalid:8123",
                      HA_TOKEN="test-token",API_KEY="test-key",MCP_SERVER_ID="testserver")
    import app as api

    secret="never-return-private-mqtt-or-voice-content"
    responses={
        "config/device_registry/list":[{"id":"device1"},{"id":"other"}],
        "config/entity_registry/list":[{"entity_id":"sensor.test","device_id":"device1","platform":"mqtt"}],
        "mqtt/device/debug_info":{"entities":[{"entity_id":"sensor.test","subscriptions":[{"topic":"fixture/state","messages":[{"payload":secret,"time":"2026-01-01T00:00:00Z","retain":False,"qos":0}]}],"transmitted":[],"discovery_data":{"payload":secret}},{"entity_id":"sensor.not_owned","subscriptions":[],"transmitted":[]}],"triggers":[{"payload":secret}]},
        "cloud/status":{"logged_in":True,"cloud":"connected","remote_connected":True,"email":secret,"prefs":{"secret":secret},"remote_domain":secret},
        "assist_pipeline/device/list":[{"device_id":"dev1","pipeline_entity":"select.pipeline","data":secret}],
        "assist_pipeline/pipeline/list":{"pipelines":[{"id":"pipeline1"}]},
        "assist_pipeline/pipeline_debug/list":{"pipeline_runs":[{"pipeline_run_id":"run1","timestamp":"2026-01-01T00:00:00Z"}]},
        "assist_pipeline/pipeline_debug/get":{"events":[{"type":"error","timestamp":"2026-01-01T00:00:00Z","data":{"code":"stt-failed","message":secret}},{"type":"stt-end","data":{"text":secret}}]},
    }
    calls=[]
    def ws(command,timeout=10):
        calls.append(command);return responses[command["type"]]
    components=["mqtt","cloud","assist_pipeline","bluetooth"]
    def read(command,payload=None):
        request={"type":"integration","domain":"forge_diagnostics","command":command,"payload":payload or {}}
        value=api.read_batch({"requests":[request]})["results"][0]
        if value["ok"]:assert secret not in json.dumps(value)
        return value
    with patch.object(api,"ha_request",return_value={"components":components}),patch.object(api,"ha_ws_command",side_effect=ws),patch.object(api.app.state,"bluetooth_diagnostics",return_value={"scanners":[{"name":"Fixture Scanner","adapter":"hci0","connectable":True,"scanning":True,"current_mode":"active","advertisements":secret}]},create=True):
        result=read("@mqtt_device",{"device_id":"device1"})["result"]["result"]
        assert result["total"]==1 and result["items"][0]["subscriptions_message_count"]==1 and "subscriptions" not in result["items"][0]
        result=read("@mqtt_device",{"device_id":"device1","include_topics":True})["result"]["result"]
        assert result["items"][0]["subscriptions"][0]["topic"]=="fixture/state" and result["payloads_included"] is False
        for bad in ({"device_id":"other"},{"device_id":"device1","topic":"#"},{"device_id":"device1","limit":101}):
            assert not read("@mqtt_device",bad)["ok"],bad
        assert read("@cloud_status")["result"]["result"]["remote_connected"] is True
        assert read("@bluetooth_scanners")["result"]["result"]["scanner_count"]==1
        assert read("@assist_devices")["result"]["result"]["items"][0]["device_id"]=="dev1"
        assert read("@assist_runs",{"pipeline_id":"pipeline1"})["result"]["result"]["items"][0]["pipeline_run_id"]=="run1"
        result=read("@assist_run",{"pipeline_id":"pipeline1","run_id":"run1","limit":1})["result"]["result"]
        assert result["items"][0]["error_code"]=="stt-failed" and result["next_offset"]==1
        assert not read("@assist_run",{"pipeline_id":"pipeline1","run_id":"unknown"})["ok"]
        assert not read("@assist_run",{"pipeline_id":"wrong","run_id":"run1"})["ok"]
        before=len(calls)
        assert not read("mqtt/subscribe",{"topic":"#"})["ok"] and len(calls)==before
        try:api._integration_execute("forge_diagnostics","@cloud_status",{},confirm_write=True)
        except HTTPException as exc:assert exc.status_code==422
        else:raise AssertionError("diagnostic confirmed write")
        functions=api.get_integrations(domain="forge_diagnostics",mode="functions")
        assert len(functions["functions"])==6 and all(x["access"]=="read" for x in functions["functions"])
    with patch.object(api,"ha_request",return_value={"components":[]}),patch.object(api,"ha_ws_command",side_effect=AssertionError("not loaded")):
        assert read("@cloud_status")["result"]["result"]["status"]=="not_loaded"
    print("PASS: bounded diagnostic read routes, exact ownership, paging, absent integration, privacy and no arbitrary MQTT/WS")
