"""Set up the native HA MCP Forge server, without a legacy backend choice."""
import uuid
try:
    import probatio as vol
except ImportError:
    import voluptuous as vol
from homeassistant import config_entries
from .const import DOMAIN, CONF_SERVER, CONF_PUBLIC


class ForgeConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION=1

    async def async_step_user(self,user_input=None):
        if self._async_current_entries():return self.async_abort(reason="already_configured")
        return await self.async_step_native(user_input)

    async def async_step_native(self,user_input=None):
        from .native_server import create_native_entry_data,discover_public_origin,validate_identity
        if self._async_current_entries():return self.async_abort(reason="already_configured")
        errors={};origin=discover_public_origin(self.hass)
        if not hasattr(self,"_proposed_id"):self._proposed_id="forge-"+uuid.uuid4().hex[:12]
        if user_input is not None:
            try:
                if user_input.get("confirm") is not True:raise ValueError
                try:
                    server_id,chosen_origin=validate_identity(user_input.get(CONF_SERVER,self._proposed_id),user_input.get(CONF_PUBLIC,origin or ""))
                except ValueError:
                    errors["base"]="invalid_identity"
                    raise
                await self.async_set_unique_id(DOMAIN);self._abort_if_unique_id_configured()
                data=await create_native_entry_data(self.hass,server_id,"" if chosen_origin==origin else chosen_origin)
                return self.async_create_entry(title="HA MCP Forge",data=data)
            except (OSError,ValueError,RuntimeError,TimeoutError):errors.setdefault("base","native_setup_failed")
        return self.async_show_form(step_id="native",data_schema=vol.Schema({
            vol.Required(CONF_SERVER,default=(user_input or {}).get(CONF_SERVER,self._proposed_id)):str,
            vol.Optional(CONF_PUBLIC,default=(user_input or {}).get(CONF_PUBLIC,origin or "")):str,
            vol.Required("confirm",default=False):bool}),description_placeholders={"origin":origin or "—"},errors=errors)

    @staticmethod
    def async_get_options_flow(config_entry):return ForgeAdminOptionsFlow()


class ForgeAdminOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self,user_input=None):return self.async_abort(reason="managed_in_panel")
