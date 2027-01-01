"""Native HA MCP Forge integration and local administrator panel."""
import logging
from homeassistant.exceptions import ConfigEntryNotReady
from .const import DOMAIN


async def async_setup_entry(hass, entry):
    # Older standalone-server entries cannot be silently converted or erased.
    if entry.data.get("native_server") is not True:
        raise ConfigEntryNotReady("This release requires the native HA MCP Forge installation")
    from .admin_ws import register_admin
    data=hass.data.setdefault(DOMAIN,{})
    from .native_server import NativeRuntime,RUNTIME,register_native_routes
    if data.get(RUNTIME):return False
    register_native_routes(hass);register_admin(hass)
    runtime=NativeRuntime(hass,entry);data[RUNTIME]=runtime;entry.runtime_data=runtime
    await runtime.schedule()
    from homeassistant.const import Platform
    from .diagnostics_entities import ForgeDiagnostics
    runtime.diagnostics=ForgeDiagnostics(hass,entry,runtime)
    await runtime.diagnostics.async_refresh()
    # Remove only our former redundant diagnostic entries, not user data.
    from homeassistant.helpers import entity_registry as er
    registry=er.async_get(hass)
    for domain,key in (("sensor","version"),("binary_sensor","ready"),("binary_sensor","external_access")):
        ident=registry.async_get_entity_id(domain,DOMAIN,f"{entry.entry_id}_{key}")
        if ident:registry.async_remove(ident)
    await hass.config_entries.async_forward_entry_setups(entry,[Platform.UPDATE,Platform.SENSOR,Platform.SWITCH,Platform.SELECT,Platform.BUTTON])
    from .admin_notify import start_watch
    start_watch(hass,entry)
    from .restart_notice import start_manual_watch
    start_manual_watch(hass,entry)
    try:
        from .panel import ensure_panel
        await ensure_panel(hass,entry,admin=True)
    except (ImportError,AttributeError,OSError,RuntimeError,TypeError,ValueError):
        logging.getLogger(__name__).warning("Forge administration panel unavailable")
    return True


async def async_unload_entry(hass, entry):
    from .native_server import RUNTIME
    from homeassistant.const import Platform
    runtime=getattr(entry,"runtime_data",None)
    if entry.data.get("native_server") is True:
        if not await hass.config_entries.async_unload_platforms(entry,[Platform.UPDATE,Platform.SENSOR,Platform.SWITCH,Platform.SELECT,Platform.BUTTON]):return False
        if runtime:
            try:await runtime.close()
            except (RuntimeError,TimeoutError):return False
        hass.data.get(DOMAIN,{}).pop(RUNTIME,None)
    from .panel import remove_panel
    if entry.disabled_by is not None:remove_panel(hass,entry)
    return True


async def async_remove_entry(hass, entry):
    from .panel import remove_panel
    remove_panel(hass,entry)
    if entry.data.get("native_server") is True:
        from .native_server import delete_native_credential
        await delete_native_credential(hass,entry)
