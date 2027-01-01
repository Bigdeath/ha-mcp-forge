"""Conservative, read-only post-write verification for narrowly supported services.

A successful service-call response means HA accepted the request; it does not
necessarily mean the target state has already changed. Ambiguous operations
must remain explicitly unverified rather than inventing success.
"""
from __future__ import annotations

from urllib.parse import quote
import re
from typing import Any
import httpx

# Domains that expose an on/off state and have a conventional turn_on/turn_off.
# Intentionally exclude scripts, scenes, automations, locks, covers, etc.
_SWITCHABLE = frozenset({"light", "switch", "fan", "input_boolean"})


def expected_service_state(action: str, payload: Any) -> tuple[str, str] | None:
    if action != "service" or not isinstance(payload, dict):
        return None
    domain = payload.get("domain")
    service = payload.get("service")
    if domain not in _SWITCHABLE or service not in ("turn_on", "turn_off"):
        return None
    target = payload.get("target")
    if not isinstance(target, dict) or set(target) != {"entity_id"}:
        return None
    entity = target.get("entity_id")
    # Reject generic/list/area/device targets. One exact entity only.
    if not isinstance(entity, str) or not entity.startswith(domain + ".") or not entity.split(".",1)[1]:
        return None
    if "," in entity or " " in entity or "/" in entity or "?" in entity or "#" in entity:
        return None
    if isinstance(payload.get("service_data"), dict) and "entity_id" in payload["service_data"]:
        return None
    return entity, ("on" if service == "turn_on" else "off")


async def verify_service_write(app: Any, action: str, payload: Any,
                               headers: dict[str, str]) -> dict[str, Any]:
    # Local todo items are read back by stable UID rather than by a possibly
    # ambiguous display summary. Keep descriptions out of the verification
    # response and never reissue a state-changing call.
    if action=="service" and isinstance(payload,dict) and payload.get("domain")=="todo" and payload.get("service") in {"update_item","remove_item"}:
        target=payload.get("target");data=payload.get("service_data")
        if isinstance(target,dict) and set(target)=={"entity_id"} and isinstance(target["entity_id"],str) and re.fullmatch(r"todo\.[a-z0-9_]+",target["entity_id"]) and isinstance(data,dict):
            uid=data.get("item")
            if isinstance(uid,str) and re.fullmatch(r"[a-zA-Z0-9-]{8,128}",uid):
                # For safe verification require the exact UID form (UUID or
                # other identifier without spaces); ambiguous summaries are
                # not accepted as identity proof if they happen to match.
                entity=target["entity_id"];service=payload["service"]
                fields={"status":"status","rename":"summary","description":"description"}
                expected={fields[k]:v for k,v in data.items() if k in fields}
                supported=set(data)<=({"item",*fields} if service=="update_item" else {"item"})
                if supported and (expected or service=="remove_item"):
                    try:
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://ha-gpt-internal",timeout=8) as client:
                            response=await client.post("/ha/read-batch",headers=headers,json={"requests":[{"type":"todo","entity_id":entity,"summary_only":False,"q":uid,"limit":10}]})
                        item=response.json()["results"][0]
                        if response.status_code!=200 or not item.get("ok") or item.get("next_cursor"):
                            raise ValueError("Todo readback unavailable")
                        current=[v for v in item["result"]["items"] if isinstance(v,dict) and v.get("uid")==uid]
                        # Removal by unrecognized summary cannot prove target
                        # identity; only UUID-shaped IDs get absence proof.
                        if service=="remove_item" and not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}",uid):
                            return {"status":"not_supported","entity_id":entity,"read_only":True}
                        matched=not current if service=="remove_item" else len(current)==1 and all(current[0].get(k)==v for k,v in expected.items())
                        return {"status":"confirmed" if matched else "not_confirmed","entity_id":entity,"item_uid":uid,"verified_fields":["absence"] if service=="remove_item" and matched else sorted(expected) if matched else [],"read_only":True}
                    except Exception:
                        return {"status":"unavailable","entity_id":entity,"read_only":True}
    target = expected_service_state(action, payload)
    if target is None:
        return {"status": "not_supported", "read_only": True,
                "note": "No safe generic postcondition is defined for this operation."}
    entity, expected = target
    try:
        # The request uses the app's normal authenticated GET endpoint, not HA
        # direct access. Do not retry a write when this read fails or disagrees.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://ha-gpt-internal", timeout=5.0) as client:
            response = await client.get("/ha/state/" + quote(entity, safe=""),
                                        headers=headers)
        if response.status_code != 200:
            return {"status": "unavailable", "entity_id": entity,
                    "expected_state": expected, "http_status": response.status_code,
                    "read_only": True}
        data = response.json()
        actual = data.get("state") if isinstance(data, dict) else None
        if not isinstance(actual, str):
            return {"status": "unavailable", "entity_id": entity,
                    "expected_state": expected, "read_only": True}
        return {"status": "confirmed" if actual == expected else "not_confirmed",
                "entity_id": entity, "expected_state": expected,
                "actual_state": actual, "read_only": True}
    except Exception:
        return {"status": "unavailable", "entity_id": entity,
                "expected_state": expected, "read_only": True}
