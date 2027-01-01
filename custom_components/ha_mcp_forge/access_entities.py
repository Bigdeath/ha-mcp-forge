"""One device per MCP access, without duplicating the Forge server."""
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers import device_registry as dr, entity_registry as er
from .const import DOMAIN
from .settings_entities import ForgeSetting
from .diagnostics_entities import ForgeDiagnosticEntity

class AccessSetting(ForgeSetting):
    def __init__(self,coordinator,access,key):
        super().__init__(coordinator,"access_"+key)
        self.access_id=access["id"]
        self._attr_unique_id=f"{coordinator.entry_id}_access_{self.access_id}_{key}"
        self._attr_device_info=access_device(coordinator,access)
    @property
    def access(self):
        return next((a for a in (self.coordinator.data or {}).get("accesses",[]) if a["id"]==self.access_id),None)
    @property
    def available(self):
        return self.coordinator.last_update_success and self.access is not None
    async def change(self,**changes):
        await self.require_admin()
        v=self.access
        if not v:raise ValueError("Access unavailable")
        await self.coordinator.runtime.access_change(self.access_id,changes.get("label",v["label"]),changes.get("enabled",v["enabled"]),changes.get("read_only",v["read_only"]))

def access_display_name(hass,access):
    if access.get("default_label")=="local" and str(hass.config.language).lower().startswith("de"):
        return "Lokal"
    return access["label"]


def access_device(coordinator,access):
    registry=dr.async_get(coordinator.hass)
    identifier=(DOMAIN,coordinator.entry_id)
    # The parent can be requested before its first platform entity is added.
    # Register exactly the existing server identity and use its actual ID,
    # not the deprecated cross-entry identifier lookup or via_device tuple.
    parent=registry.async_get_device_by_identifier(identifier,coordinator.entry_id)
    if parent is None:
        parent=registry.async_get_or_create(config_entry_id=coordinator.entry_id,identifiers={identifier},
            name="HA MCP Forge",manufacturer="HA MCP Forge",entry_type=DeviceEntryType.SERVICE)
    return DeviceInfo(identifiers={(DOMAIN,coordinator.entry_id+"_access_"+access["id"])},
                      via_device_id=parent.id,name=access_display_name(coordinator.hass,access),
                      manufacturer="HA MCP Forge",entry_type=DeviceEntryType.SERVICE)

class AccessDiagnostic(ForgeDiagnosticEntity):
    def __init__(self,coordinator,access,key):
        super().__init__(coordinator,"access_"+key)
        self.access_id=access["id"]
        self._attr_unique_id=f"{coordinator.entry_id}_access_{self.access_id}_{key}"
        self._attr_device_info=access_device(coordinator,access)
    @property
    def access(self):
        return next((a for a in (self.coordinator.data or {}).get("accesses",[]) if a["id"]==self.access_id),None)
    @property
    def available(self):
        return self.coordinator.last_update_success and self.access is not None

def register_access_entities(hass,entry,async_add_entities,factory,platform):
    coordinator=entry.runtime_data.diagnostics
    known={}
    def refresh():
        data=coordinator.data or {}
        # A temporary unavailable data source must not delete user registry entries.
        if "accesses" not in data:return
        current={row["id"]:row for row in data["accesses"]}
        for aid,access in current.items():
            ident=(DOMAIN,entry.entry_id+"_access_"+aid)
            registry=dr.async_get(hass)
            child_lookup=getattr(registry,"async_get_child_device_by_identifier",None)
            device=(child_lookup(ident,entry.entry_id) if child_lookup else None) or registry.async_get_device_by_identifier(ident,entry.entry_id)
            name=access_display_name(hass,access)
            if device and device.name!=name:
                registry.async_update_device(device.id,name=name)
            if aid not in known:
                known[aid]=factory(coordinator,access)
                async_add_entities(known[aid])
        for aid in set(known)-set(current):
            for entity in known.pop(aid):
                uid=entity.unique_id
                eid=er.async_get(hass).async_get_entity_id(platform,DOMAIN,uid)
                if eid:er.async_get(hass).async_remove(eid)
    entry.async_on_unload(coordinator.async_add_listener(refresh))
    refresh()
