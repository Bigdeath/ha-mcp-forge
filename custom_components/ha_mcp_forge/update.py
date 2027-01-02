"""Read-only updates for explicitly selected, installed Node-RED palette modules.

No package install service is exposed by these entities. Core, HAOS, HACS and
Marketplace remain responsible for their own updates.
"""
from datetime import timedelta
import asyncio
import importlib
import re
from urllib.parse import quote

from homeassistant.components.update import UpdateEntity
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, callback
from homeassistant.helpers.event import async_track_time_interval

DEFAULT_MODULES = (
    "node-red-contrib-home-assistant-websocket",
    "node-red-contrib-alexa-home-skill",
)
MODULE = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*\Z")
MAX_SELECTED_MODULES = 128
STABLE = re.compile(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}\Z")


def selectable_module(name):
    return isinstance(name,str) and len(name)<=128 and bool(MODULE.fullmatch(name)) and ".." not in name and name!="node-red" and not name.startswith("@node-red/")


def validated_modules(values):
    if not isinstance(values, (list, tuple)) or len(values) > MAX_SELECTED_MODULES:
        raise ValueError("Too many selected Node-RED palette packages")
    if any(not selectable_module(v) for v in values):
        raise ValueError("Invalid or core package name")
    return list(dict.fromkeys(values))


def installed_modules(runtime):
    if not runtime.ready or not runtime.backend:
        return None
    backend=runtime.backend
    if backend is None:return None
    try:nodered=importlib.import_module(backend.name+".nodered")
    except ImportError:return None
    from fastapi import HTTPException
    try:
        cfg=nodered.settings(runtime.root/"backups")
        installed=nodered.native_read(cfg,nodered.NodeRedRequest(operation="modules"))["modules"]
    except (HTTPException,OSError,ValueError,TypeError):
        return None
    if not isinstance(installed,list):return None
    return {r["name"]:r.get("version") for r in installed if isinstance(r,dict) and isinstance(r.get("name"),str)}


def collect_updates(runtime, modules):
    versions=installed_modules(runtime)
    if versions is None:return None
    nodered=importlib.import_module(runtime.backend.name+".nodered")
    from fastapi import HTTPException
    result={}
    for name in validated_modules(modules):
        version=versions.get(name)
        if not isinstance(version,str) or not STABLE.fullmatch(version):
            continue
        try:
            latest=nodered.npm_metadata(name,"latest")["version"]
        except (HTTPException,OSError,ValueError,TypeError,KeyError):
            result[name]=None
            continue
        if not isinstance(latest,str) or not STABLE.fullmatch(latest):
            result[name]=None
            continue
        # The registry's stable tag can move backwards. Do not advertise a
        # downgrade or a prerelease as an update.
        if tuple(map(int,latest.split(".")))<tuple(map(int,version.split("."))):
            latest=version
        result[name]=(version,latest)
    return result


class PaletteUpdate(UpdateEntity):
    _attr_should_poll=False
    _attr_has_entity_name=False

    def __init__(self,entry_id,module,versions,language="en"):
        self.module=module
        self._attr_name="Node-RED: "+module
        self._attr_title=module
        self._attr_unique_id=entry_id+"_nodered_"+module
        self._attr_release_url="https://www.npmjs.com/package/"+quote(module,safe="@/")
        self._attr_release_summary=("Kompatibilität vor Installation prüfen. Nutze die Node-RED-Palettenverwaltung oder den ausdrücklich bestätigten Paketplan von HA MCP Forge." if str(language).lower().startswith("de") else "Package compatibility must be checked before installation. Use Node-RED's palette manager or the explicit HA MCP Forge package plan.")
        self.set_versions(versions)

    def set_versions(self,versions):
        self._attr_available=versions is not None
        self._attr_installed_version,self._attr_latest_version=versions or (None,None)


async def async_setup_entry(hass,entry,async_add_entities):
    runtime=entry.runtime_data
    entities={}
    active=True
    task=None
    queued=False

    async def refresh():
        nonlocal task,queued
        try:
            modules=validated_modules(entry.data.get("nodered_update_modules",DEFAULT_MODULES))
            config=(tuple(modules),runtime.backend)
            data=await hass.async_add_executor_job(collect_updates,runtime,modules)
            # Ignore a stale poll from a previous connection or configuration.
            if not active or config!=(tuple(entry.data.get("nodered_update_modules",DEFAULT_MODULES)),runtime.backend):
                return
            if data is None:data={}
            runtime.external_update_versions=dict(data)
            new=[]
            for name in modules:
                row=data.get(name)
                if name in entities:
                    entities[name].set_versions(row)
                    if entities[name].hass:entities[name].async_write_ha_state()
                elif row is not None:
                    entity=entities[name]=PaletteUpdate(entry.entry_id,name,row,hass.config.language)
                    new.append(entity)
            for name in set(entities)-set(modules):
                entity=entities.pop(name)
                await entity.async_remove()
            if new:async_add_entities(new)
        finally:
            task=None
            if active and queued:
                queued=False;schedule()

    @callback
    def schedule(_event=None):
        nonlocal task,queued
        if active and hass.state is CoreState.running:
            if task is not None:queued=True;return
            task=hass.async_create_background_task(refresh(),"HA MCP Forge external package updates")

    remove_timer=async_track_time_interval(hass,schedule,timedelta(hours=6))
    remove_start=hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED,schedule) if hass.state is not CoreState.running else lambda:None
    runtime.external_updates_refresh=schedule
    schedule()
    @callback
    def cleanup():
        nonlocal active
        active=False
        remove_timer()
        remove_start()
        runtime.external_updates_refresh=None
        runtime.external_update_versions={}
        if task:task.cancel()
    entry.async_on_unload(cleanup)
