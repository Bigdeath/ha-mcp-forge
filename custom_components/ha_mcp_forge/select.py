"""One native selection for each existing critical-action policy."""
from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError
from .settings_entities import ForgeSetting,GROUPS,MODES

class RiskSelection(ForgeSetting, SelectEntity):
    _attr_options=list(MODES)
    def __init__(self,coordinator,group):
        super().__init__(coordinator,"risk_"+group);self.policy_group=group
    @property
    def current_option(self):return (self.coordinator.data or {}).get(self.key)
    async def async_select_option(self,option):
        if option not in MODES:raise HomeAssistantError("Invalid approval mode")
        await self.require_admin()
        await self.coordinator.runtime.risk_set(self.policy_group,option)

from .access_entities import AccessSetting,register_access_entities

class AccessMode(AccessSetting,SelectEntity):
    _attr_options=["read_only","read_write"]
    def __init__(self,coordinator,access):super().__init__(coordinator,access,"mode")
    @property
    def current_option(self):return ("read_only" if self.access["read_only"] else "read_write") if self.access else None
    async def async_select_option(self,option):
        if option not in self.options:raise HomeAssistantError("Invalid access mode")
        await self.change(read_only=option=="read_only")

async def async_setup_entry(hass,entry,async_add_entities):
    async_add_entities([RiskSelection(entry.runtime_data.diagnostics,group) for group in GROUPS])
    register_access_entities(hass,entry,async_add_entities,lambda c,a:[AccessMode(c,a)],"select")
