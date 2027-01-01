"""Native Home Assistant restart repair, explicitly confirmed by a local HA admin."""
try:
    import probatio as vol
except ImportError:
    import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from .const import DOMAIN
from .panel import ASSET_VERSION
from .native_server import flow_admin
from .restart_notice import ISSUE_ID, installed_version, create_restart_issue, clear_restart_notice


class ForgeRestartFlow(RepairsFlow):
    """Use HA's standard confirmation UI and restart service, never a shell action."""

    async def async_step_init(self, user_input=None):
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, ISSUE_ID)
        self.version = (issue.translation_placeholders or {}).get("version") if issue else None
        return await self.async_step_confirm_restart()

    async def async_step_confirm_restart(self, user_input=None):
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, ISSUE_ID)
        version = (issue.translation_placeholders or {}).get("version") if issue else None
        if not issue or not issue.is_fixable or not version:
            return self.async_abort(reason="stale_notice")
        try:
            current = await self.hass.async_add_executor_job(installed_version)
        except (OSError, ValueError, KeyError):
            return self.async_abort(reason="stale_notice")
        if current == ASSET_VERSION:
            await clear_restart_notice(self.hass)
            return self.async_abort(reason="stale_notice")
        if current != version:
            # A second install can update the files without requiring an
            # additional restart of its own. Preserve the existing pending
            # restart and display the actual newly installed version.
            if not await create_restart_issue(self.hass,current):
                return self.async_abort(reason="stale_notice")
            version = current
        if version != self.version:
            # Version changed while the dialog was open: show the updated
            # confirmation and never interpret the old click as approval.
            self.version = version
            user_input = None
        errors = {}
        if user_input is not None:
            try:flow_admin()
            except PermissionError:return self.async_abort(reason="approval_stale")
            # Never interrupt an active backup/restore. Do not assume a sensor
            # exists: read HA's actual manager if the backup integration is loaded.
            if "backup" in self.hass.config.components:
                try:
                    from homeassistant.components.backup import async_get_manager
                    if str(async_get_manager(self.hass).state) != "idle":
                        errors["base"] = "backup_busy"
                except (HomeAssistantError, AttributeError, ImportError):
                    errors["base"] = "backup_busy"
            if not errors:
                try:
                    await self.hass.services.async_call("homeassistant", "restart", blocking=True)
                except HomeAssistantError:
                    errors["base"] = "restart_failed"
                else:
                    return self.async_create_entry(title="", data={})
        return self.async_show_form(step_id="confirm_restart", data_schema=vol.Schema({}),
                                    description_placeholders={"version": version}, errors=errors)


class ForgeApprovalFlow(RepairsFlow):
    def __init__(self,ident):self.ident=ident

    async def async_step_init(self,user_input=None):
        return await self.async_step_decision(user_input)

    async def async_step_decision(self,user_input=None):
        from .admin_notify import pending_plan,summary,current_runtime
        plan=await pending_plan(self.hass,self.ident)
        if plan is None:return self.async_abort(reason="approval_stale")
        german=str(self.hass.config.language).lower().startswith("de")
        errors={}
        if user_input is not None:
            try:flow_admin()
            except PermissionError:return self.async_abort(reason="approval_stale")
            decision=user_input.get("decision")
            if decision in {"approve","deny"}:
                runtime=current_runtime(self.hass.data.get(DOMAIN,{}))
                try:
                    if not runtime:raise ValueError
                    await runtime.risk_decide(self.ident,decision=="approve")
                except Exception:errors["base"]="approval_stale"
                else:return self.async_create_entry(title="",data={})
        return self.async_show_form(step_id="decision",data_schema=vol.Schema({vol.Required("decision"):vol.In({"approve":"Freigeben" if german else "Approve","deny":"Ablehnen" if german else "Decline"})}),description_placeholders={"summary":summary(plan,german)},errors=errors)


async def async_create_fix_flow(hass, issue_id, data):
    if issue_id==ISSUE_ID:return ForgeRestartFlow()
    from .admin_notify import PREFIX,HASH
    if isinstance(issue_id,str) and issue_id.startswith(PREFIX) and HASH.fullmatch(issue_id[len(PREFIX):]):
        return ForgeApprovalFlow(issue_id[len(PREFIX):])
    return None
