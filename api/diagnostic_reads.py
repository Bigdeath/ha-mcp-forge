"""Small, explicitly scoped read-only diagnostics. Never forward raw payloads.

Commands use the installed HA runtime APIs, not generic WS execution. No
subscription is started, no MQTT publishes, no voice capture or cloud changes.
"""
from __future__ import annotations

import re
from fastapi import HTTPException

COMMANDS = {
    "@mqtt_device": (["device_id"], ["limit", "offset", "include_topics"]),
    "@bluetooth_scanners": ([], []),
    "@cloud_status": ([], []),
    "@assist_devices": ([], ["limit", "offset"]),
    "@assist_runs": (["pipeline_id"], ["limit", "offset"]),
    "@assist_run": (["pipeline_id", "run_id"], ["limit", "offset"]),
}
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
SAFE_CODE = re.compile(r"[A-Za-z0-9_.-]{1,96}")
SENSITIVE_TOPIC = re.compile(r"(?i)password|passwd|secret|token|credential|api[_-]?key|authorization|cookie|private[_-]?key")


def fail(status, message):
    raise HTTPException(status, message)


def short(value, max_length=256):
    return value[:max_length] if isinstance(value, str) else None


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        fail(422, "Exact diagnostic identifier required")
    return value


def rows(value, maximum=50000):
    if not isinstance(value, list) or len(value) > maximum or any(not isinstance(x, dict) for x in value):
        fail(502, "Unexpected diagnostic inventory")
    return value


def page(items, limit, offset):
    return {"items": items[offset:offset+limit], "total": len(items),
            "offset": offset, "returned": min(limit, max(0, len(items)-offset)),
            "next_offset": offset+limit if offset+limit < len(items) else None}


def scalar(row, keys):
    return {k: (short(row[k]) if isinstance(row[k], str) else row[k])
            for k in keys if k in row and type(row[k]) in (str, bool, int, type(None))}


def read(command, payload, *, config, ws, redact, bluetooth=None):
    if command not in COMMANDS:
        fail(404, "Unsupported diagnostic command")
    required, optional = COMMANDS[command]
    if not isinstance(payload, dict) or not set(required) <= set(payload) <= set(required+optional):
        fail(422, "Unexpected diagnostic parameters")
    limit, offset = payload.get("limit", 20), payload.get("offset", 0)
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 50000:
        fail(422, "Invalid diagnostic page")
    info = config()
    components = info.get("components") if isinstance(info, dict) else None
    if not isinstance(components, list):
        fail(502, "Component inventory unavailable")
    domain = ("mqtt" if command == "@mqtt_device" else "bluetooth" if command == "@bluetooth_scanners"
              else "cloud" if command == "@cloud_status" else "assist_pipeline")
    if not any(isinstance(c, str) and (c == domain or c.startswith(domain+".")) for c in components):
        return {"status": "not_loaded", "integration": domain}
    if command == "@bluetooth_scanners":
        if bluetooth is None:
            return {"status": "not_supported", "integration": domain, "note": "Requires the Home Assistant integration installation."}
        result = bluetooth()
        if not isinstance(result, dict):
            fail(502, "Bluetooth scanner inventory unavailable")
        scanners = rows(result.get("scanners"), 100)
        fields = ("name", "adapter", "scanner_type", "connectable", "scanning", "current_mode", "requested_mode")
        count=result.get("total",len(scanners))
        if type(count) is not int or count < len(scanners):fail(502,"Bluetooth scanner count unavailable")
        return redact({"status": "ok", "scanner_count": count, "truncated":count>len(scanners), "scanners": [scalar(x, fields) for x in scanners]})
    if command == "@cloud_status":
        raw = ws({"type": "cloud/status"}, timeout=15)
        if not isinstance(raw, dict) or type(raw.get("logged_in")) is not bool:
            fail(502, "Cloud status unavailable")
        # No identity, domain, subscription/account data, certificate or cloud preferences.
        return redact({"status": "ok", **scalar(raw, ("logged_in", "cloud", "remote_connected", "remote_certificate_status",
            "http_use_ssl", "active_subscription", "alexa_registered", "google_registered", "google_local_connected"))})
    if command == "@mqtt_device":
        device = identifier(payload["device_id"])
        topics = payload.get("include_topics", False)
        if type(topics) is not bool:
            fail(422, "include_topics must be boolean")
        devices = rows(ws({"type": "config/device_registry/list"}, timeout=15))
        found = [r for r in devices if r.get("id") == device]
        if len(found) != 1:
            fail(404, "Device not found")
        entries = rows(ws({"type": "config/entity_registry/list"}, timeout=15))
        owns = {r.get("entity_id") for r in entries if r.get("device_id") == device and
                r.get("platform") == "mqtt" and isinstance(r.get("entity_id"),str)}
        if not owns:
            fail(409, "Device has no MQTT registry entities")
        raw = ws({"type": "mqtt/device/debug_info", "device_id": device}, timeout=15)
        if not isinstance(raw, dict):
            fail(502, "MQTT diagnostics unavailable")
        result = []
        for entity in rows(raw.get("entities")):
            if entity.get("entity_id") not in owns:
                continue
            item = {"entity_id": entity["entity_id"]}
            for direction in ("subscriptions", "transmitted"):
                streams = rows(entity.get(direction, []), 10000)
                summaries = []
                for stream in streams:
                    msgs = rows(stream.get("messages", []), 10000)
                    last = msgs[-1] if msgs else {}
                    entry = {"messages": len(msgs), "last": scalar(last, ("time","qos","retain"))}
                    if topics:
                        topic=short(stream.get("topic"))
                        entry["topic"] = "[REDACTED]" if topic and SENSITIVE_TOPIC.search(topic) else topic
                    summaries.append(entry)
                item[direction+"_count"] = len(summaries)
                item[direction+"_message_count"] = sum(x["messages"] for x in summaries)
                if topics:
                    item[direction] = summaries[:20]
                    item[direction+"_truncated"] = len(summaries) > 20
            result.append(item)
        return redact({"status": "ok", "device_id": device, "registered_mqtt_entities":len(owns),
                       "payloads_included": False, **page(sorted(result,key=lambda r:r["entity_id"]),limit,offset)})
    if command == "@assist_devices":
        devices = rows(ws({"type": "assist_pipeline/device/list"}, timeout=15))
        return redact({"status":"ok",**page([scalar(r,("device_id","pipeline_entity")) for r in devices],limit,offset)})
    pipeline = identifier(payload["pipeline_id"])
    inventory = ws({"type": "assist_pipeline/pipeline/list"}, timeout=15)
    if not isinstance(inventory, dict) or pipeline not in {r.get("id") for r in rows(inventory.get("pipelines"))}:
        fail(404, "Assist pipeline not found")
    runs = ws({"type":"assist_pipeline/pipeline_debug/list","pipeline_id":pipeline},timeout=15)
    if not isinstance(runs,dict):
        fail(502,"Assist debug inventory unavailable")
    recent = rows(runs.get("pipeline_runs"))
    if command == "@assist_runs":
        recent = sorted(recent, key=lambda r:str(r.get("timestamp","")), reverse=True)
        return redact({"status":"ok","pipeline_id":pipeline,**page([scalar(r,("pipeline_run_id","timestamp")) for r in recent],limit,offset)})
    run = identifier(payload["run_id"])
    if run not in {r.get("pipeline_run_id") for r in recent}:
        fail(404,"Assist debug run not found")
    detail = ws({"type":"assist_pipeline/pipeline_debug/get","pipeline_id":pipeline,"pipeline_run_id":run},timeout=15)
    if not isinstance(detail,dict):
        fail(502,"Assist debug result unavailable")
    events = []
    for event in rows(detail.get("events"),10000):
        item=scalar(event,("type","timestamp"))
        data=event.get("data")
        if isinstance(data,dict):
            code=data.get("code")
            if isinstance(code,str) and SAFE_CODE.fullmatch(code):item["error_code"]=code
        events.append(item)
    return redact({"status":"ok","pipeline_id":pipeline,"run_id":run,"transcripts_included":False,**page(events,limit,offset)})
