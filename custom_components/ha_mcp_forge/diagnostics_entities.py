"""Read-only operational metrics; one shared, bounded poll for all enabled entities."""
from datetime import timedelta
import logging
import sqlite3

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class ForgeDiagnostics(DataUpdateCoordinator):
    def __init__(self, hass, entry, runtime):
        self.runtime = runtime
        self.entry_id = entry.entry_id
        self.mode_revision=0
        super().__init__(hass, _LOGGER, name="HA MCP Forge diagnostics",
                         update_interval=timedelta(minutes=1), always_update=False)

    def publish_status(self):
        """Reflect an explicit local lock/start/stop immediately, without disk I/O."""
        runtime = self.runtime
        ready = bool(runtime.ready and runtime.backend)
        data = dict(self.data or {}) if ready else {}
        data.update(ready=ready, external_access=ready and runtime.gate.enabled)
        if ready:
            data["version"] = runtime.backend.app.version
        if data != self.data:
            self.async_set_updated_data(data)

    async def _async_update_data(self):
        runtime = self.runtime
        backend = runtime.backend
        metrics = {};policy={};accesses=None;mode_revision=self.mode_revision
        if runtime.ready and backend:
            try:
                # No HA network calls, request bodies, OAuth secrets or per-client data.
                metrics = await self.hass.async_add_executor_job(backend.app.state.telemetry.diagnostic_counts,getattr(self.hass.config,"time_zone","UTC"))
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                # A busy telemetry database must not make server status unavailable.
                pass
            try:
                policy=await self.hass.async_add_executor_job(backend.app.state.critical_policy.configuration)
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                pass
            try:
                accesses=await self.hass.async_add_executor_job(backend.app.state.native_access_store.inventory)
                _stats=await self.hass.async_add_executor_job(backend.app.state.telemetry.access_counts)
                for access in accesses:access.update(_stats.get(access["id"],{}))
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                accesses=None
        # A local administrator may change the gate or replace the backend while
        # the executor is working. Return current status, never a stale unlocked state.
        ready = bool(runtime.ready and runtime.backend)
        data = {"ready": ready, "external_access": ready and runtime.gate.enabled}
        if ready:
            data["version"] = runtime.backend.app.version
            if runtime.backend is backend:
                data.update(metrics)
                if accesses is not None:data["accesses"]=accesses
                elif "accesses" in (self.data or {}):data["accesses"]=self.data["accesses"]
                if mode_revision==self.mode_revision:
                    data.update({"risk_"+key:value for key,value in policy.get("groups",{}).items()})
                    if "restart_after_update" in policy:data["restart_after_update"]=policy["restart_after_update"]
                else:
                    data.update({key:value for key,value in (self.data or {}).items() if key.startswith("risk_") or key=="restart_after_update"})
        return data

    def publish_policy(self,policy):
        self.mode_revision+=1
        data=dict(self.data or {})
        data.update({"risk_"+key:value for key,value in policy.get("groups",{}).items()})
        if "restart_after_update" in policy:data["restart_after_update"]=policy["restart_after_update"]
        if data!=self.data:self.async_set_updated_data(data)



class ForgeDiagnosticEntity(CoordinatorEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, key, *, enabled=True):
        super().__init__(coordinator)
        self.key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.entry_id}_{key}"
        self._attr_entity_registry_enabled_default = enabled
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, coordinator.entry_id)},
                                            name="HA MCP Forge", manufacturer="HA MCP Forge",
                                            entry_type=DeviceEntryType.SERVICE)

    @property
    def available(self):
        return super().available and self.key in (self.coordinator.data or {})
