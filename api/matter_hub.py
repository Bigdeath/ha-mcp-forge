"""Optional, read-only Home Assistant Matter Hub adapter.

Only the locally configured origin is contacted. Contract: RiDDiX HAMH
bridge-data.ts, endpoint-data.ts and matter-api.ts (b25b5674).
Diagnostic fields: upstream v2.1.2 bridge-data.ts, health-api.ts, logs-api.ts.
"""

if __package__:
    from .settings import settings as instance_settings
else:
    from settings import settings as instance_settings

import ipaddress
import json
import os
from pathlib import Path
import stat
import re
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

DOMAIN = "matter_hub"
COMMANDS = {"@matter_hub_status": (), "@matter_hub_bridges": (),
            "@matter_hub_label_audit": ("bridge_id", "label_id"),
            "@matter_hub_mapping_audit": ("bridge_id",), "@matter_hub_duplicate_exports": ("bridge_id",),
            "@matter_hub_diagnostics": ("bridge_id",), "@matter_hub_logs": ()}
OPTIONAL_FIELDS = {"@matter_hub_diagnostics": ("limit", "offset"),
                   "@matter_hub_logs": ("level", "limit", "offset")}

IDENT = re.compile(r"[A-Za-z0-9_-]{1,128}")
ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 10000


def validate_config(url, username="", password=""):
    """Local administrator settings, never request input or an ingress token."""
    try:
        if not all(isinstance(v, str) and len(v) <= 512 and not any(ord(c) < 32 or ord(c) == 127 for c in v)
                   for v in (url, username, password)):
            raise ValueError
        if not url:
            if username or password:
                raise ValueError
            return {}
        p = urlsplit(url)
        if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in {"", "/"} or not 1 <= (p.port or (443 if p.scheme == "https" else 80)) <= 65535:
            raise ValueError
        host = p.hostname
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9_.-]*[a-zA-Z0-9])?", host):
                raise ValueError from None
        else:
            if ip.is_link_local or ip.is_unspecified or ip.is_multicast or not (ip.is_private or ip.is_loopback):
                raise ValueError
        if bool(username) != bool(password) or ":" in username:
            raise ValueError
        return {"url": url.rstrip("/"), "username": username, "password": password}
    except (ValueError, TypeError):
        raise ValueError("Invalid local Matter Hub origin or credentials") from None


def settings():
    try:
        # Docker setup uses a private, live-read file in the existing data
        # directory, just like Node-RED. HAOS options and earlier deployments
        # keep the environment fallback; an explicit empty file disables it.
        root = instance_settings.get("BACKUP_ROOT")
        if root and instance_settings.get("FORGE_DEPLOYMENT_KIND") != "haos_app":
            path = Path(root).parent / "matter-hub.json"
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                pass
            else:
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 8192:
                        raise ValueError
                    raw = json.loads(stream.read(8193))
                    if not isinstance(raw, dict) or set(raw) != {"url", "username", "password"}:
                        raise ValueError
                    return validate_config(raw["url"], raw["username"], raw["password"])
        return validate_config(instance_settings.get("MATTER_HUB_URL", ""), instance_settings.get("MATTER_HUB_USERNAME", ""),
                               instance_settings.get("MATTER_HUB_PASSWORD", ""))
    except (ValueError, OSError, TypeError):
        raise HTTPException(503, "Invalid local Matter Hub configuration") from None


def descriptor():
    try:
        configured = bool(settings())
        status = "configured" if configured else "not_configured"
    except HTTPException:
        configured, status = False, "invalid_configuration"
    return {"domain": DOMAIN, "kind": "external_service", "status": status, "configured": configured,
            "read_only": True, "deployment": "locally_configured_origin", "commands": list(COMMANDS),
            "native_ha_integration": False, "setup": "HA MCP Forge → Settings → Optional connections" if instance_settings.get("FORGE_DEPLOYMENT_KIND") == "native" else "ha-gpt matter-hub-setup or HAOS app options"}


def _get(cfg, path):
    # No redirect, environment proxy, caller URL, or credentials in the
    # returned errors. TLS verification remains enabled.
    try:
        auth = (cfg["username"], cfg["password"]) if cfg["username"] else None
        deadline = time.monotonic() + 10
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False, auth=auth) as client:
            with client.stream("GET", cfg["url"] + path, headers={"Accept": "application/json"}) as response:
                if response.status_code in {401, 403}:
                    raise HTTPException(503, "Matter Hub local authentication or access policy refused")
                if response.status_code not in ({200, 503} if path in {"/api/health", "/api/health/detailed"} else {200}):
                    raise HTTPException(502, "Matter Hub API endpoint unavailable")
                if "application/json" not in response.headers.get("content-type", "").lower():
                    raise HTTPException(502, "Matter Hub endpoint did not return JSON")
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > MAX_BYTES or time.monotonic() > deadline:
                        raise HTTPException(502, "Matter Hub response exceeded read budget")
                    body.extend(chunk)
                return json.loads(body)
    except (httpx.HTTPError, ValueError, RecursionError):
        raise HTTPException(502, "Matter Hub read failed") from None


def _rows(raw, kind):
    if not isinstance(raw, list) or len(raw) > MAX_ROWS or any(not isinstance(row, dict) for row in raw):
        raise HTTPException(502, "Unrecognized " + kind + " inventory")
    return raw


def _id(value):
    return isinstance(value, str) and IDENT.fullmatch(value) is not None


def _text(value, cfg):
    if not isinstance(value, str) or not 0 < len(value) <= 256:
        return None
    if any(secret and secret in value for secret in (cfg["username"], cfg["password"])):
        return "[redacted]"
    return value


# Only explicit diagnostic fields leave the configured origin. Never forward
# pairing data, raw fabric/session identities, arbitrary log context or URLs.
_SENSITIVE_DIAGNOSTIC = re.compile(r"(?i)password|passwd|secret|credential|(?:access|refresh|bearer)[ _-]?token|\btoken\b|authorization|\bbearer\b|\bbasic\s+|private[ _-]?key|\bpairing\b|passcode|\bPIN\b|qr[ _-]?code|(?:api|network)[ _-]?key|discriminator")
def _diagnostic_text(value, cfg):
    if not isinstance(value, str) or not value:
        return None
    if _SENSITIVE_DIAGNOSTIC.search(value) or any(v and v in value for v in (cfg["username"], cfg["password"])):
        return "[redacted potentially sensitive diagnostic]"
    value = re.sub(r"https?://[^\s]+", "[URL redacted]", value, flags=re.I)
    value = re.sub(r"\b[A-Za-z0-9_=-]{32,}\b|\b\d{8,}\b|\b\d{4}-\d{3}-\d{4}\b", "[identifier redacted]", value)
    value = " ".join(value.split())
    return value[:512]

def _number(value):
    return value if type(value) is int and 0 <= value <= 2**31-1 else None

def _type_id(value):
    return f"0x{value:04x}" if type(value) is int and 0 <= value <= 0xffffffff else None

def _warning_rows(raw, cfg):
    result=[]
    for row in _rows(raw, "Matter Hub controller warning"):
        if not _entity_id(row.get("entityId")) or not _id(row.get("controller")) or _type_id(row.get("deviceTypeId")) is None:
            raise HTTPException(502,"Unrecognized Matter Hub controller warning")
        result.append({"entity_id":row["entityId"],"matter_type_id":_type_id(row["deviceTypeId"]),
                       "controller":row["controller"],"controller_label":_diagnostic_text(row.get("controllerLabel"),cfg),
                       "note":_diagnostic_text(row.get("note"),cfg)})
    return result

def _issue_rows(raw, cfg):
    result=[]
    for row in _rows(raw,"Matter Hub entity diagnostics"):
        if not _entity_id(row.get("entityId")) or row.get("status") not in ("ok","failed","limited"):
            raise HTTPException(502,"Unrecognized Matter Hub entity diagnostic")
        if row["status"]=="ok":continue
        output={"entity_id":row["entityId"],"status":row["status"],"matter_type_id":_type_id(row.get("deviceTypeId")),
                "reason":_diagnostic_text(row.get("reason"),cfg),"failed_at":_diagnostic_text(row.get("failedAt"),cfg)}
        unsupported=row.get("unsupportedBy",[])
        output["unsupported_by"]=[{"controller":r["controller"],"controller_label":_diagnostic_text(r.get("controllerLabel"),cfg),
                                   "note":_diagnostic_text(r.get("note"),cfg)} for r in _rows(unsupported,"Matter Hub controller issue") if _id(r.get("controller"))]
        result.append(output)
    return result

def _diagnostics(cfg, payload):
    raw=_get(cfg,"/api/health/detailed")
    if not isinstance(raw,dict) or raw.get("status") not in ("healthy","degraded","unhealthy"):
        raise HTTPException(502,"Unrecognized Matter Hub detailed health response")
    found=[r for r in _rows(raw.get("bridgeDetails"),"Matter Hub detailed bridge") if r.get("id")==payload["bridge_id"]]
    if len(found)!=1:raise HTTPException(404 if not found else 502,"Matter Hub diagnostic bridge not found or ambiguous")
    row=found[0];limit=payload.get("limit",40);offset=payload.get("offset",0)
    warnings=_warning_rows(row["controllerWarnings"],cfg) if "controllerWarnings" in row else None
    issues=_issue_rows(row["entityDiagnostics"],cfg) if "entityDiagnostics" in row else None
    def page(rows):
        if rows is None:return {"available":False,"items":[],"total_count":None,"next_offset":None}
        return {"available":True,"items":rows[offset:offset+limit],"total_count":len(rows),"next_offset":offset+limit if offset+limit<len(rows) else None}
    connectivity=row.get("connectivity") if isinstance(row.get("connectivity"),dict) else {}
    rec=raw.get("recovery") if isinstance(raw.get("recovery"),dict) else {}
    return {"hub_status":raw["status"],"bridge_id":row["id"],"bridge_name":_diagnostic_text(row.get("name"),cfg),
            "bridge_status":row.get("status") if row.get("status") in ("starting","running","stopped","failed") else None,
            "status_reason":_diagnostic_text(row.get("statusReason"),cfg),"device_count":_number(row.get("deviceCount")),
            "failed_entity_count":_number(row.get("failedEntityCount")),"controller_warnings":page(warnings),
            "entity_issues":page(issues),"sessions":_number(connectivity.get("totalSessions")),
            "subscriptions":_number(connectivity.get("totalSubscriptions")),
            "recovery":{"enabled":rec.get("enabled") if type(rec.get("enabled")) is bool else None,
                        "count":_number(rec.get("recoveryCount")),"last_attempt":_diagnostic_text(rec.get("lastRecoveryAttempt"),cfg)},
            "note":"Upstream advisory and bridge diagnostics; actual smart-home controller display is not independently verified.","writes_performed":False}

def _logs(cfg,p):
    from urllib.parse import urlencode
    level=p.get("level","error,warn");limit=p.get("limit",30);offset=p.get("offset",0)
    raw=_get(cfg,"/api/logs?"+urlencode({"level":level,"limit":limit,"offset":offset}))
    if not isinstance(raw,dict) or type(raw.get("total")) is not int or raw["total"]<0 or raw.get("limit")!=limit or raw.get("offset")!=offset:
        raise HTTPException(502,"Unrecognized Matter Hub log page")
    rows=_rows(raw.get("entries"),"Matter Hub log")
    if len(rows)>limit:raise HTTPException(502,"Matter Hub log page exceeds requested limit")
    result=[]
    for row in rows:
        value=row.get("level");level_name=value.lower() if isinstance(value,str) else None
        if level_name not in ("error","warn","info","debug","fatal","trace","notice","warning","success"):raise HTTPException(502,"Unrecognized Matter Hub log level")
        result.append({"level":level_name,"timestamp":_diagnostic_text(row.get("timestamp"),cfg),
                       "facility":_diagnostic_text(row.get("facility"),cfg),"message":_diagnostic_text(row.get("message"),cfg)})
    return {"entries":result,"total_count":raw["total"],"next_offset":offset+len(rows) if rows and offset+len(rows)<raw["total"] else None,
            "source":"Matter Hub in-memory log buffer; no historical completeness guarantee","writes_performed":False}

def _bridges(cfg):
    raw = _rows(_get(cfg, "/api/matter/bridges"), "Matter Hub bridge")
    result = []
    ids = set()
    for row in raw:
        bid = row.get("id")
        if not _id(bid) or bid in ids or row.get("status") not in ("starting", "running", "stopped", "failed"):
            raise HTTPException(502, "Unrecognized Matter Hub bridge metadata")
        ids.add(bid)
        filt = row.get("filter")
        if not isinstance(filt, dict):
            raise HTTPException(502, "Unrecognized Matter Hub bridge filter")
        # Only label rules leave this adapter; arbitrary regexes and unrelated
        # configuration are not exposed or evaluated.
        out = {"bridge_id": bid, "name": _text(row.get("name"), cfg), "status": row["status"],
               "commissioned": None, "label_filters": {}, "other_filter_count": 0}
        comm = row.get("commissioning")
        if isinstance(comm, dict) and type(comm.get("isCommissioned")) is bool:
            out["commissioned"] = comm["isCommissioned"]
        for key in ("include", "exclude"):
            rules = _rows(filt.get(key), "Matter Hub filter")
            out["label_filters"][key] = []
            for rule in rules:
                if rule.get("type") in ("label", "entity_label", "device_label"):
                    value = _text(rule.get("value"), cfg)
                    if value is None:
                        raise HTTPException(502, "Unrecognized Matter Hub label rule")
                    out["label_filters"][key].append({"type": rule["type"], "value": value})
                else:
                    out["other_filter_count"] += 1
        mode = filt.get("includeMode", "any")
        if mode not in ("any", "all"):
            raise HTTPException(502, "Unrecognized Matter Hub include mode")
        out["include_mode"] = mode
        warning_rows=_warning_rows(row["controllerWarnings"],cfg) if "controllerWarnings" in row else None
        out["controller_warning_count"]=len(warning_rows) if warning_rows is not None else None
        out["controller_warnings"]=warning_rows[:20] if warning_rows is not None else None
        out["more_controller_warnings"]=len(warning_rows)>20 if warning_rows is not None else None
        result.append(out)
    return result


def _endpoint_entities(tree, details=None, cfg=None):
    """Read only HA registry entity IDs embedded in upstream endpoint state.
    Never infer entity identity from a Matter endpoint name or stable ID.
    """
    stack = [(tree, 0)]
    seen = set()
    count = 0
    unknown = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > MAX_ROWS or depth > 32 or not isinstance(node, dict):
            raise HTTPException(502, "Matter Hub endpoint tree exceeds supported bounds")
        parts = _rows(node.get("parts"), "Matter Hub endpoint")
        state = node.get("state")
        if not isinstance(state, dict):
            raise HTTPException(502, "Unrecognized Matter Hub endpoint state")
        ha = state.get("homeAssistantEntity", {})
        entity = ha.get("entity", {}) if isinstance(ha, dict) else {}
        eid = entity.get("entity_id") if isinstance(entity, dict) else None
        if _entity_id(eid):
            seen.add(eid)
            if details is not None:
                typ = node.get("type")
                type_id = typ.get("id") if isinstance(typ, dict) else None
                node_type = typ.get("name") if isinstance(typ, dict) else None
                name = None
                for field in ("bridgedDeviceBasicInformation", "basicInformation"):
                    info = state.get(field)
                    if isinstance(info, dict):
                        name = _text(info.get("nodeLabel"), cfg)
                        if name:
                            break
                number = node.get("endpoint")
                details.append({"entity_id": eid,
                                "endpoint": number if type(number) is int and 0 <= number <= 65535 else None,
                                "matter_type_id": type_id if isinstance(type_id, str) and re.fullmatch(r"0x[0-9a-fA-F]{1,8}", type_id) else None,
                                "matter_type": _text(node_type, cfg), "matter_name": name})
        elif not parts:
            unknown += 1
        stack.extend((part, depth + 1) for part in parts)
    return seen, unknown


def _label_audit(cfg, payload, registry):
    bridges = _bridges(cfg)
    bridge = next((b for b in bridges if b["bridge_id"] == payload["bridge_id"]), None)
    if bridge is None:
        raise HTTPException(404, "Matter Hub bridge not found")
    label = payload["label_id"]
    labels = _rows(registry("config/label_registry/list"), "HA label")
    matching = [r for r in labels if r.get("label_id") == label]
    if len(matching) != 1:
        raise HTTPException(404, "HA label ID not found or ambiguous")
    hub_labels = _rows(_get(cfg, "/api/matter/labels"), "Matter Hub label")
    consistent = any(r.get("label_id") == label and r.get("name") == matching[0].get("name") for r in hub_labels)
    devices = _rows(registry("config/device_registry/list"), "HA device")
    entities = _rows(registry("config/entity_registry/list"), "HA entity")
    # Require explicit label arrays; missing fields do not silently become
    # empty labels. This also detects unsupported older registry shapes.
    def labels_of(row):
        data = row.get("labels")
        if not isinstance(data, (tuple, list)) or any(not isinstance(x, str) for x in data):
            raise HTTPException(502, "HA registry label metadata unavailable")
        return set(data)
    device_ids = {d["id"] for d in devices if _id(d.get("id")) and label in labels_of(d)}
    expected = {}
    all_entities = set()
    for row in entities:
        eid = row.get("entity_id")
        if not isinstance(eid, str) or not ENTITY.fullmatch(eid) or eid in all_entities:
            raise HTTPException(502, "Unrecognized HA entity registry identity")
        all_entities.add(eid)
        direct = label in labels_of(row)
        device_id = row.get("device_id")
        inherited = isinstance(device_id, str) and device_id in device_ids
        if direct or inherited:
            expected[eid] = {"entity_id": eid, "entity_label": direct, "device_label": inherited,
                             "disabled": bool(row.get("disabled_by")), "hidden": bool(row.get("hidden_by"))}
    exposed, unknown = _endpoint_entities(_get(cfg, "/api/matter/bridges/" + bridge["bridge_id"] + "/devices"))
    # Label resolution uses explicit registry name/ID matches only. Report a
    # review candidate rather than replicating the hub's regex/filter engine.
    label_name = matching[0].get("name")
    label_values = {label.casefold()}
    if isinstance(label_name, str):
        label_values.add(label_name.casefold())
    include_types = sorted({rule["type"] for rule in bridge["label_filters"]["include"]
                            if rule["value"].casefold() in label_values})
    exclude_types = sorted({rule["type"] for rule in bridge["label_filters"]["exclude"]
                            if rule["value"].casefold() in label_values})
    review = []
    if not consistent:
        review.append("verify_hub_ha_connection_and_label_registry")
    if not include_types:
        review.append("verify_selected_label_is_intentionally_included")
    if exclude_types:
        review.append("review_selected_label_exclusion_before_changing_filters")
    if any(row["device_label"] and not row["entity_label"] for row in expected.values()) and "device_label" not in include_types:
        review.append("review_device_label_rule_vs_entity_labels")
    if any(row["entity_label"] for row in expected.values()) and not set(include_types) & {"entity_label", "label"}:
        review.append("review_entity_label_rule_vs_device_labels")
    for eid, row in expected.items():
        row["observed_on_bridge"] = eid in exposed
        row["suggestion"] = ("none" if eid in exposed else "review_disabled_or_hidden" if row["disabled"] or row["hidden"]
                             else "review_bridge_filter_and_entity_support")
    return {"bridge": bridge, "label_id": label, "hub_label_registry_matches": consistent,
            "label_rule_review": {"include_types": include_types, "exclude_types": exclude_types, "suggestions": review},
            "labeled_entities": sorted(expected.values(), key=lambda r: r["entity_id"]),
            "observed_without_selected_label": sorted((exposed & all_entities) - expected.keys()),
            "observed_not_in_local_registry": sorted(exposed - all_entities), "unidentified_leaf_endpoints": unknown,
            "comparison_complete": False, "controller_inventory_verified": False, "writes_performed": False,
            "note": "Review only: device and entity labels differ. Complex filters, mappings, composed devices, unsupported or hidden entities and cache lag can explain differences. Hub must be configured for this HA; equal label metadata is not proof of identity. Alexa-side presence is not verified."}


def _bridge_by_id(cfg, bridge_id):
    bridges = _bridges(cfg)
    bridge = next((b for b in bridges if b["bridge_id"] == bridge_id), None)
    if bridge is None:
        raise HTTPException(404, "Matter Hub bridge not found")
    return bridge, bridges


def _entity_id(value):
    return isinstance(value, str) and len(value) <= 256 and ENTITY.fullmatch(value) is not None


def _mapping_audit(cfg, bridge_id, registry):
    bridge, _ = _bridge_by_id(cfg, bridge_id)
    details = []
    exposed, unknown = _endpoint_entities(_get(cfg, "/api/matter/bridges/" + bridge_id + "/devices"), details, cfg)
    raw = _get(cfg, "/api/entity-mappings/" + bridge_id)
    if not isinstance(raw, dict) or raw.get("bridgeId") != bridge_id:
        raise HTTPException(502, "Unrecognized Matter Hub mapping metadata")
    mappings = _rows(raw.get("mappings"), "Matter Hub mapping")
    entities = _rows(registry("config/entity_registry/list"), "HA entity")
    # Only current, exact registry identities; no automatic join by friendly name.
    by_id = {}
    groups = {}
    for row in entities:
        eid, did = row.get("entity_id"), row.get("device_id")
        if not _entity_id(eid) or eid in by_id:
            raise HTTPException(502, "Unrecognized HA entity registry identity")
        by_id[eid] = row
        if _id(did):
            groups.setdefault(did, []).append(eid)
    projected = []
    seen = set()
    for row in mappings:
        eid = row.get("entityId")
        if not _entity_id(eid) or eid in seen:
            raise HTTPException(502, "Unrecognized Matter Hub mapping identity")
        seen.add(eid)
        composed = _rows(row.get("composedEntities", []), "Matter Hub composed mapping")
        subrows = []
        for sub in composed:
            subid = sub.get("entityId")
            if not _entity_id(subid):
                raise HTTPException(502, "Unrecognized Matter Hub composed entity identity")
            subrows.append({"entity_id": subid, "matter_device_type": _text(sub.get("matterDeviceType"), cfg),
                            "observed_on_bridge": subid in exposed,
                            "same_ha_device": bool(by_id.get(eid, {}).get("device_id")) and
                            by_id.get(eid, {}).get("device_id") == by_id.get(subid, {}).get("device_id")})
        projected.append({"entity_id": eid, "configured_name": _text(row.get("customName"), cfg),
                          "configured_matter_type": _text(row.get("matterDeviceType"), cfg),
                          "disabled": row.get("disabled") if type(row.get("disabled")) is bool else None,
                          "observed_on_bridge": eid in exposed, "exists_in_ha": eid in by_id,
                          "composed_entities": subrows})
    suggestions = []
    # Only show related registered entities on the same physical HA device,
    # including non-exported ones. No automatic grouping or type decisions.
    for did, members in groups.items():
        observed = sorted(set(members) & exposed)
        if observed and len(members) > 1:
            suggestions.append({"device_id": did, "observed_entity_ids": observed,
                                "related_entity_ids": sorted(set(members) - exposed),
                                "suggestion": "review_supported_grouping_and_diagnostic_entities"})
    return {"bridge": bridge, "mappings": projected, "observed_endpoints": details,
            "related_ha_devices": suggestions, "unidentified_leaf_endpoints": unknown,
            "controller_inventory_verified": False, "writes_performed": False,
            "note": "Mapping and endpoint inventory are observations; related entities are not automatically compatible or suitable for export. Review identities, supported types and user intent."}


def _duplicate_exports(cfg, bridge_id):
    selected, bridges = _bridge_by_id(cfg, bridge_id)
    # Bounded by bridge count. Never claim an exhaustive absence if a
    # bridge is stopped, unavailable, or lacks verifiable endpoint identity.
    if len(bridges) > 8:
        raise HTTPException(422, "Duplicate export check supports at most eight configured bridges")
    chosen = set()
    others = {}
    coverage = []
    repeated_within = []
    for bridge in [selected] + [b for b in bridges if b["bridge_id"] != bridge_id]:
        bid = bridge["bridge_id"]
        if bridge["status"] != "running":
            coverage.append({"bridge_id": bid, "status": "not_running"})
            continue
        details = []
        try:
            exposed, unknown = _endpoint_entities(_get(cfg, "/api/matter/bridges/" + bid + "/devices"), details, cfg)
        except HTTPException as exc:
            coverage.append({"bridge_id": bid, "status": "unavailable", "http_status": exc.status_code})
            continue
        coverage.append({"bridge_id": bid, "status": "observed", "unidentified_leaf_endpoints": unknown})
        if bid == bridge_id:
            chosen = exposed
            by_entity = {}
            for row in details:
                by_entity.setdefault(row["entity_id"], []).append(row["endpoint"])
            repeated_within = [{"entity_id": eid, "endpoints": endpoints} for eid, endpoints in by_entity.items()
                               if len(endpoints) > 1]
        else:
            for eid in exposed:
                others.setdefault(eid, []).append(bid)
    return {"bridge_id": bridge_id, "cross_bridge_candidates": [
        {"entity_id": eid, "other_bridge_ids": sorted(others[eid])}
        for eid in sorted(chosen & others.keys())], "multiple_endpoints_same_entity": repeated_within,
        "coverage": coverage, "comparison_complete": False, "controller_inventory_verified": False,
        "writes_performed": False, "note": "Repeated exports may be intentional on different controllers or composed endpoints. Review only; no removal proposal without controller and identity checks."}


def probe(cfg):
    """Bounded read-only connectivity and contract check; no raw output."""
    try:
        if not cfg:
            return {"status": "not_configured"}
        raw = _get(cfg, "/api/health")
        if not isinstance(raw, dict) or raw.get("status") not in ("healthy", "degraded", "unhealthy"):
            return {"status": "invalid_response"}
        services = raw.get("services")
        ha = services.get("homeAssistant") if isinstance(services, dict) else None
        connected = ha.get("connected") if isinstance(ha, dict) else None
        if raw["status"] != "healthy" or connected is not True:
            return {"status": "hub_unhealthy_or_ha_disconnected"}
        return {"status": "ok", "version": _text(raw.get("version"), cfg),
                "bridge_count": len(_bridges(cfg)), "ha_connected": True,
                "same_ha_identity_verified": False}
    except HTTPException as exc:
        if exc.detail == "Matter Hub local authentication or access policy refused":
            return {"status": "authentication_or_policy_required"}
        return {"status": "unavailable"}


def execute(command, payload, registry):
    if command not in COMMANDS:
        raise HTTPException(403, "Matter Hub supports only explicit read commands")
    if not isinstance(payload,dict) or not set(COMMANDS[command])<=set(payload)<=set(COMMANDS[command])|set(OPTIONAL_FIELDS.get(command,())) or any(not _id(payload[k]) for k in COMMANDS[command]):
        raise HTTPException(422,"Invalid Matter Hub read fields")
    if command in OPTIONAL_FIELDS:
        if ("limit" in payload and (type(payload["limit"]) is not int or not 1<=payload["limit"]<=100)) or ("offset" in payload and (type(payload["offset"]) is not int or not 0<=payload["offset"]<=10000)):
            raise HTTPException(422,"Invalid Matter Hub diagnostic page")
        if command=="@matter_hub_logs" and payload.get("level","error,warn") not in ("error,warn","error","warn","info","debug"):
            raise HTTPException(422,"Invalid Matter Hub log level")
    cfg = settings()
    if not cfg:
        if command == "@matter_hub_status":
            return descriptor()
        raise HTTPException(503, "Matter Hub is not configured locally")
    if command == "@matter_hub_status":
        raw = _get(cfg, "/api/health")
        if not isinstance(raw, dict) or raw.get("status") not in ("healthy", "degraded", "unhealthy"):
            raise HTTPException(502, "Unrecognized Matter Hub health response")
        services = raw.get("services")
        ha = services.get("homeAssistant") if isinstance(services, dict) else None
        connected = ha.get("connected") if isinstance(ha, dict) else None
        return {**descriptor(), "status": raw["status"], "version": _text(raw.get("version"), cfg),
                "ha_connected": connected if type(connected) is bool else None}
    if command == "@matter_hub_bridges":
        return {"bridges": _bridges(cfg), "controller_inventory_verified": False}
    if command == "@matter_hub_diagnostics":
        return _diagnostics(cfg,payload)
    if command == "@matter_hub_logs":
        return _logs(cfg,payload)
    if command == "@matter_hub_mapping_audit":
        return _mapping_audit(cfg, payload["bridge_id"], registry)
    if command == "@matter_hub_duplicate_exports":
        return _duplicate_exports(cfg, payload["bridge_id"])
    return _label_audit(cfg, payload, registry)
