"""Configuration entities: human HA admins only, except emergency lock-down."""
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from .diagnostics_entities import ForgeDiagnosticEntity

GROUPS=("restart","host_restart","service_restart","updates","installations","destructive","security")
MODES=("block","confirm","allow")

class ForgeSetting(ForgeDiagnosticEntity):
    _attr_entity_category=EntityCategory.CONFIG

    async def require_admin(self):
        context=self._context
        user_id=context.user_id if context else None
        runtime=self.coordinator.runtime
        if not runtime.ready:raise HomeAssistantError("HA MCP Forge is unavailable")
        user=await self.hass.auth.async_get_user(user_id) if user_id else None
        if user and user.is_active and user.is_admin and not user.system_generated:return
        raise HomeAssistantError("Only a human Home Assistant administrator may change HA MCP Forge security settings")
