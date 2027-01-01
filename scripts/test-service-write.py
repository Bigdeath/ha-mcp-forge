#!/usr/bin/env python3
import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import warnings
warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette\.testclient` is deprecated")
from fastapi.testclient import TestClient

with TemporaryDirectory() as tmp:
    os.environ.update(
        CONFIG_ROOT=tmp,
        BACKUP_ROOT=tmp,
        HA_URL="http://ha:8123",
        HA_TOKEN="fake-ha-token",
        API_KEY="fake-api-key",
    )
    os.environ.setdefault("MCP_SERVER_ID", "testserver")
    app_path = Path(__file__).resolve().parents[1] / "api" / "app.py"
    spec = importlib.util.spec_from_file_location("api_service_write", app_path)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)

    required = {"domain", "service", "target", "service_data", "return_response"}
    assert required.issubset(api.ServiceCallRequest.model_fields), api.ServiceCallRequest.model_fields

    client = TestClient(api.app)
    sent = []

    def fake_ws(command, timeout=60):
        sent.append(command)
        if command["service"] == "get_items":
            items = [] if len(sent) == 1 else [{"uid":"new-uid","summary":"HA-GPT API service-write regression test"}]
            return {"response":{"todo.fixture_notes":{"items":items}}}
        return None

    with patch.object(api, "ha_ws_command", side_effect=fake_ws):
        response = client.post(
            "/ha/service",
            headers={"Authorization": "Bearer fake-api-key"},
            json={
                "domain": "todo",
                "service": "add_item",
                "target": {"entity_id": "todo.fixture_notes"},
                "service_data": {"item": "HA-GPT API service-write regression test"},
                "return_response": False,
            },
        )

    assert response.status_code == 200, response.text
    assert [c["service"] for c in sent] == ["get_items", "add_item", "get_items"], sent
    assert sent[1:2] == [{
        "type": "call_service",
        "domain": "todo",
        "service": "add_item",
        "return_response": False,
        "target": {"entity_id": "todo.fixture_notes"},
        "service_data": {"item": "HA-GPT API service-write regression test"},
    }], sent
    body = response.json()
    assert "audit_event_id" in body and body["verified"] and body["todo_verification"]["uid"] == "new-uid", body

    entity = "todo.fixture_notes"
    command = sent[1]
    snapshot = lambda items: {"response": {entity: {"items": items}}}
    new = {"uid": "new-uid", "summary": command["service_data"]["item"]}
    lost = api.HTTPException(502, {"code": "upstream_outcome_unknown"})
    with patch.object(api, "ha_ws_command", side_effect=[snapshot([]), lost, snapshot([new])]) as ws:
        result = api._verified_todo_add(command)
        assert result["verified"] and result["recovered_after_disconnect"] and ws.call_count == 3
    with patch.object(api, "ha_ws_command", side_effect=[snapshot([]), lost, snapshot([])]) as ws:
        try:
            api._verified_todo_add(command)
            raise AssertionError("Unknown write must not be replayed")
        except api.HTTPException as exc:
            assert exc is lost and ws.call_count == 3
    with patch.object(api, "ha_ws_command", side_effect=lost) as ws:
        try:
            api._verified_todo_add(command)
            raise AssertionError("Failed precheck must block write")
        except api.HTTPException as exc:
            assert exc.status_code == 409 and ws.call_count == 1
    assert api._ha_ws_retryable_read(sent[0]) and not api._ha_ws_retryable_read(command)
    print("EXPECTED: ambiguous ToDo write not replayed; failed precheck blocks write")
    with patch.object(api, "_mdi_catalog", return_value={"home"}):
        api._validate_mdi_icon("mdi:home")
        try:
            api._validate_mdi_icon("mdi:not-a-real-icon")
            raise AssertionError("unknown MDI accepted")
        except api.HTTPException as exc:
            assert exc.status_code == 422
    print("EXPECTED: unknown MDI rejected with available catalog")
    assert api.DashboardManageRequest(operation="create", url_path="api-test", title="Test")
    try:
        api.DashboardManageRequest(operation="delete", url_path="api-test")
        raise AssertionError("Unconfirmed delete accepted")
    except ValueError:
        pass
    print("EXPECTED: dashboard delete without hash and confirmation rejected")

    # Firmware installs must validate all targets before sending a single
    # service call. This fixture uses no real devices or network.
    ids = ["update.device_one", "update.device_two"]
    firmware = {"device_class": "firmware", "supported_features": 21,
                "installed_version": "1.0", "latest_version": "2.0", "in_progress": False}
    registry = lambda entity: {"entity_id": entity, "platform": "shelly", "device_id": "mock-device",
                               "original_device_class": "firmware", "disabled_by": None}
    pending = lambda entity: {"entity_id": entity, "state": "on", "attributes": firmware.copy()}
    request = {"domain": "update", "service": "install", "target": {"entity_id": ids},
               "service_data": {"version": "2.0"}}
    def preflight_firmware(body):
        r = client.post("/mcp", headers={"Authorization": "Bearer fake-api-key"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "ha_write_preflight", "arguments": {
                                  "target_server": "testserver", "body": {"action": "service", "payload": body}}}})
        assert r.status_code == 200, r.text
        return r.json()["result"]
    with patch.object(api, "ha_ws_command") as ws, patch.object(api, "get_state") as state:
        assert not preflight_firmware(request)["isError"]
        for target in ({}, {"area_id": "kitchen"}, {"entity_id": ["update.omv"]},
                       {"entity_id": ["update.device_one", "update.device_one"]}):
            bad = {**request, "target": target}
            assert preflight_firmware(bad)["isError"]
            assert client.post("/ha/service", headers={"Authorization": "Bearer fake-api-key"}, json=bad).status_code == 403
        ws.assert_not_called()
        state.assert_not_called()
    completed = {**firmware, "installed_version": "2.0"}
    with patch.object(api, "get_entity_registry", side_effect=registry), \
         patch.object(api, "get_state", side_effect=[pending(ids[0]), pending(ids[1]),
                    {"state": "off", "attributes": completed}, {"state": "on", "attributes": {**firmware, "in_progress": True}}]), \
         patch.object(api, "ha_ws_command", return_value={}) as ws:
        response = client.post("/ha/service", headers={"Authorization": "Bearer fake-api-key"}, json=request)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["verified"] is False
        assert [x["status"] for x in body["firmware_verification"]] == ["confirmed", "in_progress"]
        ws.assert_called_once_with({"type": "call_service", "domain": "update", "service": "install",
                                    "return_response": False, "target": {"entity_id": ids}, "service_data": {}})
    # A user-overridden device class must not authorize a software/core update.
    with patch.object(api, "get_entity_registry", side_effect=[registry(ids[0]),
             {**registry(ids[1]), "original_device_class": None, "platform": "homeassistant"}]), \
         patch.object(api, "get_state", side_effect=pending), patch.object(api, "ha_ws_command") as ws:
        response = client.post("/ha/service", headers={"Authorization": "Bearer fake-api-key"}, json=request)
        assert response.status_code == 403, response.text
        ws.assert_not_called()
    with patch.object(api, "get_entity_registry", side_effect=registry), \
         patch.object(api, "get_state", side_effect=pending), patch.object(api, "ha_ws_command") as ws:
        response = client.post("/ha/service", headers={"Authorization": "Bearer fake-api-key"},
                               json={**request, "service_data": {"version": "3.0"}})
        assert response.status_code == 409, response.text
        ws.assert_not_called()
    print("PASS: explicit firmware targets, runtime registry/version checks, multi-target verification and critical target rejection")

    deep = api.health_deep
    # Model-only guard: health_deep now includes service_request_model when its
    # upstream HA calls are mocked as healthy.
    with patch.object(api, "ha_request", return_value={}), \
         patch.object(api, "ha_ws_command", return_value=[]), \
         patch.object(api, "_integration_catalog", return_value=([], True)):
        result = deep()
        assert result["checks"]["service_request_model"] is True, result

print("PASS: service write request model + todo.add_item wiring + deep-health guard")
