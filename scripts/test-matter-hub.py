#!/usr/bin/env python3
"""Contract tests for RiDDiX Matter Hub; no real device/controller calls."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from fastapi import HTTPException
import httpx
import matter_hub as hub


def reject(code, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except HTTPException as exc:
        assert exc.status_code == code, exc
        print(f"EXPECTED: rejected invalid Matter Hub request ({code})")
        return
    raise AssertionError("Unexpected acceptance")


bridge = {"id": "bridge1", "name": "Alexa", "status": "running", "commissioning": {
    "isCommissioned": True, "manualPairingCode": "VERY-SECRET", "passcode": 12345678, "fabrics": ["private"]},
    "filter": {"include": [{"type": "device_label", "value": "Alexa"}, {"type": "domain", "value": "light"}],
               "exclude": [{"type": "entity_label", "value": "Exclude"}]}}
warning={"entityId":"sensor.fixture_power","deviceTypeId":0x0514,"controller":"alexa","controllerLabel":"Alexa","note":"Standalone meter not displayed by this controller"}
bridge["controllerWarnings"]=[warning]
def endpoint(eid=None, parts=None):
    state = {"secret": "VERY-SECRET", "homeAssistantEntity": {"entity": {"entity_id": eid}}}
    return {"id": {"local": "internal", "global": "internal"}, "type": {"id": "0x0001"},
            "state": state, "parts": parts or []}
tree = endpoint(parts=[endpoint("light.seen"), endpoint("switch.unlabeled"), endpoint("light.foreign"), endpoint()])
responses = {"/api/matter/bridges": [bridge], "/api/matter/bridges/bridge1/devices": tree,
             "/api/matter/labels": [{"label_id": "alexa", "name": "Alexa"}],
             "/api/entity-mappings/bridge1": {"bridgeId": "bridge1", "mappings": [
                 {"entityId": "light.seen", "customName": "Lamp", "matterDeviceType": "on_off_light",
                  "composedEntities": [{"entityId": "sensor.related", "matterDeviceType": "humidity_sensor"}],
                  "customSerialNumber":"VERY-SECRET"}]},
             "/api/health": {"status": "healthy", "version": "2.2.0", "services": {"homeAssistant": {"connected": True}},
                            "secret": "VERY-SECRET"}}
registry = {"config/label_registry/list": [{"label_id": "alexa", "name": "Alexa"}],
            "config/device_registry/list": [{"id": "device1", "labels": ["alexa"]}],
            "config/entity_registry/list": [{"entity_id": "light.seen", "device_id": "device1", "labels": []},
                                           {"entity_id": "sensor.missing", "labels": ["alexa"]},
                                           {"entity_id": "sensor.related", "device_id": "device1", "labels": []},
                                           {"entity_id": "light.disabled", "labels": ["alexa"], "disabled_by": "user"},
                                           {"entity_id": "switch.unlabeled", "labels": []}]}
cfg = {"url": "http://matter-hub:8482", "username": "local-admin", "password": "VERY-SECRET"}
env = {"MATTER_HUB_URL": cfg["url"], "MATTER_HUB_USERNAME": cfg["username"], "MATTER_HUB_PASSWORD": cfg["password"]}
payload = {"bridge_id": "bridge1", "label_id": "alexa"}
with patch.dict(os.environ, env, clear=False), patch.object(hub, "_get", side_effect=lambda cfg, path: responses[path]) as get:
    status = hub.execute("@matter_hub_status", {}, registry.__getitem__)
    assert status["ha_connected"] and status["status"] == "healthy"
    listed=hub.execute("@matter_hub_bridges",{},None)["bridges"][0]
    assert listed["controller_warning_count"]==1 and listed["controller_warnings"][0]["entity_id"]=="sensor.fixture_power"
    assert listed["controller_warnings"][0]["matter_type_id"]=="0x0514"
    detailed={"status":"healthy","bridgeDetails":[{"id":"bridge1","name":"Alexa","status":"running","deviceCount":2,"failedEntityCount":1,
        "controllerWarnings":[warning],"entityDiagnostics":[{"entityId":"sensor.fixture_power","status":"limited","deviceTypeId":0x0514,"unsupportedBy":[warning]},
            {"entityId":"sensor.failed","status":"failed","reason":"Could not create endpoint"},{"entityId":"sensor.ok","status":"ok"}],
        "connectivity":{"totalSessions":1,"totalSubscriptions":2,"sessions":[{"private":"VERY-SECRET"}]},"fabrics":[{"secret":"VERY-SECRET"}]}],
        "recovery":{"enabled":True,"recoveryCount":2}}
    logs={"total":3,"limit":2,"offset":0,"entries":[{"timestamp":"2026-12-26T10:00:00Z","level":"warn","message":"Endpoint unavailable","context":{"token":"VERY-SECRET"}},
        {"level":"error","message":"password=not-for-return"}]}
    with patch.dict(responses,{"/api/health/detailed":detailed,"/api/logs?level=error%2Cwarn&limit=2&offset=0":logs}):
        diag=hub.execute("@matter_hub_diagnostics",{"bridge_id":"bridge1","limit":1},None)
        assert diag["controller_warnings"]["items"][0]["entity_id"]=="sensor.fixture_power" and diag["entity_issues"]["total_count"]==2
        nxt=hub.execute("@matter_hub_diagnostics",{"bridge_id":"bridge1","limit":1,"offset":1},None)
        assert nxt["entity_issues"]["items"][0]["reason"]=="Could not create endpoint"
        page=hub.execute("@matter_hub_logs",{"limit":2},None)
        assert page["next_offset"]==2 and page["entries"][0]["message"]=="Endpoint unavailable" and "not-for-return" not in json.dumps(page)
        assert "VERY-SECRET" not in json.dumps([diag,nxt,page])
        reject(422,hub.execute,"@matter_hub_logs",{"level":["error"]},None)
        reject(422,hub.execute,"@matter_hub_logs",{"limit":1000},None)
        reject(422,hub.execute,"@matter_hub_logs",{"url":"http://elsewhere"},None)
    print("PASS: upstream controller compatibility warnings, detailed device failures and paged redacted Matter Hub logs")
    report = hub.execute("@matter_hub_label_audit", payload, registry.__getitem__)
    matches = {r["entity_id"]: r for r in report["labeled_entities"]}
    assert matches["light.seen"]["device_label"] and matches["light.seen"]["observed_on_bridge"]
    assert matches["sensor.missing"]["suggestion"] == "review_bridge_filter_and_entity_support"
    assert matches["light.disabled"]["suggestion"] == "review_disabled_or_hidden"
    assert report["observed_without_selected_label"] == ["switch.unlabeled"]
    assert report["observed_not_in_local_registry"] == ["light.foreign"]
    assert report["unidentified_leaf_endpoints"] == 1
    assert report["hub_label_registry_matches"] and not report["controller_inventory_verified"] and not report["writes_performed"]
    assert report["bridge"]["other_filter_count"] == 1 and not report["comparison_complete"]
    assert report["label_rule_review"]["include_types"] == ["device_label"]
    assert "review_entity_label_rule_vs_device_labels" in report["label_rule_review"]["suggestions"]
    assert "VERY-SECRET" not in json.dumps([status, report])
    mapping = hub.execute("@matter_hub_mapping_audit", {"bridge_id": "bridge1"}, registry.__getitem__)
    assert mapping["mappings"][0]["configured_name"] == "Lamp"
    assert mapping["mappings"][0]["composed_entities"][0]["same_ha_device"]
    assert mapping["related_ha_devices"][0]["related_entity_ids"] == ["sensor.related"]
    assert "VERY-SECRET" not in json.dumps(mapping)
    with patch.dict(responses, {"/api/matter/bridges": [bridge, {**bridge, "id":"bridge2"}, {**bridge, "id":"off", "status":"stopped"}],
                                "/api/matter/bridges/bridge2/devices": endpoint(parts=[endpoint("light.seen")])}):
        dup = hub.execute("@matter_hub_duplicate_exports", {"bridge_id":"bridge1"}, registry.__getitem__)
        assert dup["cross_bridge_candidates"] == [{"entity_id":"light.seen", "other_bridge_ids":["bridge2"]}]
        assert dup["coverage"][-1]["status"] == "not_running" and not dup["comparison_complete"]
    with patch.dict(responses, {"/api/entity-mappings/bridge1":{"bridgeId":"other", "mappings":[]}}):
        reject(502, hub.execute, "@matter_hub_mapping_audit", {"bridge_id":"bridge1"}, registry.__getitem__)
    previous = get.call_count
    for cmd, args in [("@http/anything", {}), ("@matter_hub_label_audit", {"bridge_id": "../bad", "label_id": "alexa"}),
                      ("@matter_hub_label_audit", {**payload, "url": "http://elsewhere"}),
                      ("@matter_hub_status", {"url": "http://elsewhere"}), ("@matter_hub_bridges", {"method": "POST"})]:
        reject(403 if cmd.startswith("@http") else 422, hub.execute, cmd, args, registry.__getitem__)
    assert get.call_count == previous
    reject(404, hub.execute, "@matter_hub_label_audit", {**payload, "bridge_id": "unknown"}, registry.__getitem__)
    reject(404, hub.execute, "@matter_hub_label_audit", {**payload, "label_id": "unknown"}, registry.__getitem__)
    print("PASS: live GET-only normalized label and device comparison; 7 invalid commands or targets rejected")
with patch.dict(os.environ, {"MATTER_HUB_URL": "", "MATTER_HUB_USERNAME": "", "MATTER_HUB_PASSWORD": ""}), patch.object(hub, "_get") as get:
    assert hub.execute("@matter_hub_status", {}, None)["status"] == "not_configured"
    reject(503, hub.execute, "@matter_hub_bridges", {}, None)
    get.assert_not_called()
for url in ("http://user:pass@local:8482", "http://local:8482/api/ingress/token", "http://local?token=x",
            "http://169.254.169.254", "http://8.8.8.8", "ftp://local", "http://local:99999"):
    try:
        hub.validate_config(url)
    except ValueError:
        print("EXPECTED: invalid Matter Hub origin rejected")
    else:
        raise AssertionError(url)
for raw in ({}, {"parts": [], "state":None}, {"parts": [{}], "state":{}}):
    reject(502, hub._endpoint_entities, raw)

# Transport path, authentication, redirect refusal, content and bounded bytes.
client = httpx.Client
for response_code, headers, body, expected in (
    (200, {"content-type": "application/json"}, b'{"ok":true}', None),
    (302, {"location": "https://outside.invalid"}, b"", 502),
    (403, {"content-type": "application/json"}, b'{"token":"VERY-SECRET"}', 503),
    (200, {"content-type": "text/html"}, b"<html/>", 502),
    (200, {"content-type": "application/json"}, b"not-json", 502),
):
    def handle(request):
        assert request.method == "GET" and str(request.url) == cfg["url"] + "/api/health"
        assert request.headers["authorization"].startswith("Basic ")
        return httpx.Response(response_code, headers=headers, content=body)
    def factory(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(handle), **kwargs)
    with patch.object(hub.httpx, "Client", side_effect=factory):
        if expected is None:
            assert hub._get(cfg, "/api/health") == {"ok": True}
        else:
            reject(expected, hub._get, cfg, "/api/health")
print("PASS: local-only configuration, missing adapter, malformed trees and HTTP restrictions (15 negative cases)")

with TemporaryDirectory() as td:
    root = Path(td)
    (root / "ha").mkdir()
    (root / "backup").mkdir()
    os.environ.update(CONFIG_ROOT=str(root / "ha"), BACKUP_ROOT=str(root / "backup"),
                      HA_URL="http://ha.invalid:8123", HA_TOKEN="test-token-long", API_KEY="test-key-long",
                      MCP_SERVER_ID="testserver", **env)
    import app as api
    with patch.object(api, "ha_ws_command", side_effect=lambda body, **kw: registry[body["type"]]), patch.object(hub, "_get", side_effect=lambda cfg, path: responses[path]) as get:
        catalog=api.get_integrations(domain="matter_hub",mode="functions",q=None)
        assert catalog["total_count"]==7
        discovered={r["name"]:r for r in catalog["functions"]}
        assert discovered["@matter_hub_diagnostics"]["required_fields"]==["bridge_id"]
        assert discovered["@matter_hub_logs"]["optional_fields"]==["level","limit","offset"]
        assert all(r["access"]=="read" for r in catalog["functions"])
        assert api.get_integrations(domain="matter_hub", mode=None, q=None)["kind"] == "external_service"
        result = api._integration_execute("matter_hub", "@matter_hub_label_audit", payload, require_read=True)
        assert result["access"] == "read" and result["result"]["hub_label_registry_matches"]
        with patch.dict(os.environ, {"FORGE_DEPLOYMENT_KIND":"haos_app"}):
            deployment = api.api_capabilities()["deployment"]
            assert deployment["backend_profile"] == "haos_app" and not deployment["runtime_acceptance_verified"]
            assert deployment["external_services"]["matter_hub"]["configured"]
            assert not deployment["external_services"]["zigbee2mqtt"]["installation_verified"]
        previous = get.call_count
        reject(403, api._integration_execute, "matter_hub", "@matter_hub_status", {}, confirm_write=True)
        reject(403, api._integration_execute, "matter_hub", "matter_hub/anything", {})
        assert get.call_count == previous
print("PASS: existing integration dispatcher and external metadata; 2 write or generic dispatch attempts rejected")


# Private live-read config overrides the legacy environment without a restart.
with TemporaryDirectory() as td:
    data = Path(td)
    backup = data / "backups"
    backup.mkdir()
    with patch.dict(os.environ, {"BACKUP_ROOT":str(backup), **env}):
        assert hub.settings()["username"] == cfg["username"]
        file = data / "matter-hub.json"
        file.write_text(json.dumps({"url":"http://candidate:8482","username":"custom-user","password":"p$!\\x"}))
        file.chmod(0o600)
        assert hub.settings()["username"] == "custom-user" and hub.settings()["password"] == "p$!\\x"
        file.write_text(json.dumps({"url":"","username":"","password":""}))
        assert hub.settings() == {}
        file.chmod(0o644)
        reject(503,hub.settings)
        file.unlink()
        file.symlink_to(data / "absent")
        reject(503,hub.settings)
    print("PASS: private live Matter Hub configuration, old environment fallback and explicit disable")

with patch.object(hub,"_get",side_effect=lambda cfg,path:responses[path]):
    assert hub.probe(cfg)["status"]=="ok" and hub.probe(cfg)["bridge_count"]==1
with patch.object(hub,"_get",side_effect=HTTPException(503,"Matter Hub local authentication or access policy refused")):
    assert hub.probe(cfg)=={"status":"authentication_or_policy_required"}
print("PASS: local setup and Doctor use the bounded shared read-only probe")
