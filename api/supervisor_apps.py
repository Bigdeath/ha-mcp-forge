"""Fixed read-only discovery of optional Supervisor apps via HA Core.

No Supervisor role, token, app config, raw logs, arbitrary endpoints or
network scanning: only the documented installed-app inventory GET.
"""
import re
from fastapi import HTTPException

COMMAND = "@supervisor_apps"
DOMAIN = "external_services"
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+~-]{0,79}")
SERVICES = {
    "nodered": ("nodered", "node_red"),
    "zigbee2mqtt": ("zigbee2mqtt", "zigbee2mqtt_edge"),
    "matter_hub": ("home_assistant_matter_hub", "home-assistant-matter-hub", "matter_hub", "matter-hub", "hamh", "hamh-alpha", "hamh-testing"),
}

def candidate_slug(slug):
    for service, suffixes in SERVICES.items():
        if any(slug == suffix or slug.endswith("_" + suffix) for suffix in suffixes):
            return service
    return None

def inventory(raw):
    """Project only known slug candidates; never emit app options or URLs."""
    rows = raw.get("addons") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or len(rows) > 1024:
        raise ValueError("Invalid app inventory")
    output, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid app inventory row")
        slug = row.get("slug")
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug in seen:
            raise ValueError("Invalid app slug")
        seen.add(slug)
        service = candidate_slug(slug)
        if service is None or row.get("installed") is False:
            continue
        version = row.get("version")
        # Current API supplies installed explicitly; legacy list may only
        # supply installed version. Unknown records are not installed proof.
        if row.get("installed") is not True and not isinstance(version, str):
            continue
        state = row.get("state")
        output.append({"service": service, "slug": slug,
                       "installed_inventory_verified": True,
                       "version": version if isinstance(version, str) and VERSION.fullmatch(version) else None,
                       "state": state if state in ("started", "stopped", "startup", "shutdown", "error", "unknown") else None,
                       "update_available": row.get("update_available") if type(row.get("update_available")) is bool else None,
                       "reachable_verified": False, "binding_to_current_ha_verified": False})
    return sorted(output, key=lambda x: (x["service"], x["slug"]))

def discover(config_read, ws_read):
    result = {"status": "unavailable", "candidates": [], "complete": False,
              "transport": "ha_core_supervisor_inventory", "logs_available": False}
    try:
        config = config_read()
        components = config.get("components") if isinstance(config, dict) else None
        if not isinstance(components, list) or any(not isinstance(x, str) for x in components):
            return result
        if "hassio" not in components and not any(x.startswith("hassio.") for x in components):
            return {**result, "status": "not_available_on_current_ha"}
        # Do not proxy any caller-provided endpoint, method, params or payload.
        raw = ws_read({"type": "supervisor/api", "endpoint": "/addons", "method": "get", "timeout": 10})
        return {**result, "status": "inventory_read", "candidates": inventory(raw)}
    except (HTTPException, OSError, ValueError, TypeError, TimeoutError):
        return result

def function_descriptor():
    return {"domain": DOMAIN, "name": COMMAND, "transport": "integration_read",
            "evidence": "fixed_ha_core_supervisor_inventory", "access": "read",
            "required_fields": [], "optional_fields": [],
            "call": {"type": "integration", "domain": DOMAIN, "command": COMMAND}}


def select_log_app(config_read,ws_read,service,requested_slug=None):
    """Select only from actual installed app inventory."""
    if service not in ("zigbee2mqtt","nodered"):raise HTTPException(422,"Unsupported app log source")
    state=discover(config_read,ws_read)
    if state["status"]!="inventory_read":return None
    candidates=[r for r in state["candidates"] if r["service"]==service]
    if requested_slug is not None:
        if not isinstance(requested_slug,str) or not SLUG.fullmatch(requested_slug):raise HTTPException(422,"Invalid installed app identifier")
        if not any(r["slug"]==requested_slug for r in candidates):raise HTTPException(404,"App not in verified installed inventory")
        return requested_slug
    started=[r for r in candidates if r["state"]=="started"]
    if len(started)==1:return started[0]["slug"]
    if len(candidates)==1:return candidates[0]["slug"]
    if len(candidates)>1:raise HTTPException(409,{"message":"Several app log sources; choose an installed app","candidates":[r["slug"] for r in candidates]})
    return None

def setup_candidates(candidates,ws_read):
    """Project only fixed local origins from actual installed app metadata.
    No secrets or app options leave the Supervisor response; no reachability
    claim is made. The normal service setup verifies the selected address."""
    output=[]
    for row in candidates[:12]:
        service,slug=row["service"],row["slug"]
        item={k:row[k] for k in ("service","slug","state")}
        if service in {"nodered","matter_hub"} and SLUG.fullmatch(slug) and candidate_slug(slug)==service:
            try:
                raw=ws_read({"type":"supervisor/api","endpoint":f"/addons/{slug}/info","method":"get","timeout":8})
                hostname=raw.get("hostname") if isinstance(raw,dict) else None
                network=raw.get("network") if isinstance(raw,dict) else None
                port={"nodered":1880,"matter_hub":8482}[service]
                # Supervisor supplies the actual app hostname. Do not invent
                # an address or substitute an unverified advertised host.
                if isinstance(hostname,str) and hostname==slug.replace("_","-") and isinstance(network,dict) and f"{port}/tcp" in network:
                    item["suggested_url"]=f"http://{hostname}:{port}"
            except (HTTPException,OSError,ValueError,TypeError,TimeoutError):
                pass
        output.append(item)
    return output
