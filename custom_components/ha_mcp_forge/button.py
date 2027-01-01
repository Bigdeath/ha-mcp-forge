"""Local human administrator OAuth lifecycle controls; no credential state."""
from homeassistant.components.button import ButtonEntity
from .settings_entities import ForgeSetting

class OAuthButton(ForgeSetting,ButtonEntity):
    def __init__(self,coordinator,key,method):
        super().__init__(coordinator,key);self.method=method
    @property
    def available(self):return self.coordinator.runtime.ready
    async def async_press(self):
        await self.require_admin()
        await getattr(self.coordinator.runtime,self.method)()

async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=entry.runtime_data.diagnostics
    async_add_entities([OAuthButton(coordinator,"revoke_oauth_all","revoke_oauth_all"),
                        OAuthButton(coordinator,"rotate_oauth_password","rotate_oauth")])
