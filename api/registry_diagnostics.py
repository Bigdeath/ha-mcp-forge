"""Read-only registry consistency diagnostics, without integration secrets.

Snapshots from HA are independent reads: a reload or an intentional disabled
entity can explain discrepancies. Results are observations, never a deletion plan.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException


def _index(rows: Any, key: str, source: str) -> dict[str, dict]:
    if not isinstance(rows, list):
        raise HTTPException(502, f"Invalid {source} snapshot")
    index = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or not row[key] or row[key] in index:
            raise HTTPException(502, f"Invalid or duplicate ID in {source} snapshot")
        index[row[key]] = row
    return index


def inspect_registry(entities, states, devices, areas, config_entries, *, mode="issues", domain=None, query=None):
    """Linear join of five validated snapshots; return only safe metadata."""
    registry = _index(entities, "entity_id", "entity registry")
    runtime = _index(states, "entity_id", "state")
    device_index = _index(devices, "id", "device registry")
    area_index = _index(areas, "area_id", "area registry")
    entry_index = _index(config_entries, "entry_id", "config entry")
    for row in runtime.values():
        if not isinstance(row.get("state"), str):
            raise HTTPException(502, "Invalid state snapshot")
    if mode not in {"issues", "all"}:
        raise HTTPException(422, "mode must be issues or all")
    if domain is not None and (not isinstance(domain, str) or not domain):
        raise HTTPException(422, "domain must be a non-empty string")
    if query is not None and (not isinstance(query, str) or not query):
        raise HTTPException(422, "q must be a non-empty string")
    needle = query.casefold() if query else None
    result = []
    for entity_id, entity in registry.items():
        if domain and entity.get("platform") != domain:
            continue
        state = runtime.get(entity_id)
        device_id = entity.get("device_id")
        area_id = entity.get("area_id")
        entry_id = entity.get("config_entry_id")
        for field in (device_id, area_id, entry_id):
            if field is not None and not isinstance(field, str):
                raise HTTPException(502, "Invalid registry reference")
        device = device_index.get(device_id)
        entry = entry_index.get(entry_id)
        disabled = entity.get("disabled_by") is not None
        flags = []
        if not disabled:
            if state is None:
                flags.append("state_missing")
            elif state["state"] in {"unknown", "unavailable"}:
                flags.append("state_" + state["state"])
        if device_id and device is None:
            flags.append("device_reference_missing")
        if area_id and area_id not in area_index:
            flags.append("area_reference_missing")
        if entry_id and entry is None:
            flags.append("config_entry_reference_missing")
        if entry and entry.get("state") not in (None, "loaded") and not disabled:
            flags.append("config_entry_not_loaded")
        if mode == "issues" and not flags:
            continue
        name = entity.get("name") or entity.get("original_name")
        if needle and not any(needle in str(value or "").casefold() for value in (entity_id, name, entity.get("platform"))):
            continue
        # No integration credentials, config entry data/options or state attributes.
        result.append({"entity_id": entity_id, "name": name, "platform": entity.get("platform"),
                       "disabled_by": entity.get("disabled_by"), "device_id": device_id,
                       "area_id": area_id, "config_entry_id": entry_id,
                       "config_entry_state": entry.get("state") if entry else None,
                       "runtime_state": ("missing" if state is None else state["state"]
                                         if state["state"] in {"unknown", "unavailable"} else "present"),
                       "observations": flags})
    return result
