"""One admin-only Home Assistant sidebar panel, hosted by the existing integration."""
from pathlib import Path
import logging

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
PANEL_PATH = "ha-mcp-forge"
ASSET_PATH = "/api/ha_mcp_forge_panel"
ASSET_VERSION = "4.5.6"
SIDEBAR_OPTION = "show_in_sidebar"


async def ensure_panel(hass, entry, *, admin=True):
    """Keep local overview available even if the configured backend is offline.

    No endpoint or credentials are exposed by the static asset. Admin-only
    backend operations are the existing Forge websocket commands.
    """
    from homeassistant.components import frontend
    from homeassistant.components.http import StaticPathConfig

    data = hass.data.setdefault(DOMAIN, {})
    if data.get("panel_entry_id") == entry.entry_id and frontend.async_panel_exists(hass, PANEL_PATH):
        return True
    if frontend.async_panel_exists(hass, PANEL_PATH):
        _LOGGER.warning("Forge panel URL already in use; no panel overwritten")
        return False
    if not data.get("panel_assets_registered"):
        asset = Path(__file__).parent / "frontend"
        # This directory contains only committed public frontend code, not
        # integration configuration, credentials or other runtime data.
        await hass.http.async_register_static_paths([
            StaticPathConfig(ASSET_PATH, str(asset), cache_headers=False)
        ])
        data["panel_assets_registered"] = True
    _register_panel(hass,entry,entry.options.get(SIDEBAR_OPTION,True))
    data["panel_entry_id"] = entry.entry_id
    return True


def _register_panel(hass,entry,visible,*,update=False):
    """Change only the registered menu visibility; keep the admin panel URL."""
    from homeassistant.components import frontend
    frontend.async_register_built_in_panel(
        hass,component_name="custom",frontend_url_path=PANEL_PATH,
        sidebar_title="HA MCP Forge",sidebar_icon="mdi:tools",require_admin=True,
        config_panel_domain=DOMAIN,show_in_sidebar=visible,update=update,
        config={"entry_id":entry.entry_id,"_panel_custom":{
            "name":"ha-mcp-forge-admin","embed_iframe":False,"trust_external":False,
            "handle_safe_area":False,"module_url":f"{ASSET_PATH}/forge-admin.js?v={ASSET_VERSION}-admin"}},
    )


def set_sidebar(hass,entry,visible):
    """Persist a human admin's choice without reloading HA or its MCP server."""
    from homeassistant.components import frontend
    data=hass.data.get(DOMAIN,{})
    if type(visible) is not bool or data.get("panel_entry_id")!=entry.entry_id or not frontend.async_panel_exists(hass,PANEL_PATH):
        raise ValueError("Forge panel unavailable")
    # Never overwrite a panel that another integration has registered at our URL.
    panel=hass.data.get(frontend.DATA_PANELS,{}).get(PANEL_PATH)
    if not panel or panel.config_panel_domain!=DOMAIN or not isinstance(panel.config,dict) or panel.config.get("entry_id")!=entry.entry_id:
        raise ValueError("Forge panel ownership changed")
    previous=entry.options.get(SIDEBAR_OPTION,True)
    if previous==visible:return visible
    _register_panel(hass,entry,visible,update=True)
    try:hass.config_entries.async_update_entry(entry,options={**entry.options,SIDEBAR_OPTION:visible})
    except Exception:
        _register_panel(hass,entry,previous,update=True)
        raise
    return visible


def remove_panel(hass, entry):
    """Remove only our own panel; static JS has no server-side state."""
    data = hass.data.get(DOMAIN, {})
    if data.get("panel_entry_id") == entry.entry_id:
        from homeassistant.components import frontend
        frontend.async_remove_panel(hass, PANEL_PATH, warn_if_unknown=False)
        data.pop("panel_entry_id", None)
