"""Clear only the installer reminder once the current HA code has loaded."""
import asyncio
import json
import os
import stat
import re
from pathlib import Path

NOTIFICATION_ID = "ha_mcp_forge_restart"
ISSUE_ID = "integration_restart_required"


def installed_version():
    return json.loads((Path(__file__).parent / "manifest.json").read_text())["version"]


async def create_restart_issue(hass,version):
    """Only an already loaded Forge can register its own HA repair issue."""
    from .panel import ASSET_VERSION
    from .const import DOMAIN
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.components import persistent_notification
    if not isinstance(version,str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})",version):return False
    if await hass.async_add_executor_job(installed_version)!=version or version==ASSET_VERSION:return False
    # Marketplace/HACS own their own notifications. The explicitly verified
    # manual updater, however, must produce an actionable native Repairs item.
    # HA's global restart flag alone is not an item in the Repairs list.
    manual=await hass.async_add_executor_job(manual_marker_version,hass)==version
    if not manual:
        try:
            from homeassistant.helpers.system_state import async_set_home_assistant_restart_required
        except ImportError:
            pass
        else:
            async_set_home_assistant_restart_required(hass,DOMAIN)
            ir.async_delete_issue(hass,DOMAIN,ISSUE_ID)
            persistent_notification.async_dismiss(hass,NOTIFICATION_ID)
            return True
    ir.async_create_issue(hass,DOMAIN,ISSUE_ID,is_fixable=True,is_persistent=True,
                          severity=ir.IssueSeverity.WARNING,translation_key="integration_restart_required",
                          translation_placeholders={"version":version})
    persistent_notification.async_dismiss(hass,NOTIFICATION_ID)
    return ir.async_get(hass).async_get_issue(DOMAIN,ISSUE_ID) is not None



async def clear_restart_notice(hass):
    # A config-entry reload can still run the old imported Python modules.
    # Never dismiss an installation reminder merely because files on disk are new.
    try:
        from .panel import ASSET_VERSION
        from homeassistant.components import persistent_notification
        if not hasattr(hass, "async_add_executor_job"):
            return False
        if await hass.async_add_executor_job(installed_version) != ASSET_VERSION:
            return False
        persistent_notification.async_dismiss(hass, NOTIFICATION_ID)
        from homeassistant.helpers import issue_registry as ir
        from .const import DOMAIN
        ir.async_delete_issue(hass,DOMAIN,ISSUE_ID)
        return True
    except (OSError, ValueError, KeyError, ImportError, AttributeError, RuntimeError):
        return False


# Only the explicit verified private updater writes this integration-owned
# marker. HACS/Marketplace continue to create their own restart notices.
MANUAL_MARKER = ".ha_mcp_forge_restart_required"

def manual_marker_version(hass):
    marker=Path(hass.config.path(MANUAL_MARKER))
    try:
        fd=os.open(marker,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size>128:return None
            value=stream.read(129).decode("ascii").strip()
        if not re.fullmatch(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}",value) or installed_version()!=value:return None
        return value
    except (OSError,ValueError,UnicodeError,KeyError):return None

async def watch_manual_update(hass):
    from .panel import ASSET_VERSION
    last=None
    while True:
        version=await hass.async_add_executor_job(manual_marker_version,hass)
        if version and version==last and version!=ASSET_VERSION:
            from homeassistant.helpers import issue_registry as ir
            from .const import DOMAIN
            if ir.async_get(hass).async_get_issue(DOMAIN,ISSUE_ID) is None:last=None
        if version and version!=last:
            try:
                result=await (clear_restart_notice(hass) if version==ASSET_VERSION else create_restart_issue(hass,version))
                if result:last=version
            except (OSError,ValueError,RuntimeError,AttributeError):pass
        await asyncio.sleep(30)

def start_manual_watch(hass,entry):
    task=hass.async_create_background_task(watch_manual_update(hass),"HA MCP Forge manual update notice")
    async def stop():
        task.cancel()
        try:await task
        except asyncio.CancelledError:pass
    entry.async_on_unload(stop)
