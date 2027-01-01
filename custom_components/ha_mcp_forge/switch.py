"""External-access configuration switch, not a local server shutdown."""
from homeassistant.components.switch import SwitchEntity
from .settings_entities import ForgeSetting

class ExternalAccess(ForgeSetting, SwitchEntity):
    # Operational cut-off is a control; credential and permission changes are configuration.
    _attr_entity_category=None
    def __init__(self,coordinator):super().__init__(coordinator,"external_access")
    @property
    def is_on(self):return (self.coordinator.data or {}).get(self.key)
    async def async_turn_on(self,**kwargs):
        await self.require_admin()
        await self.coordinator.runtime.external(True)
    async def async_turn_off(self,**kwargs):
        await self.require_admin()
        await self.coordinator.runtime.external(False)

class RestartAfterUpdate(ForgeSetting, SwitchEntity):
    def __init__(self,coordinator):super().__init__(coordinator,"restart_after_update")
    @property
    def is_on(self):return (self.coordinator.data or {}).get(self.key)
    async def async_turn_on(self,**kwargs):
        await self.require_admin();await self.coordinator.runtime.restart_after_update_set(True)
    async def async_turn_off(self,**kwargs):
        await self.require_admin();await self.coordinator.runtime.restart_after_update_set(False)

from .access_entities import AccessSetting,register_access_entities

class AccessEnabled(AccessSetting,SwitchEntity):
    _attr_entity_category=None
    def __init__(self,coordinator,access):super().__init__(coordinator,access,"enabled")
    @property
    def is_on(self):return self.access["enabled"] if self.access else None
    async def async_turn_on(self,**kwargs):await self.change(enabled=True)
    async def async_turn_off(self,**kwargs):await self.change(enabled=False)

async def async_setup_entry(hass,entry,async_add_entities):
    c=entry.runtime_data.diagnostics
    async_add_entities([ExternalAccess(c),RestartAfterUpdate(c)])
    register_access_entities(hass,entry,async_add_entities,lambda c,a:[AccessEnabled(c,a)],"switch")
