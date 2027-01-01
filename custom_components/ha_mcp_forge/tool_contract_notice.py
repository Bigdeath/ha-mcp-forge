"""HA-local notice for actual changes to the advertised MCP tool contract."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

NOTIFICATION_ID = "ha_mcp_forge_tool_contract_changed"
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_TOOL = re.compile(r"ha_[a-z0-9_]{1,80}\Z")
MAX_TOOLS = 256
MAX_STATE = 96 * 1024


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def snapshot(release, contract, catalogue):
    """Hash the exact full tool schemas/metadata; exclude instance identity."""
    if (not isinstance(release, str) or not _VERSION.fullmatch(release)
            or not isinstance(contract, str) or not _VERSION.fullmatch(contract)):
        raise ValueError("Invalid MCP release or contract version")
    rows = catalogue.get("tools") if isinstance(catalogue, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_TOOLS:
        raise ValueError("Invalid MCP tool catalogue")
    tools = {}
    for value in rows:
        if not isinstance(value, dict):
            raise ValueError("Invalid MCP tool definition")
        tool = copy.deepcopy(value)
        name = tool.get("name")
        if not isinstance(name, str) or not _TOOL.fullmatch(name) or name in tools:
            raise ValueError("Invalid or duplicate MCP tool name")
        target = tool["inputSchema"]["properties"]["target_server"]
        if not isinstance(target.get("enum"), list) or len(target["enum"]) != 1:
            raise ValueError("Missing target server binding")
        # A local rename is not a software update. Keep the rest of the schema
        # (including the presence of the mandatory target parameter) intact.
        target["enum"] = ["<instance>"]
        tools[name] = digest(tool)
    return {"release": release, "contract": contract, "tools": tools}


def _valid_snapshot(value):
    return (isinstance(value, dict) and set(value) == {"release", "contract", "tools"}
            and all(isinstance(value[k], str) and _VERSION.fullmatch(value[k])
                    for k in ("release", "contract"))
            and isinstance(value["tools"], dict) and 1 <= len(value["tools"]) <= MAX_TOOLS
            and all(isinstance(k, str) and _TOOL.fullmatch(k) and isinstance(v, str)
                    and _HASH.fullmatch(v) for k, v in value["tools"].items()))


def change(previous, current):
    if previous["contract"] == current["contract"] and previous["tools"] == current["tools"]:
        return None
    old, new = previous["tools"], current["tools"]
    return {
        "id": digest([previous, current]),
        "from_release": previous["release"], "to_release": current["release"],
        "from_contract": previous["contract"], "to_contract": current["contract"],
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
    }


def _valid_notice(value):
    fields = {"id", "from_release", "to_release", "from_contract", "to_contract",
              "added", "removed", "changed"}
    return (isinstance(value, dict) and set(value) == fields
            and isinstance(value["id"], str) and _HASH.fullmatch(value["id"])
            and all(isinstance(value[k], str) and _VERSION.fullmatch(value[k])
                    for k in ("from_release", "to_release", "from_contract", "to_contract"))
            and all(isinstance(value[k], list) and len(value[k]) <= MAX_TOOLS
                    and all(isinstance(n, str) and _TOOL.fullmatch(n) for n in value[k])
                    for k in ("added", "removed", "changed")))


class ToolContractNotice:
    """Persist bounded metadata only; never credentials, schema payloads or client data."""

    def __init__(self, hass, root):
        self.hass = hass
        self.path = Path(root) / "tool-contract.json"
        self.lock = asyncio.Lock()
        self.pending = None
        self.interface_update = None

    def _load(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > MAX_STATE:
                raise ValueError("Invalid contract metadata file")
            state = json.loads(stream.read(MAX_STATE + 1))
        base_fields = {"schema", "current", "pending", "notified"}
        if (not isinstance(state, dict) or set(state) not in (base_fields, base_fields | {"interface_update"})
                or state["schema"] != 1 or not _valid_snapshot(state["current"])
                or (state["pending"] is not None and not _valid_notice(state["pending"]))
                or type(state["notified"]) is not bool):
            raise ValueError("Invalid contract metadata")
        interface = state.setdefault("interface_update", None)
        if interface is not None and (not isinstance(interface, dict)
                or set(interface) != {"from_release", "to_release"}
                or not all(isinstance(interface[k], str) and _VERSION.fullmatch(interface[k]) for k in interface)
                or interface["to_release"] != state["current"]["release"]):
            raise ValueError("Invalid interface update metadata")
        return state

    def _save(self, state):
        raw = json.dumps(state, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > MAX_STATE:
            raise ValueError("Contract metadata too large")
        fd, tmp = tempfile.mkstemp(prefix=".tool-contract-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
            fd = os.open(self.path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def _message(self, notice):
        de = str(self.hass.config.language).lower().startswith("de")
        version = f"{notice['from_release']} → {notice['to_release']}"
        counts = tuple(len(notice[k]) for k in ("added", "removed", "changed"))
        if de:
            return (
                "HA MCP Forge: Werkzeuge aktualisieren",
                f"Das Update {version} hat den MCP-Werkzeugvertrag geändert.\n\n"
                f"Vertrag {notice['from_contract']} → {notice['to_contract']}; "
                f"{counts[0]} neu, {counts[1]} entfernt, {counts[2]} geändert.\n\n"
                "Aktualisiere den Werkzeugkatalog in deinen verbundenen KI-Assistenten. "
                "Bei Bedarf die Verbindung neu laden. Die Schritte findest du in "
                "[HA MCP Forge – Einrichtung](/ha-mcp-forge). "
                "Bestehende Zugangsdaten bleiben unverändert.",
            )
        return (
            "HA MCP Forge: refresh tools",
            f"Update {version} changed the MCP tool contract.\n\n"
            f"Contract {notice['from_contract']} → {notice['to_contract']}; "
            f"{counts[0]} added, {counts[1]} removed, {counts[2]} changed.\n\n"
            "Refresh the tool catalogue in your connected AI assistants; reload the "
            "connection if necessary. See [HA MCP Forge – Setup](/ha-mcp-forge). "
            "Existing credentials are unchanged.",
        )

    async def observe(self, current):
        """Call only after the actual loaded release has started."""
        from homeassistant.components import persistent_notification
        if not _valid_snapshot(current):
            raise ValueError("Invalid current MCP contract")
        async with self.lock:
            state = await self.hass.async_add_executor_job(self._load)
            if state is None:
                # A first installation (or first release with this mechanism)
                # cannot infer what an earlier client saw. Establish a baseline.
                state = {"schema": 1, "current": current, "pending": None, "notified": False, "interface_update": None}
                await self.hass.async_add_executor_job(self._save, state)
            elif state["current"] != current:
                prior = state["current"]
                notice = change(prior, current) if prior["release"] != current["release"] else None
                if prior["release"] != current["release"]:
                    state["interface_update"] = {"from_release": prior["release"], "to_release": current["release"]}
                if notice:
                    state["pending"], state["notified"] = notice, False
                state["current"] = current
                await self.hass.async_add_executor_job(self._save, state)
            self.pending = state["pending"]
            self.interface_update = state["interface_update"]
            if self.pending and not state["notified"]:
                title, message = self._message(self.pending)
                persistent_notification.async_create(self.hass, message, title=title,
                                                     notification_id=NOTIFICATION_ID)
                state["notified"] = True
                await self.hass.async_add_executor_job(self._save, state)

    async def acknowledge(self, ident):
        from homeassistant.components import persistent_notification
        async with self.lock:
            state = await self.hass.async_add_executor_job(self._load)
            if not state or not state["pending"] or state["pending"]["id"] != ident:
                raise ValueError("The tool update notice has changed or was already acknowledged")
            state["pending"], state["notified"] = None, False
            await self.hass.async_add_executor_job(self._save, state)
            self.pending = None
            persistent_notification.async_dismiss(self.hass, NOTIFICATION_ID)
            return {"acknowledged": True}
