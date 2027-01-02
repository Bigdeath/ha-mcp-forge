"""Native Forge server: consent, isolated backend and HA-local administration."""
from __future__ import annotations
import asyncio,sqlite3,json,re,secrets,uuid,shutil,logging,errno
from datetime import timedelta
from contextlib import contextmanager,asynccontextmanager
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY
from pathlib import Path
from urllib.parse import urlsplit
from aiohttp import web
from homeassistant.auth import models, EVENT_USER_REMOVED, EVENT_USER_UPDATED
from homeassistant.core import CoreState,callback
from homeassistant.helpers.http import HomeAssistantView,current_request
from homeassistant.helpers.network import get_url,NoURLAvailableError
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED,EVENT_HOMEASSISTANT_STOP
from .const import DOMAIN,CONF_STORAGE,CONF_SERVER,CONF_PUBLIC
from .credentials import CredentialStore
from .native_backend_loader import NativeBackend
from .client_networks import ClientNetworks
from .live_logs import LiveZ2MLogs,validate_base_topic
from .runtime_inventory import inventory as runtime_inventory
from .native_gateway import ExternalGate,Worker,LocalMCP,LanMCP,lan_settings,lan_interface_suggestions,make_handler,PREFIX,ROUTES,MAX_BODY

CONF_NATIVE_SERVER="native_server"
CONF_NATIVE_OWNER="native_owner"
RUNTIME="native_server_runtime"
CONF_ORIGIN_OVERRIDE="public_origin_override"

def validate_identity(server_id, origin):
    if not isinstance(server_id,str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}",server_id):
        raise ValueError("Invalid server ID")
    if not isinstance(origin,str) or len(origin)>253 or any(ord(c)<=32 or ord(c)==127 for c in origin):
        raise ValueError("Invalid HTTPS origin")
    if not origin:return server_id,""
    p=urlsplit(origin.rstrip("/"))
    if p.scheme!="https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.path:
        raise ValueError("HTTPS origin required")
    host=p.hostname
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?",host) or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",x) for x in host.split(".")):
        raise ValueError("Invalid hostname")
    if p.port is not None and not 1<=p.port<=65535:raise ValueError("Invalid port")
    canonical="https://"+host+(f":{p.port}" if p.port else "")
    if origin.rstrip("/")!=canonical:raise ValueError("Use canonical HTTPS address")
    return server_id,canonical

def configured_origin(hass,entry):
    value=entry.data.get(CONF_ORIGIN_OVERRIDE,"")
    if value:return validate_identity(entry.data[CONF_SERVER],value)[1]
    return discover_public_origin(hass)


def discover_public_origin(hass):
    try:value=get_url(hass,require_ssl=True,allow_internal=False,prefer_external=True).rstrip("/")
    except (NoURLAvailableError,ValueError):
        # Trusted, explicitly configured HTTPS on LAN also works; no public
        # Internet address is required. Never enable plaintext LAN MCP.
        value=(hass.config.internal_url or "").rstrip("/")
        if not value:return None
    p=urlsplit(value)
    if p.scheme!="https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.path:return None
    return value

def discover_internal_origin(hass):
    api=hass.config.api
    if not api or not hass.http:raise ValueError("A verified HA listener is required")
    if api.use_ssl:
        value=(hass.config.internal_url or "").rstrip("/")
        p=urlsplit(value)
        if p.scheme!="https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.path:raise ValueError("Configure a trusted internal HTTPS URL for the TLS-only HA listener")
        return value  # The normal HA HTTP/WS clients verify the certificate.
    hosts=hass.http.server_host or ["0.0.0.0","::"]
    if isinstance(hosts,str):hosts=[hosts]
    if any(h in ("0.0.0.0","127.0.0.1","localhost") for h in hosts):host="127.0.0.1"
    elif any(h in ("::","::1") for h in hosts):host="[::1]"
    else:raise ValueError("HA loopback listener unavailable")
    return f"http://{host}:{api.port}"

def flow_admin():
    request=current_request.get()
    user=request.get("hass_user") if request is not None else None
    if not user or not user.is_active or not user.is_admin or user.system_generated:raise PermissionError("HA administrator required")
    return user

def _runtime_user_name(storage_id):
    return "HA MCP Forge runtime "+storage_id


def _owned_runtime_user(user,storage_id):
    return bool(user and user.system_generated and not user.is_owner and user.name==_runtime_user_name(storage_id)
                and user.local_only and {g.id for g in user.groups}=={GROUP_ID_ADMIN})


async def _new_runtime_identity(hass,storage_id):
    user=await hass.auth.async_create_system_user(_runtime_user_name(storage_id),group_ids=[GROUP_ID_ADMIN],local_only=True)
    try:
        if not _owned_runtime_user(user,storage_id) or not user.is_admin:raise PermissionError("Forge system identity unavailable")
        refresh=await hass.auth.async_create_refresh_token(user,access_token_expiration=timedelta(days=365))
        return user,refresh
    except BaseException:
        await hass.auth.async_remove_user(user)
        raise


async def create_native_entry_data(hass,server_id=None,origin=""):
    server_id,origin=validate_identity(server_id or "forge-"+uuid.uuid4().hex[:12],origin)
    owner=flow_admin();discover_internal_origin(hass)
    storage_id=uuid.uuid4().hex
    user,refresh=await _new_runtime_identity(hass,storage_id)
    try:
        await CredentialStore(hass,storage_id).async_save({"refresh_id":refresh.id,"runtime_user_id":user.id,"api_key":secrets.token_hex(32),
            "oauth_password":secrets.token_urlsafe(36),"local_mcp_key":secrets.token_hex(32),"lan_mcp_key":secrets.token_hex(32)})
    except BaseException:
        await hass.auth.async_remove_user(user);raise
    return {CONF_NATIVE_SERVER:True,CONF_NATIVE_OWNER:owner.id,CONF_STORAGE:storage_id,
            CONF_SERVER:server_id,CONF_PUBLIC:origin or discover_public_origin(hass) or "",CONF_ORIGIN_OVERRIDE:origin,"manual_access_setup":True}

class ClientIdentities:
    """HA-local non-login users, keyed by durable access ID, never by label.

    The registry contains IDs only. Request credentials expire quickly and
    are removed at the end of the request. Retired users keep logbook names
    without retaining credentials or access rights.
    """
    def __init__(self,hass,storage):
        self.hass=hass
        self.store=CredentialStore(hass,storage)
        self.store.path=self.store.path.with_name(self.store.path.name+".actors")
        self.lock=asyncio.Lock()
        self.active={}

    @staticmethod
    def owned(user):
        return bool(user and user.system_generated and not user.is_owner and user.local_only
                    and not user.credentials and {g.id for g in user.groups}=={GROUP_ID_ADMIN})

    async def _records(self):
        rows=await self.store.async_load()
        if rows is None:return {}
        if not isinstance(rows,dict) or any(not re.fullmatch(r"[a-f0-9]{20}",key) or
                not isinstance(value,str) or not re.fullmatch(r"[a-f0-9]{32}",value)
                for key,value in rows.items()) or len(set(rows.values()))!=len(rows):
            raise PermissionError("Invalid local access identity mapping")
        return rows

    async def start(self):
        # A terminated process may have left a short-lived request token.
        # Only exact mapped, non-login users are eligible for cleanup.
        async with self.lock:
            for uid in (await self._records()).values():
                user=await self.hass.auth.async_get_user(uid)
                if self.owned(user):
                    for refresh in list(user.refresh_tokens.values()):
                        self.hass.auth.async_remove_refresh_token(refresh)

    async def acquire(self,access_store,aid):
        async with self.lock:
            rows=await self._records()
            access=await self.hass.async_add_executor_job(access_store.identity_for_write,aid)
            if aid in rows:
                user=await self.hass.auth.async_get_user(rows[aid])
                if not self.owned(user) or not user.is_active:
                    raise PermissionError("Access identity unavailable")
                if user.name!=access:
                    await self.hass.auth.async_update_user(user,name=access)
            else:
                user=await self.hass.auth.async_create_system_user(access,group_ids=[GROUP_ID_ADMIN],local_only=True)
                try:
                    if not self.owned(user):raise PermissionError("Invalid access identity")
                    await self.store.async_save({**rows,aid:user.id})
                except BaseException:
                    await self.hass.auth.async_remove_user(user)
                    raise
            # Recheck access after any awaited HA changes.
            if await self.hass.async_add_executor_job(access_store.identity_for_write,aid)!=access:
                raise PermissionError("Access changed")
            refresh=await self.hass.auth.async_create_refresh_token(user,access_token_expiration=timedelta(minutes=5))
            self.active[refresh.id]=aid
            try:return refresh.id,self.hass.auth.async_create_access_token(refresh)
            except BaseException:
                self.active.pop(refresh.id,None)
                self.hass.auth.async_remove_refresh_token(refresh)
                raise

    async def release(self,refresh_id):
        async with self.lock:
            if self.active.pop(refresh_id,None) is None:return
            refresh=self.hass.auth.async_get_refresh_token(refresh_id)
            if refresh:self.hass.auth.async_remove_refresh_token(refresh)

    async def change(self,aid,label=None,revoke=False,retire=False):
        async with self.lock:
            rows=await self._records()
            if aid not in rows:return
            user=await self.hass.auth.async_get_user(rows[aid])
            if not self.owned(user):return
            if label is not None and not retire and user.name!=label:
                await self.hass.auth.async_update_user(user,name=label)
            if revoke or retire:
                # The mapped user has no independent credentials; all its
                # refresh tokens belong to this integration.
                for refresh in list(user.refresh_tokens.values()):
                    self.active.pop(refresh.id,None)
                    self.hass.auth.async_remove_refresh_token(refresh)
            if retire:
                await self.hass.auth.async_update_user(user,is_active=False,group_ids=[])
                # Drop the mapping, not the inactive historical actor.
                del rows[aid]
                await self.store.async_save(rows)

    async def clear(self):
        for aid in await self._records():
            await self.change(aid,retire=True)
        await self.store.async_remove()


class NativeRuntime:
    def __init__(self,hass,entry):
        self.hass,self.entry=hass,entry
        self.root=Path(hass.config.path(".storage","ha_mcp_forge_server",entry.data[CONF_STORAGE]))
        self.gate=ExternalGate(self.root/"external.json")
        self.backend=self.worker=self.local=self.lan=self.handler=self.networks=None
        self.public_origin=None;self.ready=False;self.error=None;self.lan_error=False;self.control=asyncio.Lock()
        self.unsub_start=self.unsub_stop=None;self.unsub_users=[];self.unsub_access_devices=None
        self.connection_probe=None
        self.client_identities=ClientIdentities(hass,entry.data[CONF_STORAGE])
        self.z2m_live=LiveZ2MLogs(hass)
        self.external_updates_refresh=None
        self.external_update_versions={}
        from .tool_contract_notice import ToolContractNotice
        self.tool_contract_notice=ToolContractNotice(hass,self.root)
    @asynccontextmanager
    async def _client_write_identity(self,aid):
        # The isolated ASGI worker never accesses HA's auth manager directly.
        future=asyncio.run_coroutine_threadsafe(
            self.client_identities.acquire(self.state().native_access_store,aid),self.hass.loop)
        try:
            refresh,token=await asyncio.shield(asyncio.wrap_future(future))
        except asyncio.CancelledError:
            def retire(done):
                try:refresh,_=done.result()
                except BaseException:return
                asyncio.run_coroutine_threadsafe(self.client_identities.release(refresh),self.hass.loop)
            future.add_done_callback(retire)
            raise
        try:
            yield token
        finally:
            cleanup=asyncio.run_coroutine_threadsafe(self.client_identities.release(refresh),self.hass.loop)
            await asyncio.shield(asyncio.wrap_future(cleanup))

    async def owner(self):
        user=await self.hass.auth.async_get_user(self.entry.data[CONF_NATIVE_OWNER])
        if not user or not user.is_active or not user.is_admin or user.system_generated:raise PermissionError("Forge administrator unavailable")
        return user
    async def _runtime_credential(self,owner,record):
        """Migrate old owner-bound credentials without altering MCP/OAuth credentials.

        Keep the exact old owned refresh token as a private rollback credential
        until the migration is finalized. Only the new system user is used now.
        """
        storage=self.entry.data[CONF_STORAGE];old=self.hass.auth.async_get_refresh_token(record["refresh_id"])
        if "runtime_user_id" in record:
            refresh=self.hass.auth.async_get_refresh_token(record.get("runtime_refresh_id",record["refresh_id"]))
            if not refresh or refresh.user.id!=record["runtime_user_id"] or not _owned_runtime_user(refresh.user,storage) or not refresh.user.is_active:
                raise PermissionError("Forge system credential revoked")
            self.runtime_user_id=refresh.user.id
            return refresh
        if not old or old.user.id!=owner.id or old.client_name!="HA MCP Forge "+storage[:8]:raise PermissionError("Forge HA credential revoked")
        # Reuse an exact orphan from an interrupted first migration; do not
        # create a new admin user on each startup or adopt unrelated accounts.
        matches=[u for u in await self.hass.auth.async_get_users() if _owned_runtime_user(u,storage)]
        if len(matches)>1:raise PermissionError("Ambiguous Forge system identity")
        if matches:
            user=matches[0]
            tokens=list(user.refresh_tokens.values())
            if len(tokens)!=1 or not user.is_active:raise PermissionError("Invalid pending Forge system identity")
            refresh=tokens[0]
        else:user,refresh=await _new_runtime_identity(self.hass,storage)
        # If persistence fails, leave a recognizable owned identity for retry;
        # never start serving with insecure owner credentials as a fallback.
        await CredentialStore(self.hass,storage).async_save({**record,"runtime_user_id":user.id,"runtime_refresh_id":refresh.id})
        self.runtime_user_id=user.id
        return refresh

    async def _retire_legacy_credential(self):
        """After successful startup, revoke only our former owner-bound token."""
        store=CredentialStore(self.hass,self.entry.data[CONF_STORAGE]);record=await store.async_load()
        if not isinstance(record,dict) or "runtime_refresh_id" not in record:return
        new=record["runtime_refresh_id"];old_id=record.get("refresh_id")
        refresh=self.hass.auth.async_get_refresh_token(new)
        if not refresh or not _owned_runtime_user(refresh.user,self.entry.data[CONF_STORAGE]) or refresh.user.id!=record.get("runtime_user_id") or not self.ready:
            raise PermissionError("Forge runtime credential not confirmed")
        if isinstance(old_id,str) and old_id!=new:
            old=self.hass.auth.async_get_refresh_token(old_id)
            if old:
                if old.user.id!=self.entry.data.get(CONF_NATIVE_OWNER) or old.client_name!="HA MCP Forge "+self.entry.data[CONF_STORAGE][:8]:
                    raise PermissionError("Legacy credential ownership not confirmed")
                self.hass.auth.async_remove_refresh_token(old)
        await store.async_save({k:v for k,v in {**record,"refresh_id":new}.items() if k!="runtime_refresh_id"})

    def _render_user_name(self):return "HA MCP Forge renderer "+self.entry.data[CONF_STORAGE]
    async def _cleanup_render_users(self):
        for user in await self.hass.auth.async_get_users():
            if user.system_generated and not user.is_owner and user.name==self._render_user_name() and {g.id for g in user.groups}=={GROUP_ID_READ_ONLY}:
                await self.hass.auth.async_remove_user(user)
    async def _create_render_access(self):
        user=await self.hass.auth.async_create_system_user(self._render_user_name(),group_ids=[GROUP_ID_READ_ONLY],local_only=True)
        try:
            if user.is_admin or {g.id for g in user.groups}!={GROUP_ID_READ_ONLY}:raise PermissionError("Renderer read-only user unavailable")
            refresh=await self.hass.auth.async_create_refresh_token(user,access_token_expiration=timedelta(minutes=2))
            return user.id,self.hass.auth.async_create_access_token(refresh)
        except BaseException:await self.hass.auth.async_remove_user(user);raise
    async def _drop_render_access(self,user_id):
        user=await self.hass.auth.async_get_user(user_id)
        if user and user.system_generated and not user.is_owner and user.name==self._render_user_name():await self.hass.auth.async_remove_user(user)
    def _renderer_profiles(self,profile_id=None):
        async def preference():
            from homeassistant.auth.permissions.const import POLICY_READ
            users=[u for u in await self.hass.auth.async_get_users() if u.is_active and not u.system_generated]
            def row(u):
                return {"id":u.id,"name":"".join(c for c in (u.name or "Home Assistant") if ord(c)>=32 and ord(c)!=127)[:80] or "Home Assistant","is_admin":u.is_admin,"supported":u.permissions.access_all_entities(POLICY_READ)}
            if profile_id is None:return [row(u) for u in users]
            user=next((u for u in users if u.id==profile_id),None)
            if not user or not user.permissions.access_all_entities(POLICY_READ):raise PermissionError("Profile is unavailable or has unsupported restricted entity permissions")
            result=row(user);language=self.hass.config.language;data={}
            try:
                from homeassistant.components.frontend.storage import async_user_store
                store=await async_user_store(self.hass,user.id)
                for key in ("language","theme","sidebar"):
                    item=store.data.get(key)
                    if not isinstance(item,dict):continue
                    fields={"language":{"language","number_format","time_format","date_format","first_weekday"},"theme":{"theme","dark","primaryColor","accentColor"},"sidebar":{"panelOrder","hiddenPanels"}}[key]
                    safe={k:v for k,v in item.items() if k in fields and (type(v) in (str,bool,int) or isinstance(v,list) and len(v)<=128 and all(isinstance(x,str) and len(x)<=128 for x in v))}
                    if len(json.dumps(safe,ensure_ascii=True).encode())<=8192:data[key]=safe
                if isinstance(data.get("language",{}).get("language"),str):language=data["language"]["language"]
            except (ImportError,AttributeError,ValueError,TypeError):pass
            result["language"]=language.replace("_","-") if isinstance(language,str) and re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8}){0,3}",language) else "en"
            result["frontend_data"]=data
            return result
        future=asyncio.run_coroutine_threadsafe(preference(),self.hass.loop)
        try:return future.result(timeout=6)
        except Exception:future.cancel();raise RuntimeError("Selected HA profile unavailable") from None

    def _renderer_language(self):
        async def preference():
            # Read only the language preference of the installation owner.
            # No impersonation, profile writes or access to other settings.
            value=self.hass.config.language
            try:
                from homeassistant.components.frontend.storage import async_user_store
                owner=await self.owner();store=await async_user_store(self.hass,owner.id)
                language=store.data.get("language")
                if isinstance(language,dict) and isinstance(language.get("language"),str):value=language["language"]
            except (ImportError,AttributeError,ValueError,TypeError,PermissionError):pass
            return value
        future=asyncio.run_coroutine_threadsafe(preference(),self.hass.loop)
        try:value=future.result(timeout=3)
        except Exception:future.cancel();value="en"
        return value.replace("_","-") if isinstance(value,str) and re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8}){0,3}",value) else "en"

    def _renderer_display_name(self):
        async def preference():return (await self.owner()).name
        future=asyncio.run_coroutine_threadsafe(preference(),self.hass.loop)
        try:value=future.result(timeout=3)
        except Exception:future.cancel();value=None
        return value[:80] if isinstance(value,str) and value and not any(ord(c)<32 or ord(c)==127 for c in value) else "HA MCP Forge"

    @contextmanager
    def _render_token_scope(self):
        # Called from the isolated backend worker, never block HA's event loop.
        future=asyncio.run_coroutine_threadsafe(self._create_render_access(),self.hass.loop)
        try:user_id,token=future.result(timeout=8)
        except BaseException:future.cancel();raise RuntimeError("Renderer read-only access unavailable") from None
        try:yield token
        finally:
            cleanup=asyncio.run_coroutine_threadsafe(self._drop_render_access(user_id),self.hass.loop)
            try:cleanup.result(timeout=8)
            except BaseException:
                # Access token expires after two minutes; cleanup on next start
                # also removes any orphaned system-generated reader user.
                logging.getLogger(__name__).warning("Forge renderer temporary access cleanup pending")

    def _runtime_registry(self):
        # Read the live registry on its owning HA event loop. Never run a handler.
        async def snapshot():
            return runtime_inventory(self.hass.data.get("websocket_api"))
        future=asyncio.run_coroutine_threadsafe(snapshot(),self.hass.loop)
        try:return future.result(timeout=5)
        except Exception:
            future.cancel()
            return {"complete":False,"commands":[]}

    def _protected_entities(self):
        async def snapshot():
            from homeassistant.helpers import entity_registry as er
            registry=er.async_get(self.hass)
            rows=[row for row in er.async_entries_for_config_entry(registry,self.entry.entry_id)]
            return {"entities":[row.entity_id for row in rows],"devices":list({row.device_id for row in rows if row.device_id}),
                    "external_switch":registry.async_get_entity_id("switch",DOMAIN,f"{self.entry.entry_id}_external_access")}
        future=asyncio.run_coroutine_threadsafe(snapshot(),self.hass.loop)
        try:return future.result(timeout=5)
        except Exception:
            future.cancel();raise RuntimeError("Forge entity protection unavailable") from None

    def _lock_external_from_mcp(self):
        # Only the exact explicit one-way emergency lock is called by the
        # supported API service guard. Never expose the inverse callback.
        future=asyncio.run_coroutine_threadsafe(self.external(False),self.hass.loop)
        try:future.result(timeout=10);return {"external_enabled":False}
        except Exception:raise RuntimeError("External lock not confirmed") from None

    def _image_inventory(self):
        """Only camera/image metadata; do not serialize every HA state or registry."""
        async def snapshot():
            from homeassistant.helpers import entity_registry as er, device_registry as dr
            states=[];registry=[];devices={};limited=False
            for state in self.hass.states.async_all(("camera","image")):
                if len(states)>=501:limited=True;break
                states.append({"entity_id":state.entity_id,"state":state.state,
                               "attributes":{"friendly_name":str(state.name)[:120]}})
            # Both registries have completed HA startup before native access.
            entities=er.async_get(self.hass);device_registry=dr.async_get(self.hass)
            for row in entities.entities.values():
                if row.domain not in {"camera","image"}:continue
                if len(registry)>=501:limited=True;break
                registry.append({"entity_id":row.entity_id,"name":row.name,"original_name":row.original_name,
                                 "platform":row.platform,"device_id":row.device_id,"disabled_by":bool(row.disabled_by)})
                if row.device_id and row.device_id not in devices:
                    device=device_registry.async_get(row.device_id)
                    if device:devices[row.device_id]={"id":device.id,"name":device.name,"name_by_user":device.name_by_user}
            return {"states":states,"registry":registry,"devices":list(devices.values()),"limited":limited}
        future=asyncio.run_coroutine_threadsafe(snapshot(),self.hass.loop)
        try:return future.result(timeout=5)
        except Exception:
            future.cancel()
            raise ValueError("Image metadata unavailable") from None

    def _bluetooth_diagnostics(self):
        async def snapshot():
            from homeassistant.components.bluetooth import async_current_scanners
            def enum_value(value):
                return getattr(value,"value",None)
            result=[]
            scanners=async_current_scanners(self.hass)
            for scanner in scanners[:100]:
                detail=scanner.details
                result.append({"name":detail.name,"adapter":detail.adapter,"scanner_type":enum_value(detail.scanner_type),
                               "connectable":detail.connectable,"scanning":scanner.scanning,
                               "current_mode":enum_value(scanner.current_mode),"requested_mode":enum_value(scanner.requested_mode)})
            return {"scanners":result,"total":len(scanners)}
        future=asyncio.run_coroutine_threadsafe(snapshot(),self.hass.loop)
        try:return future.result(timeout=5)
        except Exception:
            future.cancel()
            from fastapi import HTTPException
            raise HTTPException(503,"Bluetooth scanner inventory unavailable") from None

    async def start(self):
        if self.ready or self.worker:return
        try:
            owner=await self.owner();record=await CredentialStore(self.hass,self.entry.data[CONF_STORAGE]).async_load()
            if not isinstance(record,dict) or not {"refresh_id","api_key","oauth_password","local_mcp_key"}<=record.keys():raise ValueError("Forge credentials unavailable")
            if not isinstance(record.get("lan_mcp_key"),str) or not re.fullmatch(r"[a-f0-9]{64}",record["lan_mcp_key"]):
                record["lan_mcp_key"]=secrets.token_hex(32)
                await CredentialStore(self.hass,self.entry.data[CONF_STORAGE]).async_save(record)
            refresh=await self._runtime_credential(owner,record)
            token=self.hass.auth.async_create_access_token(refresh)
            def root():
                self.root.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                if self.root.parent.is_symlink() or self.root.is_symlink():raise ValueError("Unsafe Forge data path")
                self.root.mkdir(mode=0o700,exist_ok=True)
                if self.root.stat().st_mode&0o077:raise ValueError("Forge data path not private")
                # Prepare the fixed private IPC directory for the optional Container
                # renderer; no deployment or credential is created here.
                if "hassio" not in self.hass.config.components:
                    ipc=Path(self.hass.config.config_dir)/".storage"/"ha_mcp_forge_renderer"
                    try:ipc.mkdir(mode=0o700,exist_ok=True)
                    except OSError:pass # An unsupported mount does not affect the integration.
                release=Path(__file__).parent/"_backend"/"release.json"
                return json.loads(release.read_text())["version"]
            version=await self.hass.async_add_executor_job(root)
            if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})",version):raise ValueError("Invalid bundle version")
            await self.gate.load();self.public_origin=configured_origin(self.hass,self.entry)
            if not self.public_origin and self.gate.enabled:await self._set_external_gate(False)
            values={"CONFIG_ROOT":self.hass.config.config_dir,"BACKUP_ROOT":str(self.root/"backups"),
                "HA_URL":discover_internal_origin(self.hass),"HA_TOKEN":token,"API_KEY":record["api_key"],
                "MCP_SERVER_ID":self.entry.data[CONF_SERVER],"MCP_PUBLIC_ORIGIN":self.public_origin or "",
                "MCP_OAUTH_LOGIN_SECRET":record["oauth_password"],"MCP_LOCAL_KEY":record["local_mcp_key"],"MCP_LAN_KEY":record["lan_mcp_key"],
                "MCP_PUBLIC_PREFIX":PREFIX,"FORGE_DEPLOYMENT_KIND":"native","MCP_TELEMETRY":"1","Z2M_HA_CONFIG_LOGS":"1",
                "HA_GPT_RELEASE":version}
            await self._cleanup_render_users()
            self.backend=await self.hass.async_add_executor_job(NativeBackend,Path(__file__).parent/"_backend",values)
            self.backend.app.state.renderer_token_scope=self._render_token_scope
            self.backend.app.state.renderer_language=self._renderer_language
            self.backend.app.state.renderer_display_name=self._renderer_display_name
            self.backend.app.state.renderer_profiles=self._renderer_profiles
            self.backend.app.state.z2m_live_logs=self.z2m_live
            self.backend.app.state.bluetooth_diagnostics=self._bluetooth_diagnostics
            self.backend.app.state.runtime_inventory=self._runtime_registry
            self.backend.app.state.native_image_inventory=self._image_inventory
            self.backend.app.state.native_forge_entities=self._protected_entities
            self.backend.app.state.native_forge_lock=self._lock_external_from_mcp
            self.backend.app.state.native_boot_id=secrets.token_hex(32)
            log_policy=await self.hass.async_add_executor_job(self.backend.app.state.admin_z2m_log_policy)
            await self.z2m_live.start(self.entry.data.get("z2m_mqtt_base","zigbee2mqtt") if log_policy["live"] else "")
            self.networks=ClientNetworks(self.root/"provider-networks.json")
            self.backend.app.state.client_networks=self.networks
            if self.public_origin:await self.networks.start()
            import importlib
            module=await self.hass.async_add_executor_job(importlib.import_module,self.backend.name+".access_store")
            manager=module.AccessStore
            self.backend.app.state.native_access_store=await self.hass.async_add_executor_job(manager,self.root/"backups",record["local_mcp_key"],record["lan_mcp_key"],not self.entry.data.get("manual_access_setup",False))
            self._update_access_device_gate()
            self.backend.app.state.critical_policy.access_policy=self.backend.app.state.native_access_store.risk
            await self.client_identities.start()
            self.backend.app.state.native_write_identity=self._client_write_identity
            self.worker=Worker(self.backend.app,self.public_origin or "http://forge-native-internal.invalid")
            await self.worker.start();self.handler=make_handler(self.worker,self.gate)
            # First installation gets a stable available loopback port. A
            # previously saved/explicit port is never silently reassigned.
            saved_port=self.entry.data.get("local_mcp_port")
            ports=(saved_port,) if saved_port is not None else range(8485,8495)
            self.local=None
            for port in ports:
                candidate=LocalMCP(self.worker,record["local_mcp_key"],port,managed=True)
                try:await candidate.start()
                except OSError as exc:
                    if exc.errno==errno.EADDRINUSE:continue
                    break
                except (ValueError,RuntimeError):break
                try:
                    if saved_port is None:self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"local_mcp_port":port})
                except Exception:await candidate.close();raise
                self.local=candidate
                break
            # Even without a loopback listener or external URL, retain normal
            # local HA administration so the administrator can fix the port.
            self.lan_error=False
            if self.entry.data.get("lan_mcp"):
                try:self.lan=LanMCP(self.worker,record["lan_mcp_key"],self.entry.data["lan_mcp"],managed=True);await self.lan.start()
                except (ValueError,OSError,RuntimeError,TypeError):
                    self.lan=None;self.lan_error=True
            self.ready=True;self.error=None if self.local else "local_mcp_unavailable"
            try:await self._retire_legacy_credential()
            except (OSError,ValueError,RuntimeError,PermissionError):
                logging.getLogger(__name__).warning("Forge legacy credential cleanup incomplete; runtime identity remains active")
            if getattr(self,"diagnostics",None):
                self.diagnostics.publish_status()
                await self.diagnostics.async_refresh()
            if self.external_updates_refresh:self.external_updates_refresh()
            from .restart_notice import clear_restart_notice
            await clear_restart_notice(self.hass)
            # Tool notices follow the actual imported HA release, regardless
            # of installation provider, and cannot block the working server.
            try:
                from .panel import ASSET_VERSION
                from .restart_notice import installed_version
                from .tool_contract_notice import snapshot
                if ASSET_VERSION==self.backend.app.version==await self.hass.async_add_executor_job(installed_version):
                    current=await self.hass.async_add_executor_job(
                        lambda:snapshot(self.backend.app.version,self.backend.module.API_CONTRACT_VERSION,
                                        self.backend.app.state.mcp_tool_catalogue()))
                    await self.tool_contract_notice.observe(current)
            except Exception:
                logging.getLogger(__name__).warning("Forge tool contract notice unavailable")
        except Exception:
            self.ready=False;self.handler=None;self.error="native_backend_unavailable"
            try:await self._stop()
            except (RuntimeError,TimeoutError):pass
            raise
    @callback
    def _update_access_device_gate(self):
        """Read both main and child HA devices on the HA event loop only."""
        store=getattr(self.backend.app.state,"native_access_store",None) if self.backend else None
        if store is None:return False
        from homeassistant.helpers import device_registry as dr
        disabled=set();parent_disabled=False
        try:
            registry=dr.async_get(self.hass);entry_id=self.entry.entry_id
            devices=list(dr.async_entries_for_config_entry(registry,entry_id))
            child_entries=getattr(dr,"async_child_entries_for_config_entry",None)
            if child_entries:devices.extend(child_entries(registry,entry_id))
            prefix=entry_id+"_access_"
            for device in devices:
                if device.disabled_by is None:continue
                for domain,ident in device.identifiers:
                    if domain!=DOMAIN:continue
                    if ident==entry_id:parent_disabled=True
                    elif ident.startswith(prefix) and re.fullmatch(r"[a-f0-9]{20}",ident[len(prefix):]):disabled.add(ident[len(prefix):])
        except Exception:
            # A missing registry must not make disabled access credentials usable.
            return store.set_ha_gate((),True)
        return store.set_ha_gate(disabled,parent_disabled)

    async def schedule(self):
        async def started(event=None):
            self.unsub_start=None
            try:await self.start()
            except Exception:return
        async def stopping(event):
            self.unsub_stop=None
            try:await self.close()
            except Exception:return
        async def auth_changed(event):
            ident=event.data.get("user_id")
            if ident not in {self.entry.data[CONF_NATIVE_OWNER],getattr(self,"runtime_user_id",None)}:return
            async with self.control:
                if not self.ready:return
                try:
                    await self.owner()
                    runtime_user=await self.hass.auth.async_get_user(self.runtime_user_id)
                    if not _owned_runtime_user(runtime_user,self.entry.data[CONF_STORAGE]) or not runtime_user.is_active:raise PermissionError
                except PermissionError:
                    self.error="native_authorization_revoked"
                    try:await self._set_external_gate(False)
                    finally:await self._stop()
        self.unsub_users=[self.hass.bus.async_listen(EVENT_USER_REMOVED,auth_changed),self.hass.bus.async_listen(EVENT_USER_UPDATED,auth_changed)]
        from homeassistant.helpers import device_registry as dr
        @callback
        def access_device_changed(event):
            if self._update_access_device_gate() and getattr(self,"diagnostics",None):
                self.hass.async_create_task(self.diagnostics.async_refresh())
        self.unsub_access_devices=self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED,access_device_changed)
        self.unsub_stop=self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,stopping)
        if self.hass.state is CoreState.running:await started()
        else:self.unsub_start=self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED,started)
    async def _stop(self):
        self.ready=False;self.handler=None
        if getattr(self,"diagnostics",None):self.diagnostics.publish_status()
        self.z2m_live.close()
        if self.local:await self.local.close();self.local=None
        if self.lan:await self.lan.close();self.lan=None
        if getattr(self,"networks",None):await self.networks.close();self.networks=None
        if self.worker:await self.worker.stop();self.worker=None
        if self.backend:await self.hass.async_add_executor_job(self.backend.close);self.backend=None
    async def close(self):
        if self.unsub_start:self.unsub_start();self.unsub_start=None
        if self.unsub_stop:self.unsub_stop();self.unsub_stop=None
        for unsub in self.unsub_users:unsub()
        self.unsub_users=[]
        if self.unsub_access_devices:self.unsub_access_devices();self.unsub_access_devices=None
        async with self.control:await self._stop()
    def _host_restart_inventory(self):
        """Display candidates only; actual writes still use the full effect guard."""
        import re
        from homeassistant.helpers import entity_registry as er
        registry=er.async_get(self.hass)
        candidates=[]
        platforms={"omv","hassio","supervisor","homeassistant_os"}
        def words(value):
            return set(re.findall(r"[a-z0-9]+",re.sub(r"([a-z0-9])([A-Z])",r"\1 \2",str(value or "")).casefold()))
        for state in self.hass.states.async_all("button"):
            entry=registry.async_get(state.entity_id)
            if not entry or entry.disabled_by or entry.platform not in platforms or state.state=="unavailable":continue
            attrs=state.attributes
            classes={attrs.get("device_class"),entry.original_device_class,entry.device_class}
            metadata=set().union(*(words(v) for v in (state.entity_id,entry.original_name,entry.name,attrs.get("friendly_name"),attrs.get("icon"),entry.original_icon)))
            if "restart" in classes or metadata&{"restart","reboot","shutdown","poweroff","neustart","herunterfahren"} or {"neu","starten"}<=metadata or {"power","off"}<=metadata or {"shut","down"}<=metadata:
                candidates.append({"name":state.name,"integration":entry.platform})
        return candidates[:30]

    async def status(self):
        try:
            from homeassistant.components.network import async_get_adapters
            suggestions=lan_interface_suggestions(await async_get_adapters(self.hass))
        except Exception:suggestions=[]
        try:host_restart=self._host_restart_inventory()
        except Exception:host_restart=None
        return {"ready":self.ready,"external_enabled":self.gate.enabled if self.ready else False,"admitted_in_flight":self.gate.active,
                "access_labels":{a["id"]:a["label"] for a in ((getattr(getattr(self,"diagnostics",None),"data",None) or {}).get("accesses",[]))},"access_default_labels":{a["id"]:a["default_label"] for a in ((getattr(getattr(self,"diagnostics",None),"data",None) or {}).get("accesses",[])) if a.get("default_label")},"server_id":self.entry.data[CONF_SERVER],"mcp_url":self.public_origin+PREFIX+"/mcp" if self.public_origin else None,
                "local_mcp_url":self.local.url if self.local else None,"local_mcp_port":self.entry.data.get("local_mcp_port",8485),
                "external_configured":bool(self.public_origin),"public_origin_override":self.entry.data.get(CONF_ORIGIN_OVERRIDE,""),"detected_public_origin":discover_public_origin(self.hass),"installation":"native","version":self.backend.app.version if self.backend else None,
                "sidebar_visible":self.entry.options.get("show_in_sidebar",True),"time_zone":getattr(self.hass.config,"time_zone","UTC"),"host_restart_candidates":host_restart,"lan_interfaces":suggestions,"lan_mcp_url":self.lan.url if self.lan else None,"lan_settings":self.entry.data.get("lan_mcp"),"lan_error":self.lan_error,
                "purge_on_remove":self.entry.options.get("purge_on_remove") is True,"startup_error":self.error,
                "network_status":self.networks.status() if getattr(self,"networks",None) else None,
                "tool_contract_notice":self.tool_contract_notice.pending,"interface_update_notice":self.tool_contract_notice.interface_update}
    async def provider_networks(self,provider):
        if not self.networks:raise ValueError("Network information unavailable")
        return self.networks.list_networks(provider)
    async def sidebar_set(self,visible):
        from .panel import set_sidebar
        return {"sidebar_visible":set_sidebar(self.hass,self.entry,visible)}
    async def tool_contract_acknowledge(self,ident):
        return await self.tool_contract_notice.acknowledge(ident)
    def state(self):
        if not self.ready or not self.backend:raise ValueError("Forge unavailable")
        return self.backend.app.state
    async def metrics(self,period,limit,include_recent=True,time_zone=None):return await self.hass.async_add_executor_job(self.state().telemetry.snapshot,period,limit,include_recent,time_zone or getattr(self.hass.config,"time_zone","UTC"))
    async def activity_page(self,limit,before_id,client,access,query):return await self.hass.async_add_executor_job(self.state().telemetry.activity_page,limit,before_id,client,access,query)
    async def _oauth_call(self,name,*args):
        if not self.ready:raise ValueError("Forge unavailable")
        import importlib
        module=await self.hass.async_add_executor_job(importlib.import_module,self.backend.name+".oauth_admin")
        return await self.hass.async_add_executor_job(getattr(module,name),self.root/"backups",*args)
    async def oauth_redirects(self):return await self._oauth_call("oauth_redirect_inventory")
    async def oauth_redirect_change(self,uri,add):return await self._oauth_call("oauth_redirect_change",uri,add)
    async def clients(self):
        if not self.public_origin:return []
        rows=await self._oauth_call("oauth_client_inventory")
        accesses={a["client_handle"]:a for a in await self.accesses() if a.get("client_handle")}
        for row in rows:
            matched=accesses.get(row["client"])
            if matched:
                row["ha_disabled"]=matched["ha_disabled"]
                row["effective_enabled"]=matched["effective_enabled"]
                row["access_label"]=matched["label"]
                row["access_read_only"]=matched["read_only"]
                row["effective_read_only"]=bool(row["read_only"] or matched["read_only"])
        return rows
    async def client_networks(self,client,networks):
        if not self.ready:raise ValueError("Forge unavailable")
        import importlib
        module=await self.hass.async_add_executor_job(importlib.import_module,self.backend.name+".oauth_admin")
        def update():
            self.backend.module.audit_event("oauth_client_networks",client,"intent",{"network_count":len(networks)},durable=True)
            result=module.set_oauth_client_networks(self.root/"backups",client,networks)
            self.backend.module.audit_event("oauth_client_networks",client,"updated",{"network_count":len(result["networks"])},durable=True)
            return result
        return await self.hass.async_add_executor_job(update)
    async def revoke_client(self,client):return await self._oauth_call("revoke_oauth_client",client)
    async def remove_client(self,client):return await self._oauth_call("remove_inactive_oauth_client",client)
    async def client_profile(self,client,label,read_only,entities=None):return await self.hass.async_add_executor_job(self.state().admin_client_profile,client,label,read_only,entities)
    async def accesses(self):
        self._update_access_device_gate()
        def inventory():
            rows=self.state().native_access_store.inventory()
            rules=self.state().native_access_store.risk_settings()
            profiles={}
            try:
                from importlib import import_module
                module=import_module(self.backend.name+".oauth_admin")
                profiles={v["client"]:v for v in module.oauth_client_inventory(self.root/"backups")}
            except (OSError,ValueError,RuntimeError,sqlite3.Error):pass
            for row in rows:
                row["risk_groups"]=rules.get(row["id"],{})
                row["profile_read_only"]=bool(profiles.get(row.get("client_handle"),{}).get("read_only",False))
                row["effective_read_only"]=bool(row["read_only"] or row["profile_read_only"])
            try:stats=self.state().telemetry.access_counts()
            except (OSError,ValueError,RuntimeError,sqlite3.Error):stats={}
            for row in rows:row.update(stats.get(row["id"],{}))
            return rows
        return await self.hass.async_add_executor_job(inventory)
    async def access_create(self,label,kind,provider):
        result=await self.hass.async_add_executor_job(self.state().native_access_store.create,label,kind,provider)
        await self.hass.async_add_executor_job(lambda:self.backend.module.audit_event("access_create",result["id"],"updated",{"kind":kind,"provider":provider},durable=True))
        await self._refresh_accesses()
        return result
    async def access_secret(self,client):
        return await self.hass.async_add_executor_job(self.state().native_access_store.reveal,client)
    async def access_change(self,client,label,enabled,read_only):
        from functools import partial
        result=await self.hass.async_add_executor_job(partial(self.state().native_access_store.change,client,label=label,enabled=enabled,read_only=read_only))
        await self.client_identities.change(client,label=label.strip() if label is not None else None,revoke=enabled is False or read_only is True)
        await self.hass.async_add_executor_job(lambda:self.backend.module.audit_event("access_change",client,"updated",{"enabled":enabled,"read_only":read_only},durable=True))
        await self._refresh_accesses()
        return result
    async def access_risk(self,client,group,mode):
        result=await self.hass.async_add_executor_job(self.state().native_access_store.set_risk,client,group,mode)
        await self.hass.async_add_executor_job(lambda:self.backend.module.audit_event("access_risk",client,"updated",{"group":group,"mode":mode},durable=True))
        return result
    async def access_reset(self,client,action):
        result=await self.hass.async_add_executor_job(self.state().native_access_store.reset,client,action)
        await self.client_identities.change(client,revoke=True,retire=action=="remove")
        await self.hass.async_add_executor_job(lambda:self.backend.module.audit_event("access_reset",client,"updated",{"action":action},durable=True))
        await self._refresh_accesses()
        return result
    async def _refresh_accesses(self):
        if getattr(self,"diagnostics",None):await self.diagnostics.async_refresh()
    async def reveal_oauth(self):
        raise ValueError("Select an individual access")
    async def reveal_local(self):
        import hashlib
        return {"local_mcp_key":(await self.access_secret(hashlib.sha256(b"local-native").hexdigest()[:20]))["secret"]}
    async def _set_external_gate(self,enabled):
        try:await self.gate.set(enabled)
        finally:
            if getattr(self,"diagnostics",None):self.diagnostics.publish_status()
    async def external(self,enabled):
        async with self.control:
            if enabled:
                await self.owner()
                origin=configured_origin(self.hass,self.entry)
                if not origin or not self.ready:raise ValueError("External HTTPS unavailable")
                if origin!=self.public_origin:
                    await self._set_external_gate(False);await self._stop();await self.start()
            await self._set_external_gate(enabled);return await self.status()
    async def identity_configure(self,server_id,origin):
        server_id,origin=validate_identity(server_id,origin)
        async with self.control:
            await self.owner()
            if not self.ready:raise ValueError("Forge unavailable")
            prior=dict(self.entry.data)
            if server_id==prior[CONF_SERVER] and origin==prior.get(CONF_ORIGIN_OVERRIDE,""):
                return await self.status()
            # Changing the canonical issuer or target invalidates all access
            # credentials and outstanding plans. Stay externally locked even
            # if a restart or rollback fails. Preserve settings/history.
            await self._set_external_gate(False)
            import importlib
            module=await self.hass.async_add_executor_job(importlib.import_module,self.backend.name+".oauth_admin")
            revoke=module.revoke_all_oauth
            policy=self.state().critical_policy
            access_store=self.state().native_access_store
            await self._stop()
            try:
                database=self.root/"backups"/"mcp_oauth.sqlite"
                if await self.hass.async_add_executor_job(database.is_file):
                    await self.hass.async_add_executor_job(revoke,self.root/"backups")
                await self.hass.async_add_executor_job(access_store.rotate_all)
                await self.hass.async_add_executor_job(policy.invalidate_identity)
                store=CredentialStore(self.hass,prior[CONF_STORAGE])
                record=await store.async_load()
                record["local_mcp_key"]=secrets.token_hex(32)
                record["lan_mcp_key"]=secrets.token_hex(32)
                await store.async_save(record)
                self.hass.config_entries.async_update_entry(self.entry,data={**prior,CONF_SERVER:server_id,CONF_ORIGIN_OVERRIDE:origin,CONF_PUBLIC:origin or discover_public_origin(self.hass) or ""})
                await self.start()
            except Exception:
                self.hass.config_entries.async_update_entry(self.entry,data=prior)
                try:await self.start()
                except Exception:pass
                raise
            return await self.status()

    async def identity_probe(self):
        # A narrowly scoped challenge proves the configured HTTPS host routes
        # to THIS installation without exposing secrets or unlocking MCP.
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        import aiohttp
        async with self.control:
            await self.owner()
            if not self.ready or not self.public_origin:raise ValueError("HTTPS origin unavailable")
            nonce,proof=secrets.token_urlsafe(24),secrets.token_urlsafe(24)
            self.connection_probe=(nonce,proof)
            try:
                session=async_get_clientsession(self.hass)
                async with session.get(self.public_origin+PREFIX+"/connection-check",params={"nonce":nonce},
                        allow_redirects=False,timeout=aiohttp.ClientTimeout(total=8),headers={"Accept":"text/plain"}) as response:
                    body=await response.content.read(128)
                    ok=response.status==200 and response.content.at_eof() and secrets.compare_digest(body,proof.encode())
                return {"reachable":ok}
            except (aiohttp.ClientError,TimeoutError,ValueError,OSError):
                return {"reachable":False}
            finally:self.connection_probe=None

    async def revoke_oauth_all(self):
        return await self._renew_oauth(False)
    async def rotate_oauth(self):
        return await self._renew_oauth(True)
    async def _renew_oauth(self,rotate):
        async with self.control:
            await self.owner()
            if not self.ready:raise ValueError("Forge unavailable")
            enabled=self.gate.enabled;await self._set_external_gate(False)
            # Drain admitted operations before revoking grants. Local credentials
            # stay unchanged. Failed renewal leaves external access closed.
            if self.local:await self.local.close();self.local=None
            if self.lan:await self.lan.close();self.lan=None
            if self.worker:await self.worker.stop();self.worker=None
            policy=self.state().critical_policy
            if await self.hass.async_add_executor_job((self.root/"backups"/"mcp_oauth.sqlite").is_file):
                await self._oauth_call("revoke_all_oauth")
            if rotate:await self.hass.async_add_executor_job(self.state().native_access_store.rotate_oauth_passwords)
            await self.hass.async_add_executor_job(policy.invalidate_identity)
            await self._stop()
            if rotate:
                store=CredentialStore(self.hass,self.entry.data[CONF_STORAGE]);record=await store.async_load()
                record["oauth_password"]=secrets.token_urlsafe(36);await store.async_save(record)
            await self.start()
            if enabled and self.public_origin:await self._set_external_gate(True)
            return await self.status()
    async def rotate_local(self):
        import hashlib
        await self.access_reset(hashlib.sha256(b"local-native").hexdigest()[:20],"rotate")
        return await self.status()
    async def local_port(self,port):
        if type(port) is not int or not 1024<=port<=65535:raise ValueError("Invalid local port")
        async with self.control:
            await self.owner()
            if self.local and self.local.port==port:return await self.status()
            if not self.ready:
                prior=dict(self.entry.data);self.hass.config_entries.async_update_entry(self.entry,data={**prior,"local_mcp_port":port})
                try:await self.start()
                except Exception:self.hass.config_entries.async_update_entry(self.entry,data=prior);raise
            else:
                record=await CredentialStore(self.hass,self.entry.data[CONF_STORAGE]).async_load()
                new=LocalMCP(self.worker,record["local_mcp_key"],port,managed=True);await new.start()
                try:self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"local_mcp_port":port})
                except Exception:await new.close();raise
                old=self.local;self.local=new
                if old:await old.close()
            if self.local:self.error=None
            return await self.status()
    async def lan_configure(self,address,network,port,enabled):
        if type(enabled) is not bool:raise ValueError("Boolean required")
        async with self.control:
            await self.owner()
            if not self.ready:raise ValueError("Forge unavailable")
            if not enabled:
                self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"lan_mcp":None})
                if self.lan:await self.lan.close();self.lan=None
                self.lan_error=False
                return await self.status()
            settings=lan_settings(address,network,port)
            if self.lan and settings["address"]==self.lan.settings["address"] and settings["port"]==self.lan.settings["port"]:
                # Changing only the admitted subnet cannot accidentally open
                # a wildcard listener; the actual bind remains identical.
                import ipaddress
                self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"lan_mcp":settings})
                self.lan.settings=settings;self.lan.net=ipaddress.ip_network(settings["network"])
            else:
                record=await CredentialStore(self.hass,self.entry.data[CONF_STORAGE]).async_load()
                new=LanMCP(self.worker,record["lan_mcp_key"],settings,managed=True);await new.start()
                try:self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"lan_mcp":settings})
                except Exception:await new.close();raise
                old=self.lan;self.lan=new
                if old:await old.close()
            self.lan_error=False
            return await self.status()
    async def reveal_lan(self):
        import hashlib
        return {"lan_mcp_key":(await self.access_secret(hashlib.sha256(b"local-lan").hexdigest()[:20]))["secret"]}
    async def rotate_lan(self):
        import hashlib
        await self.access_reset(hashlib.sha256(b"local-lan").hexdigest()[:20],"rotate")
        return await self.status()
    async def removal_policy(self,purge):
        if type(purge) is not bool:raise ValueError("Boolean removal choice required")
        self.hass.config_entries.async_update_entry(self.entry,options={**self.entry.options,"purge_on_remove":purge})
        return await self.status()
    async def risk(self):return await self.hass.async_add_executor_job(self.state().admin_risk_snapshot)
    async def pending_notifications(self,ident=None):return await self.hass.async_add_executor_job(self.state().critical_policy.pending_notifications,ident)
    async def risk_archive(self,before,limit):return await self.hass.async_add_executor_job(self.state().admin_risk_archive,before,limit)
    async def risk_archive_page(self,offset,limit,query,outcome,client,days,match_labels=None,match_clients=None):
        matches=set();limited=False;needle=query.strip().casefold()
        if len(needle)>=2:
            from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
            candidates=await self.hass.async_add_executor_job(self.state().admin_risk_archive_search_targets)
            entities=er.async_get(self.hass);devices=dr.async_get(self.hass);areas=ar.async_get(self.hass)
            limited=candidates["limited"]
            # Resolve only archived entity IDs, not every current HA entity.
            # Old IDs may traverse only exact successful migration links.
            for eid in set(candidates["ids"])|{b for _,b in candidates["links"]}:
                entity=entities.async_get(eid)
                state=self.hass.states.get(eid)
                values=[eid,state.name if state else None]
                area_id=None
                if entity:
                    values.extend((entity.name,entity.original_name));area_id=entity.area_id
                    if entity.device_id and (device:=devices.async_get(entity.device_id)):
                        values.extend((device.name,device.name_by_user));area_id=area_id or device.area_id
                        # HA child devices have no manufacturer/model. Resolve the
                        # real parent by registry ID; never use the deprecated shim.
                        if isinstance(device,dr.ChildDeviceEntry):
                            device=devices.async_get(device.parent_device_id,include_child_devices=False)
                        if device is not None:
                            values.extend((device.name,device.name_by_user,device.manufacturer,device.model));area_id=area_id or device.area_id
                if area_id and (area:=areas.async_get_area(area_id)):values.append(area.name)
                if any(isinstance(v,str) and needle in v.casefold() for v in values):matches.add(eid)
            matches.update(a for a,b in candidates["links"] if b in matches)
            if len(matches)>4000:limited=True
        return await self.hass.async_add_executor_job(self.state().admin_risk_archive_page,offset,limit,query,outcome,client,days,match_labels,match_clients,sorted(matches)[:4000],limited)
    async def risk_archive_detail(self,ident):return await self.hass.async_add_executor_job(self.state().admin_risk_archive_detail,ident)
    async def risk_count(self):return await self.hass.async_add_executor_job(self.state().admin_risk_count)

    async def restart_after_update_set(self,enabled):
        result=await self.hass.async_add_executor_job(self.state().admin_restart_after_update,enabled)
        if getattr(self,"diagnostics",None):self.diagnostics.publish_policy(result)
        return result
    async def risk_set(self,group,mode):
        result=await self.hass.async_add_executor_job(self.state().admin_risk_set,group,mode)
        if getattr(self,"diagnostics",None):self.diagnostics.publish_policy(result)
        return result
    async def risk_import(self,expected,profile):
        result=await self.hass.async_add_executor_job(self.state().admin_risk_import,expected,profile)
        if getattr(self,"diagnostics",None):self.diagnostics.publish_policy(result)
        return result
    async def risk_decide(self,plan,approve):return await self.hass.async_add_executor_job(self.state().admin_risk_decide,plan,approve)
    async def pair_renderer(self):return await self.hass.async_add_executor_job(self.state().admin_pair_renderer)
    async def start_renderer(self):return await self.hass.async_add_executor_job(self.state().admin_start_renderer)
    async def images(self):return await self.hass.async_add_executor_job(self.state().admin_image_inventory)
    async def image_profile_set(self,profile_id,dashboard,view,mode,sidebar):return await self.hass.async_add_executor_job(self.state().admin_image_profile_set,profile_id,dashboard,view,mode,sidebar)
    async def image_dashboard(self,dashboard):return await self.hass.async_add_executor_job(self.state().admin_image_dashboard,dashboard)
    async def image_change(self,category,target,enabled):return await self.hass.async_add_executor_job(self.state().admin_image_change,category,target,enabled)

    async def knowledge(self,operation,payload,confirm):return await self.hass.async_add_executor_job(self.state().admin_knowledge,operation,payload,confirm)
    async def log_change(self,operation,ident,name,path):
        return await self.hass.async_add_executor_job(self.state().admin_log_change,operation,ident,name,path)
    async def log_candidates(self):return await self.hass.async_add_executor_job(self.state().admin_log_candidates)
    async def z2m_log_set(self,source,enabled):
        async with self.control:
            result=await self.hass.async_add_executor_job(self.state().admin_z2m_log_set,source,enabled)
            if source=="live":
                topic=self.entry.data.get("z2m_mqtt_base","zigbee2mqtt")
                if enabled and not topic:
                    topic="zigbee2mqtt"
                    self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"z2m_mqtt_base":topic})
                await self.z2m_live.start(topic if enabled else "")
            return result
    async def services(self):
        result=await self.hass.async_add_executor_job(self.state().admin_service_inventory)
        from .update import DEFAULT_MODULES
        result["nodered_update_modules"]=list(self.entry.data.get("nodered_update_modules",DEFAULT_MODULES))
        result["z2m_live"]={**self.z2m_live.status(),"base_topic":self.entry.data.get("z2m_mqtt_base","zigbee2mqtt"),"mqtt_available":any(e.state.value=="loaded" for e in self.hass.config_entries.async_entries("mqtt"))}
        return result
    async def z2m_mqtt_configure(self,base_topic):
        if base_topic:validate_base_topic(base_topic)
        async with self.control:
            self.state()
            policy=await self.hass.async_add_executor_job(self.state().admin_z2m_log_policy)
            await self.z2m_live.start(base_topic if policy["live"] else "")
            self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"z2m_mqtt_base":base_topic})
            await self.hass.async_add_executor_job(self.backend.module.audit_event,"z2m_mqtt_configure","zigbee2mqtt","updated",{"enabled":bool(base_topic)})
            return self.z2m_live.status()
    async def nodered_update_inventory(self):
        from .update import DEFAULT_MODULES,installed_modules,selectable_module
        self.state()
        selected=set(self.entry.data.get("nodered_update_modules",DEFAULT_MODULES))
        installed=await self.hass.async_add_executor_job(installed_modules,self)
        if installed is None:return {"available":False,"modules":[]}
        rows=[]
        for name in sorted(set(installed)|selected):
            version=installed.get(name)
            current=self.external_update_versions.get(name)
            rows.append({"name":name,"installed":name in installed,"version":version,"selected":name in selected,
                         "selectable":selectable_module(name),"latest":current[1] if current and current[0]==version and name in selected else None})
        return {"available":True,"modules":rows}
    async def nodered_update_select(self,module,enabled):
        from .update import DEFAULT_MODULES,installed_modules,selectable_module,validated_modules
        async with self.control:
            self.state()
            if not selectable_module(module):raise ValueError("Invalid or core package name")
            modules=list(self.entry.data.get("nodered_update_modules",DEFAULT_MODULES))
            if enabled and module not in modules:
                installed=await self.hass.async_add_executor_job(installed_modules,self)
                if installed is None or module not in installed:raise ValueError("Package is not installed")
                modules.append(module)
            elif not enabled and module in modules:modules.remove(module)
            modules=validated_modules(modules)
            return await self.nodered_update_configure(modules)
    async def nodered_update_configure(self,modules):
        from .update import validated_modules
        modules=validated_modules(modules)
        self.state()
        self.hass.config_entries.async_update_entry(self.entry,data={**self.entry.data,"nodered_update_modules":modules})
        if self.external_updates_refresh:self.external_updates_refresh()
        await self.hass.async_add_executor_job(self.backend.module.audit_event,"external_update_selection","nodered","updated",{"module_count":len(modules)})
        return {"modules":modules}
    async def service_configure(self,name,fields):
        result=await self.hass.async_add_executor_job(self.state().admin_service_configure,name,fields)
        if name=="nodered" and self.external_updates_refresh:self.external_updates_refresh()
        return result
    async def service_disconnect(self,name):
        result=await self.hass.async_add_executor_job(self.state().admin_service_disconnect,name)
        if name=="nodered" and self.external_updates_refresh:self.external_updates_refresh()
        return result
    async def journal_snapshot(self):return await self.hass.async_add_executor_job(self.state().admin_journal_snapshot)
    async def journal_review(self,key):return await self.hass.async_add_executor_job(self.state().admin_journal_review,key)
    async def activity_audit(self,ref):return await self.hass.async_add_executor_job(self.state().admin_activity_audit,ref)
    async def activity_request(self,row_id):return await self.hass.async_add_executor_job(self.state().telemetry.activity_request,row_id)

async def delete_native_credential(hass,entry):
    store=CredentialStore(hass,entry.data[CONF_STORAGE]);record=await store.async_load()
    if isinstance(record,dict) and isinstance(record.get("refresh_id"),str):
        refresh=hass.auth.async_get_refresh_token(record["refresh_id"])
        if refresh and refresh.user.id==entry.data.get(CONF_NATIVE_OWNER) and refresh.client_name=="HA MCP Forge "+entry.data[CONF_STORAGE][:8]:
            hass.auth.async_remove_refresh_token(refresh)
    # Also handle an exact orphan left by interrupted durable migration.
    for user in await hass.auth.async_get_users():
        if _owned_runtime_user(user,entry.data[CONF_STORAGE]):await hass.auth.async_remove_user(user)
    await ClientIdentities(hass,entry.data[CONF_STORAGE]).clear()
    await store.async_remove()
    if entry.options.get("purge_on_remove") is True:
        storage_id=entry.data[CONF_STORAGE]
        if not re.fullmatch(r"[a-f0-9]{32}",storage_id):raise ValueError("Invalid native data identifier")
        def remove_data():
            parent=Path(hass.config.path(".storage","ha_mcp_forge_server"))
            root=parent/storage_id
            if parent.is_symlink() or root.is_symlink() or parent.parent.is_symlink():
                raise ValueError("Unsafe native data path")
            if root.exists():
                if not root.is_dir() or root.resolve()!=root.absolute():raise ValueError("Unsafe native data path")
                shutil.rmtree(root)
            if root.exists():raise OSError("Native data removal not confirmed")
            from ._backend.knowledge_store import purge_knowledge
            purge_knowledge(hass.config.config_dir)
        try:await hass.async_add_executor_job(remove_data)
        except (OSError,ValueError):
            logging.getLogger(__name__).error("Forge credentials revoked, but selected native data removal could not be completed")
            raise

def register_native_routes(hass):
    data=hass.data.setdefault(DOMAIN,{})
    if data.get("native_routes"):return
    async def dispatch(self,request):
        runtime=hass.data.get(DOMAIN,{}).get(RUNTIME)
        if not runtime or not runtime.handler:raise web.HTTPServiceUnavailable(text="Forge unavailable")
        try:await runtime.owner()
        except PermissionError:raise web.HTTPServiceUnavailable(text="Forge authorization unavailable") from None
        return await runtime.handler(request)
    async def connection_check(self,request):
        runtime=hass.data.get(DOMAIN,{}).get(RUNTIME)
        if not runtime or not runtime.connection_probe:raise web.HTTPNotFound()
        nonce,proof=runtime.connection_probe
        if set(request.query)!={"nonce"} or len(request.query.getall("nonce",[]))!=1 or not request.query.get("nonce","").isascii() or not secrets.compare_digest(request.query.get("nonce",""),nonce):
            raise web.HTTPNotFound()
        return web.Response(text=proof,headers={"Cache-Control":"no-store"})
    hass.http.register_view(type("ForgeConnectionCheck",(HomeAssistantView,),{
        "url":PREFIX+"/connection-check","name":"ha_mcp_forge:connection_check","requires_auth":False,"get":connection_check})())
    for i,(path,methods) in enumerate(ROUTES.items()):
        attrs={"url":path,"name":f"ha_mcp_forge:native:{i}","requires_auth":False,"max_body_size":MAX_BODY}
        attrs.update({m.lower():dispatch for m in methods})
        hass.http.register_view(type(f"ForgeNativeView{i}",(HomeAssistantView,),attrs)())
    data["native_routes"]=True
