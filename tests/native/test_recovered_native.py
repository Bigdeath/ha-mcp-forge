"""Actual HA Core native setup, local MCP and admin WS. No production access."""
import asyncio,base64,hashlib,json,re,socket,tempfile,zipfile,runpy,os,sys,shutil
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs,urlparse
import homeassistant
import logging
logging.basicConfig(level=logging.WARNING)
import httpx,aiohttp
from homeassistant import bootstrap,loader
from homeassistant.auth.const import GROUP_ID_ADMIN,GROUP_ID_USER
from homeassistant.core import HomeAssistant
ROOT=Path(__file__).resolve().parents[2]
ORIGIN="https://forge-test.invalid";PREFIX="/api/ha_mcp_forge"
INITIAL={"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"native-test","version":"1"}}}
def port():
    with socket.socket() as s:s.bind(("127.0.0.1",0));return s.getsockname()[1]
async def run(root):
    assert shutil.which("ffmpeg"), "Native HA Assist audio fixture needs the ffmpeg executable on PATH"
    p=port();base=f"http://127.0.0.1:{p}";conf=root/"config";conf.mkdir();(conf/"packages").mkdir();(conf/"fixture_themes").mkdir();(conf/"dashboards").mkdir();(conf/"dashboards/forge.yaml").write_text("views:\n  - title: Fixture YAML\n    cards: []\n")
    (conf/"configuration.yaml").write_text("homeassistant:\n  packages: !include_dir_named packages\nfrontend:\n  themes: !include_dir_merge_named fixture_themes\n  extra_module_url:\n    - /hacsfiles/fixture-module/old.js\nlovelace:\n  dashboards:\n    forge-yaml:\n      mode: yaml\n      title: Fixture YAML\n      filename: dashboards/forge.yaml\n      show_in_sidebar: false\nautomation: !include automations.yaml\nscript: !include scripts.yaml\nscene: !include scenes.yaml\ninput_boolean:\n  forge_test:\n    initial: false\n")
    for filename,content in (("automations.yaml","[]"),("scripts.yaml","{}"),("scenes.yaml","[]")):(conf/filename).write_text(content)
    module_dir=conf/"www/community/fixture-module";module_dir.mkdir(parents=True,exist_ok=True);(module_dir/"new.js").write_text("// synthetic existing local module\n")
    hacs_fixture=os.environ.get("FORGE_HACS_FIXTURE_ZIP")
    if hacs_fixture:
        hacs_archive=Path(hacs_fixture)
        assert hashlib.sha256(hacs_archive.read_bytes()).hexdigest()=="97be6b824a4f38e683728cc6dd72367f6b8bad0a43428b1b3b987a3087adf413","Unexpected official HACS fixture archive"
        dest=conf/"custom_components"/"hacs";dest.mkdir(parents=True)
        with zipfile.ZipFile(hacs_archive) as z:
            assert all(not Path(n).is_absolute() and ".." not in Path(n).parts for n in z.namelist())
            z.extractall(dest)
    archive=root/"ha_mcp_forge.zip"
    runpy.run_path(str(ROOT/"scripts/build-native-integration.py"))["build"](ROOT,archive,tracked=False)
    import ifaddr
    ifaddr.get_adapters=lambda:[ifaddr.Adapter("lo","lo",[ifaddr.IP("127.0.0.1",8,"lo")],index=1)]
    hass=HomeAssistant(str(conf));loader.async_setup(hass);hass.config.skip_pip=True;hass.config.internal_url=base
    await bootstrap.async_from_config_dict({"homeassistant":{"name":"Forge isolated test","internal_url":base},
      "http":{"server_host":"127.0.0.1","server_port":p,"use_x_forwarded_for":True,"trusted_proxies":["127.0.0.1"]},"api":{},"websocket_api":{},"config":{},
      "input_boolean":{"forge_test":{"initial":False}},"input_select":{},"input_text":{},"input_datetime":{},"input_button":{},"counter":{},"timer":{},"zone":[],"automation":[],"script":{},"scene":[],"backup":{},"assist_pipeline":{},"conversation":{},"group":{},"lovelace":{"dashboards":{"forge-yaml":{"mode":"yaml","title":"Fixture YAML","filename":"dashboards/forge.yaml","show_in_sidebar":False}}},"thread":{},"recorder":{},"history":{},"input_number":{"forge_group_a":{"min":0,"max":100,"initial":10},"forge_group_b":{"min":0,"max":100,"initial":20}}},hass)
    if "thread" not in hass.config.components:
        # Cloud test sandbox may deny multicast membership. Exercise the real
        # HA Thread WS handlers and store without starting network discovery.
        from homeassistant.components.thread.websocket_api import async_setup as setup_thread_ws
        setup_thread_ws(hass)
        hass.config.components.add("thread")
        print("LIMITATION: Thread multicast unavailable; actual Core dataset handlers registered without network discovery",flush=True)
    assert "assist_pipeline" in hass.config.components, sorted(hass.config.components)
    async def create_token(name,gid):
        user=await hass.auth.async_create_user(name,group_ids=[gid],local_only=True)
        return hass.auth.async_create_access_token(await hass.auth.async_create_refresh_token(user,client_id=base+"/"))
    at,ut=await create_token("Admin",GROUP_ID_ADMIN),await create_token("Regular",GROUP_ID_USER)
    await hass.async_start();hass.states.async_set("sensor.forge_test","42")
    # Exercise Marketplace's actual ZIP extractor, manifest validation, loader
    # discovery and post-install restart handling. Only GitHub transport is
    # replaced by the locally built, verified release asset; nothing published.
    if hacs_fixture:
        from custom_components.hacs.repositories.integration import HacsIntegrationRepository as IntegrationRepository
        from custom_components.hacs.repositories.base import HacsManifest as RepositoryManifest
        from homeassistant.loader import async_get_custom_components
        await async_get_custom_components(hass)
    else:
        from homeassistant.components.marketplace.repositories.integration import IntegrationRepository
        from homeassistant.components.marketplace.repositories.base import RepositoryManifest
    async def download_file(url):
        assert str(url)=="fixture://release/ha_mcp_forge.zip"
        return await hass.async_add_executor_job(archive.read_bytes)
    async def save_file(path,content):
        await hass.async_add_executor_job(Path(path).write_bytes,content)
        return True
    repository=IntegrationRepository(SimpleNamespace(hass=hass,core=SimpleNamespace(config_path=str(conf)),
        configuration=SimpleNamespace(plugin_path="www/community",theme_path="themes",appdaemon_path="appdaemon/apps",python_script_path="python_scripts"),
        async_download_file=download_file,async_save_file=save_file),"fixture/ha-mcp-forge")
    repository.data.domain="ha_mcp_forge";repository.data.id="987654";repository.data.config_flow=True
    repository.data.first_install=True
    repository.repository_manifest=RepositoryManifest.from_dict(json.loads((ROOT/"hacs.json").read_text()))
    assert repository.repository_manifest.zip_release and repository.repository_manifest.filename=="ha_mcp_forge.zip"
    repository.ref="v"+(ROOT/"VERSION").read_text().strip();repository.content.path.local=repository.localpath
    async def install_zip():
        await repository.async_download_zip_file({"name":"ha_mcp_forge.zip","url":"fixture://release/ha_mcp_forge.zip"},repository.validate)
        assert not repository.validate.errors,repository.validate.errors
        if not hacs_fixture:await repository.async_check_written_content()
        else:assert json.loads((conf/"custom_components"/"ha_mcp_forge"/"manifest.json").read_text())["domain"]=="ha_mcp_forge"
        await repository.async_post_installation()
        repository.data.first_install=False
    await install_zip()
    assert (conf/"custom_components"/"ha_mcp_forge"/"LICENSE").read_bytes()==(ROOT/"LICENSE").read_bytes()
    print("PASS: public license notice preserved by actual integration installation",flush=True)
    print("PASS: actual "+("HACS" if hacs_fixture else "Marketplace")+" release ZIP extraction and integration manifest validation",flush=True)
    import importlib
    notify=importlib.import_module("custom_components.ha_mcp_forge.admin_notify")
    notify.POLL_INTERVAL=.1
    # In the isolated fixture, surface startup exceptions without logging
    # credentials or changing the production runtime's sanitized status.
    runtime_cls=importlib.import_module("custom_components.ha_mcp_forge.native_server").NativeRuntime
    networks_module=importlib.import_module("custom_components.ha_mcp_forge.client_networks")
    # Replace only provider network download, never network enforcement or HA middleware.
    networks_module.fetch=lambda:json.dumps({"creationTime":"fixture","prefixes":[{"ipv4Prefix":"8.8.8.0/24"}]}).encode()
    native_start=runtime_cls.start
    async def verbose_start(self):
        try:return await native_start(self)
        except Exception as exc:
            import traceback;traceback.print_exc();raise
    runtime_cls.start=verbose_start
    try:from homeassistant.components.persistent_notification.helpers import _async_get_or_create_notifications
    except ImportError:from homeassistant.components.persistent_notification import _async_get_or_create_notifications
    from homeassistant.components import persistent_notification
    restart_notice=importlib.import_module("custom_components.ha_mcp_forge.restart_notice")
    persistent_notification.async_create(hass,"Fixture restart notification",title="Forge",notification_id=restart_notice.NOTIFICATION_ID)
    # Coverage is measured at the client, not the internally forwarded
    # request. Record names only; never archive request or response content.
    advertised_tools=set();successful_tools=set();tool_counts={"ok":0,"error":0}
    async def record_mcp_response(response):
        try:
            request=json.loads(response.request.content)
        except (ValueError,TypeError):
            return
        if not isinstance(request,dict) or request.get("method") not in {"tools/list","tools/call"}:
            return
        if not response.is_success:
            return
        await response.aread()
        try:
            message=response.json()
        except ValueError:
            return
        result=message.get("result")
        if not isinstance(result,dict):
            return
        if request["method"]=="tools/list":
            advertised_tools.update(item["name"] for item in result.get("tools",[]))
        else:
            if result.get("isError") is False:
                successful_tools.add(request["params"]["name"])
                tool_counts["ok"]+=1
            else:
                tool_counts["error"]+=1
    try:
        async with httpx.AsyncClient(base_url=base,follow_redirects=False,timeout=45,trust_env=False) as h,httpx.AsyncClient(timeout=45,trust_env=False,event_hooks={"response":[record_mcp_response]}) as local,aiohttp.ClientSession() as session:
            class PublicTLS:
                async def request(self,method,path,**kwargs):
                    headers={"X-Forwarded-For":"127.0.0.1","X-Forwarded-Proto":"https",**kwargs.pop("headers",{})}
                    return await h.request(method,path,headers=headers,**kwargs)
                async def get(self,path,**kw):return await self.request("GET",path,**kw)
                async def post(self,path,**kw):return await self.request("POST",path,**kw)
            public=PublicTLS()
            headers={"Authorization":"Bearer "+at}
            r=await h.post("/api/config/config_entries/flow",json={"handler":"ha_mcp_forge"},headers=headers)
            f=r.json();flow=f["flow_id"];assert f["type"]=="form" and f["step_id"]=="native",f
            # Simulate another service on Forge's preferred local port.
            blocker=socket.socket()
            try:
                blocker.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                try:blocker.bind(("127.0.0.1",8485));blocker.listen()
                except OSError:pass # a separate process may already occupy it
                obj=(await h.post("/api/config/config_entries/flow/"+flow,json={"confirm":True,"server_id":"fixture-primary","public_origin":""},headers=headers)).json()
                assert obj["type"]=="create_entry",obj
                entry=hass.config_entries.async_entries("ha_mcp_forge")[0]
                assert entry.runtime_data.ready,entry.runtime_data.error
                assert 8486<=entry.data["local_mcp_port"]<8495,entry.data["local_mcp_port"]
                print("PASS: native first setup selects and persists an available loopback port",flush=True)
            finally:blocker.close()
            assert restart_notice.NOTIFICATION_ID not in _async_get_or_create_notifications(hass)
            from homeassistant.components import frontend
            assert frontend.async_panel_exists(hass,"ha-mcp-forge")
            assert "ha-mcp-forge-admin" in (await h.get("/api/ha_mcp_forge_panel/forge-admin.js")).text
            for name in ("icon.png", "logo.png", "dark_logo.png", "icon@2x.png"):
                brand = await h.get("/api/brands/integration/ha_mcp_forge/" + name + "?placeholder=no", headers=headers)
                assert brand.status_code == 200 and brand.content == (ROOT/"custom_components/ha_mcp_forge/brand"/name).read_bytes(), (name,brand.status_code)
            print("PASS: actual HA same-origin brand endpoint serves original Forge icon and logo",flush=True)
            illustration=await h.get("/api/ha_mcp_forge_panel/forge-mascot.webp")
            assert illustration.status_code==200 and illustration.content==(ROOT/"api/forge-mascot.webp").read_bytes()
            async def connect(token):
                ws=await session.ws_connect(base+"/api/websocket")
                assert (await ws.receive_json())["type"]=="auth_required"
                await ws.send_json({"type":"auth","access_token":token});assert (await ws.receive_json())["type"]=="auth_ok";return ws
            ids={}
            async def ws(ws,action,success=True,**kw):
                i=ids.get(id(ws),0)+1;ids[id(ws)]=i;await ws.send_json({"id":i,"type":"ha_mcp_forge/native_"+action,**kw})
                r=await ws.receive_json();assert r["id"]==i and r["success"] is success,r
                return r.get("result")
            async with await connect(at) as a,await connect(ut) as u:
                state=await ws(a,"status");assert state["ready"] and not state["external_configured"] and not state["external_enabled"],state
                assert not state["lan_mcp_url"] and not state["lan_settings"]
                assert await ws(a,"accesses")==[], "New installation must not pre-authorize access keys"
                panel=hass.data[frontend.DATA_PANELS]["ha-mcp-forge"]
                assert state["sidebar_visible"] and panel.show_in_sidebar and panel.config_panel_domain=="ha_mcp_forge" and panel.require_admin
                await ws(u,"sidebar_set",False,visible=False)
                runtime_before=entry.runtime_data
                assert (await ws(a,"sidebar_set",visible=False))["sidebar_visible"] is False
                hidden=hass.data[frontend.DATA_PANELS]["ha-mcp-forge"]
                assert not hidden.show_in_sidebar and hidden.config_panel_domain=="ha_mcp_forge" and hidden.require_admin and entry.options["show_in_sidebar"] is False
                assert entry.runtime_data is runtime_before and (await ws(a,"status"))["ready"]
                route=await h.get("/ha-mcp-forge",headers=headers)
                assert route.status_code==200 or (route.status_code==302 and route.headers.get("location")=="/onboarding.html"),route.status_code
                assert (await ws(a,"sidebar_set",visible=True))["sidebar_visible"] is True
                assert hass.data[frontend.DATA_PANELS]["ha-mcp-forge"].show_in_sidebar
                from custom_components.ha_mcp_forge.tool_contract_notice import NOTIFICATION_ID as TOOL_NOTICE_ID, snapshot as tool_snapshot
                rt=entry.runtime_data;notice=rt.tool_contract_notice
                baseline=await hass.async_add_executor_job(notice._load)
                actual=await hass.async_add_executor_job(lambda:tool_snapshot(rt.backend.app.version,rt.backend.module.API_CONTRACT_VERSION,rt.backend.app.state.mcp_tool_catalogue()))
                assert baseline["current"]==actual and state["tool_contract_notice"] is None
                assert TOOL_NOTICE_ID not in _async_get_or_create_notifications(hass)
                # Synthetic, previously installed contract for the next observed
                # startup. This never changes the running tool schema or API.
                old={**actual,"release":"4.0.0","contract":"3.9.9","tools":{**actual["tools"]}}
                first_tool=next(iter(old["tools"]));old["tools"][first_tool]="f"*64
                await hass.async_add_executor_job(notice._save,{"schema":1,"current":old,"pending":None,"notified":False})
                from homeassistant.helpers import entity_registry as er
                from custom_components.ha_mcp_forge.credentials import CredentialStore as MigrationCredentialStore
                from homeassistant.auth import models as auth_models
                from datetime import timedelta
                migration_store=MigrationCredentialStore(hass,entry.data["storage_id"])
                fresh=await migration_store.async_load()
                first_system=hass.auth.async_get_refresh_token(fresh["refresh_id"]).user
                assert first_system.system_generated and first_system.id!=entry.data["native_owner"]
                assert await hass.config_entries.async_unload(entry.entry_id)
                await hass.auth.async_remove_user(first_system)
                old_refresh=await hass.auth.async_create_refresh_token(await hass.auth.async_get_user(entry.data["native_owner"]),client_name="HA MCP Forge "+entry.data["storage_id"][:8],token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,access_token_expiration=timedelta(days=365))
                old_record={k:v for k,v in fresh.items() if k not in {"runtime_user_id","runtime_refresh_id"}}
                old_record["refresh_id"]=old_refresh.id;await migration_store.async_save(old_record)
                registry=er.async_get(hass)
                for domain,key in (("sensor","version"),("binary_sensor","ready"),("binary_sensor","external_access")):
                    registry.async_get_or_create(domain,"ha_mcp_forge",f"{entry.entry_id}_{key}",config_entry=entry)
                assert await hass.config_entries.async_setup(entry.entry_id)
                migrated=await migration_store.async_load()
                assert migrated["refresh_id"]!=old_refresh.id and "runtime_refresh_id" not in migrated
                assert all(migrated[key]==old_record[key] for key in ("oauth_password","api_key","local_mcp_key","lan_mcp_key"))
                assert hass.auth.async_get_refresh_token(old_refresh.id) is None
                print("PASS: native owner-token migration preserves client credentials and retires the obsolete owner refresh",flush=True)
                changed_notice=(await ws(a,"status"))["tool_contract_notice"]
                assert changed_notice["changed"]==[first_tool] and changed_notice["from_contract"]=="3.9.9",changed_notice
                assert TOOL_NOTICE_ID in _async_get_or_create_notifications(hass)
                await ws(u,"tool_contract_acknowledge",False,notice_id=changed_notice["id"])
                await ws(a,"tool_contract_acknowledge",False,notice_id="0"*64)
                assert (await ws(a,"tool_contract_acknowledge",notice_id=changed_notice["id"]))["acknowledged"]
                assert (await ws(a,"status"))["tool_contract_notice"] is None
                assert TOOL_NOTICE_ID not in _async_get_or_create_notifications(hass)
                print("PASS: actual HA tools-update notification, first setup silent, admin-only exact acknowledgement",flush=True)
                def diagnostic_id(domain,key):
                    entity_id=registry.async_get_entity_id(domain,"ha_mcp_forge",f"{entry.entry_id}_{key}")
                    assert entity_id,(domain,key)
                    return entity_id
                external_id=diagnostic_id("switch","external_access")
                total_id=diagnostic_id("sensor","requests_total")
                permission_id=diagnostic_id("select","risk_updates")
                revoke_id=diagnostic_id("button","revoke_oauth_all")
                await entry.runtime_data.diagnostics.async_refresh()
                await hass.async_block_till_done()
                assert hass.states.get(external_id).state=="off"
                assert hass.states.get(permission_id).state=="confirm"
                assert int(hass.states.get(total_id).state)>=0
                assert registry.async_get(diagnostic_id("sensor","requests_minute")).disabled_by is not None
                for domain,key in (("sensor","version"),("binary_sensor","ready"),("binary_sensor","external_access")):
                    assert registry.async_get_entity_id(domain,"ha_mcp_forge",f"{entry.entry_id}_{key}") is None
                assert registry.async_get(permission_id).entity_category.value=="config"
                restart_switch=diagnostic_id("switch","restart_after_update")
                assert hass.states.get(restart_switch).state=="off"
                assert registry.async_get(external_id).entity_category is None

                assert registry.async_get(total_id).entity_category.value=="diagnostic"
                from custom_components.ha_mcp_forge.credentials import CredentialStore as RuntimeCredentialStore
                credential=await RuntimeCredentialStore(hass,entry.data["storage_id"]).async_load()
                system_refresh=hass.auth.async_get_refresh_token(credential.get("runtime_refresh_id",credential["refresh_id"]))
                assert system_refresh.user.system_generated and system_refresh.user.is_admin and system_refresh.user.local_only
                assert system_refresh.user.id!=entry.data["native_owner"]
                system_token=hass.auth.async_create_access_token(system_refresh)
                async with await connect(system_token) as system:
                    await ws(system,"risk_set",False,group="updates",mode="allow")
                    await ws(system,"oauth_password",False,reveal=True)
                async def direct_setting(token,domain,service,data):
                    return await h.post("/api/services/"+domain+"/"+service,json=data,headers={"Authorization":"Bearer "+token})
                assert (await direct_setting(at,"switch","turn_on",{"entity_id":restart_switch})).status_code==200
                assert hass.states.get(restart_switch).state=="on" and (await ws(a,"risk"))["restart_after_update"]
                await direct_setting(system_token,"switch","turn_off",{"entity_id":restart_switch})
                assert hass.states.get(restart_switch).state=="on"
                assert (await direct_setting(at,"switch","turn_off",{"entity_id":restart_switch})).status_code==200
                assert (await direct_setting(at,"select","select_option",{"entity_id":permission_id,"option":"block"})).status_code==200
                assert hass.states.get(permission_id).state=="block"
                assert (await ws(a,"risk"))["groups"]["updates"]=="block"
                for token in (system_token,ut):
                    response=await direct_setting(token,"select","select_option",{"entity_id":permission_id,"option":"allow"})
                    assert hass.states.get(permission_id).state=="block",response.text
                    await direct_setting(token,"button","press",{"entity_id":revoke_id})
                    await direct_setting(token,"switch","turn_on",{"entity_id":external_id})
                    assert hass.states.get(external_id).state=="off"
                original_scripts=(conf/"scripts.yaml").read_bytes()
                try:
                    (conf/"scripts.yaml").write_text(json.dumps({"forge_security_fixture":{"alias":"Fixture indirect policy attempt","sequence":[{"action":"select.select_option","target":{"entity_id":permission_id},"data":{"option":"allow"}}]}}))
                    await hass.services.async_call("script","reload",blocking=True)
                    response=await direct_setting(system_token,"script","forge_security_fixture",{})
                    await hass.async_block_till_done()
                    assert hass.states.get(permission_id).state=="block",response.text
                finally:
                    (conf/"scripts.yaml").write_bytes(original_scripts)
                    await hass.services.async_call("script","reload",blocking=True)
                await ws(a,"risk_set",group="updates",mode="confirm")
                assert hass.states.get(permission_id).state=="confirm"
                print("PASS: native config switch/select/buttons, separate local system identity, non-admin and indirect MCP script denied",flush=True)
                from unittest.mock import patch as patch_image
                hass.states.async_set("camera.forge_native_fixture","idle",{"friendly_name":"Fixture camera","access_token":"must_not_expose_camera_secret"})
                hidden=registry.async_get_or_create("camera","forge_fixture","forge-hidden",disabled_by=er.RegistryEntryDisabler.USER)
                backend=entry.runtime_data.backend.module
                upstream=backend.ha_request
                def no_all_states(method,path,*args,**kwargs):
                    assert not (method=="GET" and path=="/api/states"),"native camera inventory requested all HA states"
                    return upstream(method,path,*args,**kwargs)
                with patch_image.object(backend,"ha_request",side_effect=no_all_states):
                    image_info=await ws(a,"images")
                assert any(r["entity_id"]=="camera.forge_native_fixture" for r in image_info["entities"])
                assert any(r["entity_id"]==hidden.entity_id and r["disabled"] for r in image_info["entities"])
                assert "must_not_expose_camera_secret" not in str(image_info)
                hass.states.async_remove("camera.forge_native_fixture");registry.async_remove(hidden.entity_id)
                print("PASS: native camera/image inventory uses only scoped state and registry metadata, including disabled entities",flush=True)
                # Runtime discovery must work on a clean HA install without the
                # former optional helper or an HTTP/WS loopback inventory request.
                assert not (conf/"custom_components"/"ha_gpt_runtime").exists()
                from homeassistant.components import websocket_api as ha_ws
                from homeassistant.core import callback as ha_callback
                import voluptuous as vol
                calls=[]
                @ha_ws.websocket_command({"type":"input_boolean/forge_fixture_dynamic",vol.Required("entity_id"):str})
                @ha_callback
                def never_dispatch(hass,connection,msg):
                    calls.append(msg)
                    connection.send_error(msg["id"],"fixture","must not dispatch")
                ha_ws.async_register_command(hass,never_dispatch)
                rt=entry.runtime_data
                snapshot=await hass.async_add_executor_job(rt.backend.module._runtime_registry_snapshot)
                assert snapshot["complete"] and len(snapshot["commands"])>30,snapshot
                item=next(row for row in snapshot["commands"] if row["type"]=="input_boolean/forge_fixture_dynamic")
                assert item["required_fields"]==["entity_id"] and not calls
                assert not any(row["type"].startswith(("ha_mcp_forge/","ha_gpt_runtime/")) for row in snapshot["commands"])
                details=await hass.async_add_executor_job(rt.backend.module._integration_details,"input_boolean")
                dyn=next(row for row in details["commands"] if row["type"]=="input_boolean/forge_fixture_dynamic")
                assert dyn["runtime_status"]=="registered" and dyn["access"]=="unknown" and dyn["requires_local_read_approval"] and not calls
                print("PASS: live Core registry discovered directly without legacy runtime files, no handler dispatch or authorization expansion",flush=True)
                # Real native update entities, using a local deterministic palette
                # fixture instead of network access or a public npm package.
                import importlib
                runtime=entry.runtime_data
                nr=importlib.import_module(runtime.backend.name+".nodered")
                from unittest.mock import patch
                pkg="node-red-contrib-forge-fixture"
                seen=[]
                def npm(name,tag):
                    seen.append(name);return {"version":"1.1.0"}
                with patch.object(nr,"settings",lambda _root:{}),patch.object(nr,"native_read",lambda cfg,req:{"modules":[{"name":pkg,"version":"1.0.0"}]}),patch.object(nr,"npm_metadata",npm):
                    await ws(u,"nodered_update_inventory",False)
                    inv=await ws(a,"nodered_update_inventory")
                    assert inv["available"] and next(row for row in inv["modules"] if row["name"]==pkg)["version"]=="1.0.0"
                    await ws(u,"nodered_update_select",False,module=pkg,enabled=True)
                    await ws(a,"nodered_update_select",False,module="not-installed",enabled=True)
                    await ws(a,"nodered_update_select",False,module="node-red",enabled=True)
                    await ws(u,"nodered_update_configure",False,modules=[pkg])
                    await ws(a,"nodered_update_configure",modules=[])
                    assert (await ws(a,"nodered_update_select",module=pkg,enabled=True))["modules"]==[pkg]
                    for _ in range(100):
                        update_states=[s for s in hass.states.async_all("update") if s.attributes.get("title")==pkg]
                        if update_states and update_states[0].state=="on":break
                        await asyncio.sleep(.05)
                    assert update_states and update_states[0].state=="on",update_states
                    assert update_states[0].attributes["installed_version"]=="1.0.0"
                    assert update_states[0].attributes["latest_version"]=="1.1.0"
                    assert update_states[0].attributes["supported_features"]==0 and set(seen)=={pkg}
                    await ws(a,"nodered_update_select",module=pkg,enabled=False)
                    for _ in range(100):
                        if not hass.states.get(update_states[0].entity_id) or hass.states.get(update_states[0].entity_id).state=="unavailable":break
                        await asyncio.sleep(.05)
                    assert not hass.states.get(update_states[0].entity_id) or hass.states.get(update_states[0].entity_id).state=="unavailable"
                print("PASS: actual HA native read-only Update entity for selected installed palette package; admin-only configuration and removal",flush=True)
                await ws(u,"lan_key",False,reveal=True)
                await ws(a,"lan_key",False,reveal=True)
                lan_aid=(await ws(a,"access_create",label="Fixture LAN",kind="lan",provider="custom"))["id"]
                assert len((await ws(a,"access_secret",client=lan_aid,reveal=True))["secret"])==64
                await ws(a,"lan_configure",False,address="0.0.0.0",network="0.0.0.0/0",port=8495,enabled=True,confirm=True)
                assert not (await ws(a,"status"))["lan_settings"]

                for session_ws,success in ((a,True),(u,False)):
                    seq=ids.get(id(session_ws),0)+1;ids[id(session_ws)]=seq
                    await session_ws.send_json({"id":seq,"type":"ha_mcp_forge/boot_status"})
                    msg=await session_ws.receive_json();assert msg["id"]==seq and msg["success"] is success,msg
                    if success:assert msg["result"]["running"] is True and msg["result"]["process_started_at"]>0,msg
                assert (await ws(a,"risk"))["groups"]=={"restart":"confirm","host_restart":"confirm","service_restart":"confirm","updates":"confirm","installations":"confirm","destructive":"confirm","security":"confirm"}
                original=(await ws(a,"risk"))["groups"]
                profile={"format":"ha-mcp-forge-policy","version":3,"groups":{**original,"updates":"block"}}
                await ws(u,"risk_import",False,expected=original,profile=profile,confirm=True)
                await ws(a,"risk_import",False,expected=original,profile=profile,confirm=False)
                assert (await ws(a,"risk_import",expected=original,profile=profile,confirm=True))["groups"]["updates"]=="block"
                await ws(a,"risk_import",False,expected=original,profile=profile,confirm=True)
                assert (await ws(a,"risk_import",expected=profile["groups"],profile={**profile,"groups":original},confirm=True))["groups"]==original
                await ws(u,"risk_set",False,group="updates",mode="allow")
                await ws(u,"local_key",False,reveal=True)
                await ws(a,"local_key",False,reveal=True)
                primary_aid=(await ws(a,"access_create",label="Fixture local primary",kind="local",provider="custom"))["id"]
                await ws(a,"access_change",client=primary_aid,label="Fixture local primary",enabled=True,read_only=False)
                key=(await ws(a,"access_secret",client=primary_aid,reveal=True))["secret"];addr=state["local_mcp_url"]
                auth={"Authorization":"Bearer "+key}
                assert (await local.post(addr,json=INITIAL)).status_code==401
                assert (await local.post(addr,json=INITIAL,headers={**auth,"Origin":"http://evil.invalid"})).status_code==403
                r=await local.post(addr,json=INITIAL,headers=auth);assert r.status_code==200,r.text
                assert len((await local.post(addr,json={"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}},headers=auth)).json()["result"]["tools"])==28
                def tool(name,body,oid=None):
                    args={"target_server":state["server_id"],"body":body}
                    if oid:args["operation_id"]=oid
                    return {"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":name,"arguments":args}}
                await ws(u,"access_create",False,label="Forbidden",kind="local",provider="custom")
                other=(await ws(a,"access_create",label="Fixture local assistant",kind="local",provider="custom"))["id"]
                await ws(u,"access_secret",False,client=other,reveal=True)
                other_auth={"Authorization":"Bearer "+(await ws(a,"access_secret",client=other,reveal=True))["secret"]}
                assert (await local.post(addr,json=INITIAL,headers=other_auth)).status_code==200
                # Arbitrary individually approved logs use the existing
                # authenticated read facade and never disclose paths to MCP.
                testlog=conf/"fixture-external.log"
                await hass.async_add_executor_job(testlog.write_text,"first\npassword=do-not-return\nfixture log text\n")
                await ws(u,"log_candidates",False)
                candidates=await ws(a,"log_candidates")
                assert any(row["path"]==str(testlog) for row in candidates["files"]),candidates
                await ws(u,"log_change",False,operation="add",ident="",name="External fixture",path=str(testlog),confirm=True)
                await ws(a,"log_change",False,operation="add",ident="",name="External fixture",path=str(testlog),confirm=False)
                added=await ws(a,"log_change",operation="add",ident="",name="External fixture",path=str(testlog),confirm=True)
                async def logs(command,payload):
                    body={"requests":[{"type":"integration","domain":"external_services","command":command,"payload":payload}]}
                    res=(await local.post(addr,json=tool("ha_read_batch",body),headers=auth)).json()["result"]
                    return json.loads(res["content"][0]["text"])["results"][0]
                inventory=(await logs("@log_sources",{}))["result"]["result"]["sources"]
                assert inventory==[{"id":added["id"],"name":"External fixture","available":True}],inventory
                result=(await logs("@log_tail",{"id":added["id"],"lines":3}))["result"]["result"]
                assert result["lines"]==["first","[REDACTED]","fixture log text"],result
                assert not (await logs("@log_tail",{"id":added["id"],"path":str(testlog)}))["ok"]
                await ws(a,"log_change",operation="disable",ident=added["id"],name="",path="",confirm=True)
                assert not (await logs("@log_sources",{}))["result"]["result"]["sources"]
                assert not (await logs("@log_tail",{"id":added["id"]}))["ok"]
                await ws(a,"log_change",operation="enable",ident=added["id"],name="",path="",confirm=True)
                assert (await logs("@log_tail",{"id":added["id"]}))["ok"]
                await ws(u,"z2m_log_set",False,source="history",enabled=False,confirm=True)
                await ws(a,"z2m_log_set",False,source="history",enabled=False,confirm=False)
                await ws(a,"z2m_log_set",source="history",enabled=False,confirm=True)
                await ws(a,"z2m_log_set",source="live",enabled=False,confirm=True)
                for src in ("history","live","auto"):
                    reply=(await local.post(addr,json=tool("ha_z2m_logs",{"source":src,"lines":1}),headers=auth)).json()["result"]
                    assert reply.get("isError"),reply
                await ws(a,"z2m_log_set",source="history",enabled=True,confirm=True)
                await ws(a,"z2m_log_set",source="live",enabled=True,confirm=True)
                await ws(a,"log_change",operation="remove",ident=added["id"],name="",path="",confirm=True)
                assert not (await logs("@log_tail",{"id":added["id"]}))["ok"]
                assert await hass.async_add_executor_job(testlog.exists)
                print("PASS: actual HA admin-approved individual log read, redaction, path override denial and revocation without deleting log",flush=True)
                # Disable the actual HA service/device, not the Forge access switch.
                from homeassistant.helpers import device_registry as dr
                device_registry=dr.async_get(hass);identifier=("ha_mcp_forge",entry.entry_id+"_access_"+other)
                lookup_child=getattr(device_registry,"async_get_child_device_by_identifier",None)
                for _ in range(40):
                    access_device=(lookup_child(identifier,entry.entry_id) if lookup_child else None) or device_registry.async_get_device_by_identifier(identifier,entry.entry_id)
                    if access_device is not None:break
                    await asyncio.sleep(.05)
                assert access_device is not None
                device_registry.async_update_device(access_device.id,disabled_by=dr.DeviceEntryDisabler.USER)
                row=next(x for x in await ws(a,"accesses") if x["id"]==other)
                assert row["enabled"] and row["ha_disabled"] and not row["effective_enabled"]
                assert (await local.post(addr,json=INITIAL,headers=other_auth)).status_code==401
                assert (await local.post(addr,json=INITIAL,headers=auth)).status_code==200
                before_device_reload=entry.runtime_data
                device_registry.async_update_device(access_device.id,disabled_by=None)
                row=next(x for x in await ws(a,"accesses") if x["id"]==other)
                assert row["effective_enabled"] and not row["ha_disabled"]
                assert (await local.post(addr,json=INITIAL,headers=other_auth)).status_code==200
                # HA schedules a real, debounced config-entry reload when
                # registry entities are re-enabled. Do not start unrelated
                # writes while that reload is pending. Exercise HA's actual
                # lifecycle and verify the same credentials and listener return.
                from homeassistant.config_entries import ConfigEntryState,RELOAD_AFTER_UPDATE_DELAY
                reload_deadline=asyncio.get_running_loop().time()+RELOAD_AFTER_UPDATE_DELAY+25
                while asyncio.get_running_loop().time()<reload_deadline:
                    runtime=entry.runtime_data
                    if runtime is not before_device_reload and entry.state is ConfigEntryState.LOADED and runtime.ready:
                        break
                    await asyncio.sleep(.2)
                else:raise AssertionError("HA did not complete the scheduled registry re-enable reload")
                assert runtime.local.url==addr, "Local MCP address changed on HA reload"
                assert (await local.post(addr,json=INITIAL,headers=other_auth)).status_code==200
                assert (await local.post(addr,json=INITIAL,headers=auth)).status_code==200
                row=next(x for x in await ws(a,"accesses") if x["id"]==other)
                assert row["effective_enabled"] and not row["ha_disabled"]
                print("PASS: delayed real HA entity re-enable reload preserves the local listener and exact credentials",flush=True)
                write=tool("ha_service",{"domain":"input_boolean","service":"toggle","target":{"entity_id":"input_boolean.forge_test"}},"fixture-local-read-only")
                assert (await local.post(addr,json=write,headers=other_auth)).json()["result"]["isError"]
                await ws(a,"access_change",client=other,label="Fixture local assistant",enabled=True,read_only=False)
                # Actual state attribution, not merely an internal audit label.
                target="input_boolean.forge_test"
                async def actor_write(headers,service,oid,label):
                    result=(await local.post(addr,json=tool("ha_service",{
                        "domain":"input_boolean","service":service,"target":{"entity_id":target}},oid),headers=headers)).json()
                    assert not result["result"]["isError"],result
                    actor_id=hass.states.get(target).context.user_id
                    actor=await hass.auth.async_get_user(actor_id)
                    assert actor and actor.name==label and actor.system_generated and actor.local_only and not actor.credentials
                    assert not actor.refresh_tokens, "Request credential was not retired"
                    return actor_id
                first_actor=await actor_write(auth,"turn_on","fixture-actor-one","Fixture local primary")
                second_actor=await actor_write(other_auth,"turn_off","fixture-actor-two","Fixture local assistant")
                assert first_actor!=second_actor
                await ws(a,"access_change",client=other,label="Fixture renamed assistant",enabled=True,read_only=False)
                assert (await actor_write(other_auth,"turn_on","fixture-actor-rename","Fixture renamed assistant"))==second_actor
                assert (await actor_write(auth,"turn_off","fixture-actor-restore","Fixture local primary"))==first_actor
                print("PASS: real HA entity state context identifies the exact named access; distinct credentials and rename lifecycle",flush=True)
                await ws(a,"access_risk",client=other,group="restart",mode="block")
                preview=tool("ha_integration",{"domain":"homeassistant","command":"@critical_prepare","payload":{"action":"restart"},"confirm_write":False},"fixture-local-restart-policy")
                blocked=(await local.post(addr,json=preview,headers=other_auth)).json()["result"]
                assert "blocked" in json.dumps(blocked).lower(),blocked
                await ws(a,"access_change",client=other,label="Fixture renamed assistant",enabled=False,read_only=False)
                assert (await local.post(addr,json=INITIAL,headers=other_auth)).status_code==401
                assert (await local.post(addr,json=INITIAL,headers=auth)).status_code==200
                await ws(a,"access_reset",client=other,operation="remove",confirm=True)
                retired=await hass.auth.async_get_user(second_actor)
                assert retired and retired.name=="Fixture renamed assistant" and not retired.is_active and not retired.refresh_tokens and not retired.is_admin

                print("PASS: real independent local credential, read-only, scoped critical block, pause/removal and other access unaffected",flush=True)
                await hass.async_add_executor_job(entry.runtime_data.state().telemetry.queue.join)
                await entry.runtime_data.diagnostics.async_refresh()
                assert int(hass.states.get(total_id).state)>0
                assert not any("token" in key.lower() or "secret" in key.lower() for key in hass.states.get(total_id).attributes)
                assert hass.states.get(diagnostic_id("sensor","last_successful_access")).state not in ("unavailable","unknown")
                print("PASS: native diagnostic entities, shared aggregate-only poll, optional rates and last successful access",flush=True)
                denied_setting=(await local.post(addr,json=tool("ha_service",{"domain":"select","service":"select_option","target":{"entity_id":permission_id},"service_data":{"option":"allow"}},"fixture-deny-forge-setting"),headers=auth)).json()["result"]
                assert denied_setting["isError"] and hass.states.get(permission_id).state=="confirm"
                health=(await local.post(addr,json=tool("ha_health",{}),headers=auth)).json()["result"]
                assert not health["isError"],health
                health_data=json.loads(health["content"][0]["text"])
                inventory_check=health_data["checks"]["runtime_inventory"]
                assert inventory_check["source"]=="home_assistant" and inventory_check["complete"] and inventory_check["commands"]>30,inventory_check
                await ws(u,"knowledge",False,operation="status",payload={})
                assert (await ws(a,"knowledge",operation="status",payload={}))["total"]==0
                create={"action":"create","entry":{"title":"Fixture decision","body":"Local technical note","kind":"decision","status":"needs_action","tags":["fixture"]}}
                plan=(await ws(a,"knowledge",operation="plan",payload=create))["plan_hash"]
                await ws(a,"knowledge",False,operation="apply",payload={**create,"plan_hash":plan},confirm=False)
                response=await local.post(addr,json=tool("ha_integration",{"domain":"forge_knowledge","command":"@knowledge_apply","payload":{**create,"plan_hash":plan},"confirm_write":True},"fixture-knowledge-create"),headers=auth)
                assert not response.json()["result"]["isError"],response.text
                result=await ws(a,"knowledge",operation="list",payload={"q":"fixture decision"})
                assert result["total"]==1 and "body" not in result["items"][0]
                note=result["items"][0]
                response=await local.post(addr,json=tool("ha_read_batch",{"requests":[{"type":"integration","domain":"forge_knowledge","command":"@knowledge_get","payload":{"id":note["id"]}}]}),headers=auth)
                assert "Local technical note" in response.text and not response.json()["result"]["isError"],response.text
                assert (await ws(a,"approval_notify"))["selected"]==""
                assert (await ws(a,"approval_notify"))["sidebar"] is True
                await ws(u,"approval_notify",False,sidebar=False,confirm=True)
                await ws(a,"approval_notify",False,sidebar=False,confirm=False)
                assert (await ws(a,"approval_notify",sidebar=False,confirm=True))["sidebar"] is False
                assert (await ws(a,"approval_notify"))["sidebar"] is False
                assert (await ws(a,"approval_notify",sidebar=True,confirm=True))["sidebar"] is True
                await ws(u,"approval_notify",False,selected="",confirm=True)
                await ws(a,"approval_notify",False,selected="invalid-mobile",confirm=True)
                print("PASS: real HA admin knowledge view and denied regular user, actual MCP create/read, explicit confirmation and notification selection",flush=True)
                # Retired one-time importer must be unavailable, including for admins.
                await ws(a,"knowledge",False,operation="sources",payload={})
                await ws(a,"knowledge",False,operation="import_preview",payload={"entity_id":"todo.fixture"})
                await ws(a,"knowledge",False,operation="import_apply",payload={"entity_id":"todo.fixture","plan_hash":"f"*64},confirm=True)
                await ws(a,"migration_retry",False,confirm=True)
                # Simulate the exact persisted shape of an already imported row.
                # Existing source metadata and original text must survive unchanged.
                old_title="WISSEN – fixture "+"ä"*600;old_body="Unicode ä"*4500;old_id="a"*64
                original={"uid":"old-uid","summary":old_title,"description":old_body,"status":"needs_action"}
                def seed_old_knowledge():
                    store=runtime.backend.module._knowledge()
                    with store.db() as c:
                        c.execute("INSERT INTO notes(id,title,body,kind,status,tags,version,updated,search,source,source_uid,source_digest,original) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",(old_id,old_title,old_body,"knowledge","needs_action","[]",1,"2026-01-01T00:00:00+00:00",old_title.casefold(),"todo.fixture","old-uid","b"*64,json.dumps(original)))
                        store._bump(c)
                await hass.async_add_executor_job(seed_old_knowledge)
                persisted=await ws(a,"knowledge",operation="get",payload={"id":old_id,"limit":262144,"original":True})
                assert persisted["original"]==original and persisted["body"]==old_body,persisted
                print("PASS: retired import/migration commands denied; existing imported knowledge preserved with exact original metadata",flush=True)
                r=await local.post(addr,json=tool("ha_state_get",{"entity_id":"sensor.forge_test"}),headers=auth);assert "42" in r.text and not r.json()["result"]["isError"],r.text
                r=await local.post(addr,json=tool("ha_read_batch",{"requests":[{"type":"info","mode":"overview"},{"type":"search_states","mode":"fuzzy","q":"forg tset"}]}),headers=auth);assert not r.json()["result"]["isError"] and "entities_by_domain" in r.text and "sensor.forge_test" in r.text,r.text
                startup=await local.post(addr,json=tool("ha_read_batch",{"requests":[{"type":"integration","domain":"integration","command":"integration/setup_info","payload":{}}]}),headers=auth)
                startup_outer=startup.json()["result"];assert not startup_outer["isError"],startup_outer
                timing_result=json.loads(startup_outer["content"][0]["text"])["results"][0]
                assert timing_result["ok"] and any(row["domain"]=="homeassistant" and isinstance(row["seconds"],(float,int)) for row in timing_result["result"]["result"]),timing_result
                bad_startup=await local.post(addr,json=tool("ha_read_batch",{"requests":[{"type":"integration","domain":"integration","command":"integration/setup_info","payload":{"unexpected":True}}]}),headers=auth)
                bad=json.loads(bad_startup.json()["result"]["content"][0]["text"]);assert not bad["results"][0]["ok"],bad
                print("PASS: actual read-only HA integration setup timings with exact empty payload",flush=True)

                r=await local.post(addr,json=tool("ha_service",{"domain":"input_boolean","service":"turn_on","target":{"entity_id":"input_boolean.forge_test"}},"native-test-normal-write"),headers=auth);assert not r.json()["result"]["isError"],r.text
                assert hass.states.get("input_boolean.forge_test").state=="on"
                renderer_python=os.environ.get("FORGE_RENDERER_FIXTURE_PYTHON")
                renderer_chrome=os.environ.get("FORGE_RENDERER_FIXTURE_CHROMIUM")
                if renderer_python and renderer_chrome:
                    if "onboarding" in hass.data:hass.data["onboarding"].onboarded=True
                    from homeassistant.components.frontend.storage import async_user_store
                    owner_store=await async_user_store(hass,entry.data["native_owner"])
                    prior_language=owner_store.data.get("language")
                    await owner_store.async_set_item("language",{"language":"de"})
                    assert await hass.async_add_executor_job(entry.runtime_data._renderer_language)=="de"
                    rid=ids.get(id(a),0)+1;ids[id(a)]=rid
                    await a.send_json({"id":rid,"type":"lovelace/dashboards/create","url_path":"forge-fixture","title":"Forge fixture","show_in_sidebar":True,"require_admin":False})
                    result=await a.receive_json();assert result["success"],result
                    rid+=1;ids[id(a)]=rid
                    await a.send_json({"id":rid,"type":"lovelace/config/save","url_path":"forge-fixture","config":{"views":[{"title":"Forge fixture view","path":"fixture-view","cards":[{"type":"markdown","content":"Forge actual dashboard fixture {{ states('input_boolean.forge_test') }}"},{"type":"history-graph","entities":["input_boolean.forge_test"],"hours_to_show":1}]},{"title":"Unapproved view","path":"unapproved-view","cards":[{"type":"markdown","content":"Private fixture view"}]},{"title":"Map fixture","path":"map-fixture","cards":[{"type":"map","entities":["device_tracker.forge_test_map"],"default_zoom":13}]}]}})
                    result=await a.receive_json();assert result["success"],result
                    # Real HA frontend through the same independent relay application.
                    # TCP loopback is used only by this isolated fixture because some
                    # executors prohibit AF_UNIX; packaged service uses a private socket.
                    from aiohttp import web
                    from importlib import import_module
                    relay_application=import_module(entry.runtime_data.backend.module.__package__+".renderer_relay").application
                    user_id,read_token=await entry.runtime_data._create_render_access()
                    relay_runner=web.AppRunner(relay_application(base,"forge-fixture",read_token,["Forge actual dashboard fixture {{ states('input_boolean.forge_test') }}"]),access_log=None)
                    await relay_runner.setup()
                    relay_port=port()
                    try:
                        await web.TCPSite(relay_runner,"127.0.0.1",relay_port).start()
                        relay_code="import json,sys; from dashboard_renderer import browser_capture; opts=json.load(sys.stdin); meta={}; image=browser_capture(**opts,capture_meta=meta); assert len(image)>1000 and meta['history_requests']>0 and meta['history_failed']==0 and meta['history_pending']==0 and 1<=meta['history_peak_inflight']<=3 and meta['history_upstream_requests']<=meta['history_requests'],meta; print('RELAY_BROWSER_PASS',len(image),json.dumps(meta))"
                        relay_proc=await asyncio.create_subprocess_exec(renderer_python,"-c",relay_code,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env={**os.environ,"PYTHONPATH":str(ROOT/"host-extension")})
                        out,err=await asyncio.wait_for(relay_proc.communicate(json.dumps({"ha_origin":f"http://127.0.0.1:{relay_port}","dashboard":"forge-fixture","view":"fixture-view","access_token":read_token,"chromium_path":renderer_chrome,"approved_templates":["Forge actual dashboard fixture {{ states('input_boolean.forge_test') }}"]}).encode()),55)
                        assert relay_proc.returncode==0 and b"RELAY_BROWSER_PASS" in out,(relay_proc.returncode,err.decode(errors="replace")[-700:])
                        print("PASS: actual HA frontend and Chromium sandbox through independently enforced relay",flush=True)
                        if "map_tiles" in hass.config.components:
                            # Exercise HA's actual map route authentication and
                            # the real frontend, without contacting tile servers
                            # or using a real person's location. Only map assets
                            # after HA's own authentication are synthetic.
                            from homeassistant.components.map_tiles.views import _MapTilesView
                            from unittest.mock import patch
                            import struct,zlib
                            def chunk(kind,data):
                                return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data)&0xffffffff)
                            raster=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",256,256,8,2,0,0,0))+chunk(b"IDAT",zlib.compress((b"\0"+b"\xe8\xec\xe5"*256)*256))+chunk(b"IEND",b"")
                            # Fixed fixture coordinates; do not rely on any actual
                            # household or user location.
                            hass.states.async_set("device_tracker.forge_test_map","not_home",{"latitude":1.0,"longitude":1.0,"gps_accuracy":10,"friendly_name":"Map fixture"})
                            map_requests=[]
                            async def serve_fixture(self,key,url):
                                map_requests.append(key)
                                if key=="tilejson.json":data=json.dumps({"tilejson":"3.0.0","tiles":["/api/map_tiles/vector/{z}/{x}/{y}.mvt"],"minzoom":0,"maxzoom":14,"vector_layers":[]}).encode()
                                elif key.endswith(".png"):data=raster
                                elif key.endswith(".json"):data=b"{}"
                                else:data=b""
                                return web.Response(body=data,content_type=self.content_type)
                            map_capture="import json,sys; from dashboard_renderer import browser_capture; opts=json.load(sys.stdin); meta={}; image=browser_capture(**opts,capture_meta=meta); assert len(image)>1000; print(json.dumps(meta))"
                            with patch.object(_MapTilesView,"_async_serve",serve_fixture):
                                proc=await asyncio.create_subprocess_exec(renderer_python,"-c",map_capture,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env={**os.environ,"PYTHONPATH":str(ROOT/"host-extension")})
                                map_out,map_err=await asyncio.wait_for(proc.communicate(json.dumps({"ha_origin":f"http://127.0.0.1:{relay_port}","dashboard":"forge-fixture","view":"map-fixture","access_token":read_token,"chromium_path":renderer_chrome}).encode()),55)
                                assert proc.returncode==0,(map_err.decode(errors="replace")[-800:],map_requests[:12])
                                map_meta=json.loads(map_out)
                                assert any(key.startswith(("raster/","vector/")) for key in map_requests),(map_meta,map_requests[:12])
                                assert not map_meta.get("map_tiles_incomplete"),map_meta
                                assert not map_meta.get("pending_indicators"),map_meta
                            print("PASS: real HA map frontend through private relay with authenticated synthetic map tiles",flush=True)

                    finally:
                        await relay_runner.cleanup()
                        await entry.runtime_data._drop_render_access(user_id)
                    render_port=port();render_key="e4"*32
                    ipc=conf/".storage"/"ha_mcp_forge_renderer";ipc.mkdir(mode=0o700,parents=True,exist_ok=True)
                    # A real socket when supported; the managed cloud executor
                    # denies AF_UNIX, so exercise the identical relay via TCP
                    # transport in that fixture without weakening product code.
                    unix_available=True
                    try:
                        with socket.socket(socket.AF_UNIX) as probe:probe.bind(str(ipc/"test.sock"))
                        (ipc/"test.sock").unlink()
                    except PermissionError:
                        unix_available=False
                        if os.environ.get("FORGE_REQUIRE_REAL_IPC")=="1":raise
                    bridge_module=import_module(entry.runtime_data.backend.module.__package__+".host_extension_client")
                    original_render=bridge_module.render_dashboard
                    if unix_available:
                        (ipc/"key").write_text(render_key);(ipc/"key").chmod(0o600)
                        endpoint=ipc/"render.sock"
                        code=f"import socket,os,uvicorn,host_extension,renderer_loopback; from pathlib import Path; renderer_loopback.IPC_ROOT=Path({str(ipc)!r}); s=socket.socket(socket.AF_UNIX); s.bind({str(endpoint)!r}); os.chmod({str(endpoint)!r},0o600); s.listen(32); uvicorn.Server(uvicorn.Config(host_extension.app,access_log=False,log_level='error')).run(sockets=[s])"
                        fixture_origin="http://127.0.0.1"
                    else:
                        # Start a per-capture checked HA relay on the same loop
                        # as the test Core. The renderer points only to this port.
                        fixture_relay_port=port();fixture_origin=f"http://127.0.0.1:{fixture_relay_port}"
                        async def open_fixture_relay(target,dashboard,token,templates,opts,name):
                            runner=web.AppRunner(relay_application(target,dashboard,token,templates or (), (opts or {}).get("profile"),name or "HA MCP Forge"),access_log=None)
                            await runner.setup()
                            await web.TCPSite(runner,"127.0.0.1",fixture_relay_port).start()
                            return runner
                        def via_relay(cfg,dashboard,view,token,viewport="desktop",**kw):
                            runner=asyncio.run_coroutine_threadsafe(open_fixture_relay(kw["ha_origin"],dashboard,token,kw.get("approved_templates"),kw.get("render_options"),kw.get("display_name")),hass.loop).result(10)
                            try:return original_render(cfg,dashboard,view,token,viewport,**kw)
                            finally:asyncio.run_coroutine_threadsafe(runner.cleanup(),hass.loop).result(10)
                        bridge_module.render_dashboard=via_relay
                        code=f"import uvicorn,host_extension;uvicorn.run(host_extension.app,host='127.0.0.1',port={render_port},access_log=False,log_level='error')"
                    renderer=await asyncio.create_subprocess_exec(renderer_python,"-c",code,env={**os.environ,"PYTHONPATH":str(ROOT/"api")+os.pathsep+str(ROOT/"host-extension"),"FORGE_HOST_EXTENSION_KEY":render_key,"FORGE_RENDERER_ENABLED":"1","FORGE_CHROMIUM_PATH":renderer_chrome,"FORGE_RENDER_HA_ORIGIN":fixture_origin,"FORGE_RENDER_LOCAL_IPC":"1" if unix_available else "0","FORGE_RENDER_SECURITY_STATUS":"isolated" if unix_available else "unverified"})
                    try:
                        origin=f"http://127.0.0.1:{render_port}"
                        for _ in range(60):
                            try:
                                if unix_available:
                                    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(endpoint)),base_url="http://renderer.local") as check:
                                        reply=await check.get("/v1/health",headers={"Authorization":"Bearer "+render_key})
                                else:reply=await local.get(origin+"/v1/health",headers={"Authorization":"Bearer "+render_key})
                                if reply.status_code==200:break
                            except httpx.HTTPError:pass
                            await asyncio.sleep(.1)
                        else:raise AssertionError("Renderer fixture unavailable")
                        if unix_available:
                            assert (await ws(a,"pair_renderer",confirm=True))["dashboard_rendering_available"]
                            print("PASS: actual renderer paired through Unix socket",flush=True)
                        else:
                            fields={"url":origin,"username":"","password":"","token":render_key,"allow_write":False,"keep_credentials":False}
                            assert (await ws(a,"service_configure",name="host_extension",fields=fields))["dashboard_rendering_available"]
                            print("LIMITATION: Unix socket unavailable; all live captures use the same checked relay over test loopback",flush=True)
                        assert (await ws(a,"images"))["screenshot_renderer"]
                        before={u.id for u in await hass.auth.async_get_users()}
                        rejected=await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_render","dashboard":"forge-fixture"}),headers=auth)
                        assert rejected.json()["result"]["isError"]
                        assert "forge-fixture/fixture-view" in (await ws(a,"image_change",category="screenshot_views",target="forge-fixture/fixture-view",enabled=True,confirm=True))["screenshot_views"]
                        assert (await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_render","dashboard":"forge-fixture","view":"unapproved-view"}),headers=auth)).json()["result"]["isError"]
                        assert (await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_render","dashboard":"forge-fixture"}),headers=auth)).json()["result"]["isError"]
                        response=await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_render","dashboard":"forge-fixture","view":"fixture-view"}),headers=auth,timeout=60)
                        outer=response.json()["result"];assert not outer["isError"],outer
                        assert outer["content"][1]["type"]=="image" and {u.id for u in await hass.auth.async_get_users()}==before,outer["content"][0]
                        metadata=json.loads(outer["content"][0]["text"]);assert metadata["source_type"]=="live_dashboard_render",metadata
                        screenshot=os.environ.get("FORGE_RENDERER_FIXTURE_OUTPUT")
                        if screenshot:Path(screenshot).write_bytes(base64.b64decode(outer["content"][1]["data"]))
                        mobile=await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_render","dashboard":"forge-fixture","view":"fixture-view","viewport":"mobile"}),headers=auth,timeout=60)
                        body=mobile.json()["result"];assert not body["isError"],body
                        meta=json.loads(body["content"][0]["text"]);assert meta["viewport"]=="mobile" and meta["image"]["width"]<=390 and meta["image"]["height"]<=844 and {u.id for u in await hass.auth.async_get_users()}==before,meta
                        # Real native MCP / admin transport: prefer the exact
                        # locally started session over the optional headless
                        # renderer. The fixture submits the actual render above
                        # instead of asking the automated browser to share a screen.
                        # An automatically generated Overview has no saved Lovelace configuration.
                        overview=await ws(a,"image_dashboard",dashboard="default")
                        if overview.get("generated"):
                            await ws(a,"image_change",category="screenshots",target="default",enabled=True,confirm=True)
                            automatic=await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_render","dashboard":"default"}),headers=auth,timeout=60)
                            automatic_result=automatic.json()["result"];assert not automatic_result["isError"],automatic_result
                            assert automatic_result["content"][1]["type"]=="image"
                            overview_output=os.environ.get("FORGE_RENDERER_OVERVIEW_OUTPUT")
                            if overview_output:Path(overview_output).write_bytes(base64.b64decode(automatic_result["content"][1]["data"]))
                            await ws(a,"image_change",category="screenshots",target="default",enabled=False,confirm=True)
                            print("PASS: renderer captures actual auto-generated Overview after explicit whole-dashboard approval",flush=True)
                        # Real profile-specific permissions; no administrator token
                        # is ever delivered to the screenshot browser.
                        owner_id=entry.data["native_owner"]
                        profile_rows=(await ws(a,"images"))["profiles"]
                        regular=next(row for row in profile_rows if not row["is_admin"] and row["supported"])
                        assert any(row["id"]==owner_id and row["is_admin"] for row in profile_rows),profile_rows
                        rid=ids.get(id(a),0)+1;ids[id(a)]=rid
                        await a.send_json({"id":rid,"type":"lovelace/dashboards/create","url_path":"forge-admin-fixture","title":"Administration fixture","show_in_sidebar":True,"require_admin":True})
                        assert (await a.receive_json())["success"]
                        rid+=1;ids[id(a)]=rid
                        await a.send_json({"id":rid,"type":"lovelace/config/save","url_path":"forge-admin-fixture","config":{"views":[{"title":"Administration fixture","path":"admin-view","cards":[{"type":"markdown","content":"{# "+"long fixture "*300+" #} Restricted dashboard fixture {{ states('input_boolean.forge_test') }}"}]}]}})
                        assert (await a.receive_json())["success"]
                        admin_body={"operation":"dashboard_render","dashboard":"forge-admin-fixture","view":"admin-view","profile_id":owner_id,"width":1920,"height":1080,"quality":"detail"}
                        denied=await local.post(addr,json=tool("ha_image_read",admin_body),headers=auth);assert denied.json()["result"]["isError"]
                        await ws(u,"image_profile_set",False,profile_id=owner_id,dashboard="forge-admin-fixture",view="admin-view",mode="allow",sidebar=False,confirm=True)
                        await ws(a,"image_profile_set",False,profile_id=regular["id"],dashboard="forge-admin-fixture",view="admin-view",mode="allow",sidebar=False,confirm=True)
                        await ws(a,"image_profile_set",profile_id=owner_id,dashboard="forge-admin-fixture",view="admin-view",mode="confirm",sidebar=False,confirm=True)
                        pending=await local.post(addr,json=tool("ha_image_read",admin_body),headers=auth);outer=pending.json()["result"];assert outer["isError"],outer
                        detail=json.loads(outer["content"][0]["text"])["detail"];assert detail["status"]=="admin_approval_required",detail
                        await ws(a,"risk_decide",plan=detail["approval_id"],approve=True)
                        admin_body["capture_request_id"]=detail["capture_request_id"]
                        rendered=await local.post(addr,json=tool("ha_image_read",admin_body),headers=auth,timeout=60);outer=rendered.json()["result"];assert not outer["isError"],outer
                        meta=json.loads(outer["content"][0]["text"]);assert meta["profile"]["id"]==owner_id and meta["profile"]["is_admin"] and meta["viewport_width"]==1920 and meta["image"]["width"]>1280,meta;assert not meta.get("templates_denied") and not meta.get("templates_pending"),meta
                        output=os.environ.get("FORGE_RENDERER_ADMIN_OUTPUT")
                        if output:Path(output).write_bytes(base64.b64decode(outer["content"][1]["data"]))
                        consumed=await local.post(addr,json=tool("ha_image_read",admin_body),headers=auth);assert consumed.json()["result"]["isError"]
                        await ws(a,"image_profile_set",profile_id=regular["id"],dashboard="forge-fixture",view="fixture-view",mode="allow",sidebar=False,confirm=True)
                        regular_body={"operation":"dashboard_render","dashboard":"forge-fixture","view":"fixture-view","profile_id":regular["id"],"include_sidebar":True}
                        denied=await local.post(addr,json=tool("ha_image_read",regular_body),headers=auth);assert denied.json()["result"]["isError"]
                        await ws(a,"image_profile_set",profile_id=regular["id"],dashboard="forge-fixture",view="fixture-view",mode="allow",sidebar=True,confirm=True)
                        regular_result=await local.post(addr,json=tool("ha_image_read",regular_body),headers=auth,timeout=60);outer=regular_result.json()["result"];assert not outer["isError"],outer
                        meta=json.loads(outer["content"][0]["text"]);assert meta["profile"]["id"]==regular["id"] and not meta["profile"]["is_admin"] and meta["sidebar"]
                        await ws(a,"image_profile_set",profile_id=regular["id"],dashboard="forge-fixture",view="fixture-view",mode="block",sidebar=False,confirm=True)
                        denied=await local.post(addr,json=tool("ha_image_read",regular_body),headers=auth);assert denied.json()["result"]["isError"]
                        await ws(a,"image_profile_set",profile_id=owner_id,dashboard="forge-admin-fixture",view="admin-view",mode="block",sidebar=False,confirm=True)
                        print("PASS: exact administrator profile approval and single-use capture, ordinary profile sidebar explicitly granted and revoked",flush=True)
                        # Long dashboards use real viewport scroll continuation.
                        rid=ids.get(id(a),0)+1;ids[id(a)]=rid
                        await a.send_json({"id":rid,"type":"lovelace/dashboards/create","url_path":"forge-long-fixture","title":"Long dashboard","show_in_sidebar":True,"require_admin":False})
                        assert (await a.receive_json())["success"]
                        rid+=1;ids[id(a)]=rid
                        await a.send_json({"id":rid,"type":"lovelace/config/save","url_path":"forge-long-fixture","config":{"views":[{"title":"Long view","path":"long-view","type":"panel","cards":[{"type":"vertical-stack","cards":[{"type":"markdown","content":f"## Fixture section {i}\n\nMore content"} for i in range(35)]}]}]}})
                        assert (await a.receive_json())["success"]
                        await ws(a,"image_change",category="screenshot_views",target="forge-long-fixture/long-view",enabled=True,confirm=True)
                        long_body={"operation":"dashboard_render","dashboard":"forge-long-fixture","view":"long-view","viewport":"mobile","quality":"compact"}
                        long_result=await local.post(addr,json=tool("ha_image_read",long_body),headers=auth,timeout=60);outer=long_result.json()["result"];assert not outer["isError"],outer
                        long_meta=json.loads(outer["content"][0]["text"]);long_output=os.environ.get("FORGE_RENDERER_LONG_OUTPUT")
                        if long_output:Path(long_output).write_bytes(base64.b64decode(outer["content"][1]["data"]))
                        assert long_meta["scroll_y"]==0 and long_meta["next_scroll_y"]>0,long_meta
                        long_body["scroll_y"]=long_meta["next_scroll_y"]
                        next_result=await local.post(addr,json=tool("ha_image_read",long_body),headers=auth,timeout=60);outer=next_result.json()["result"];assert not outer["isError"],outer
                        next_meta=json.loads(outer["content"][0]["text"]);assert next_meta["scroll_y"]>=long_body["scroll_y"] and next_meta["image"]["width"]<=390,next_meta
                        assert long_result.json()["result"]["content"][1]["data"]!=outer["content"][1]["data"]
                        await ws(a,"image_change",category="screenshot_views",target="forge-long-fixture/long-view",enabled=False,confirm=True)
                        print("PASS: actual long-dashboard scroll continuation, distinct viewport images and compact size",flush=True)
                        # Manual browser sessions have deliberately been retired.
                        await ws(a,"browser_start",False,target="forge-fixture/fixture-view",viewport="desktop",confirm=True)
                        await ws(a,"image_change",category="screenshot_views",target="forge-fixture/fixture-view",enabled=False,confirm=True)
                        await ws(a,"service_disconnect",name="host_extension",confirm=True)
                        print("PASS: actual HA dashboard rendered through authenticated optional extension and genuine ephemeral read-only HA user revoked",flush=True)
                    finally:
                        bridge_module.render_dashboard=original_render
                        renderer.terminate();await renderer.wait()
                        await owner_store.async_set_item("language",prior_language)
                # Automatic overview has no saved config. No dashboard state or permission is created by a read.
                image_inventory=await ws(a,"images");assert any(x["url_path"]=="default" for x in image_inventory["dashboards"])
                overview=await ws(a,"image_dashboard",dashboard="default")
                assert overview["generated"] or overview["views_available"],overview
                await ws(u,"image_change",False,category="screenshots",target="default",enabled=True,confirm=True)
                await ws(a,"image_change",False,category="screenshots",target="default",enabled=True,confirm=False)
                assert "default" in (await ws(a,"image_change",category="dashboards",target="default",enabled=True,confirm=True))["dashboards"]
                answer=await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_sources","dashboard":"default"}),headers=auth)
                assert not answer.json()["result"]["isError"],answer.text
                await ws(a,"image_change",False,category="assets",target="/local/manual.png",enabled=True,confirm=True)
                await ws(a,"image_snapshot",False,dashboard="default",data="",mime="image/png",confirm=True)
                await ws(a,"image_change",category="dashboards",target="default",enabled=False,confirm=True)
                answer=await local.post(addr,json=tool("ha_image_read",{"operation":"dashboard_sources","dashboard":"default"}),headers=auth)
                assert answer.json()["result"]["isError"]
                print("PASS: generated overview distinction, manual image upload and new path grants retired, approved source and revocation",flush=True)
                # Real native admin / MCP transport to a synthetic localhost go2rtc HTTP API.
                from aiohttp import web as fixture_web
                from PIL import Image
                import io
                gateway_requests=[];jbuf=io.BytesIO();Image.new("RGB",(80,40),(22,77,143)).save(jbuf,"JPEG");frame=jbuf.getvalue()
                async def stream_list(request):
                    gateway_requests.append("streams");return fixture_web.json_response({"fixture-camera":{"producers":[{"url":"rtsp://secret:never-display@localhost"}]},"private-camera":{}})
                async def still(request):
                    gateway_requests.append(request.query.get("src"));assert request.query.get("src")=="fixture-camera";return fixture_web.Response(body=frame,content_type="image/jpeg")
                gateway=fixture_web.Application();gateway.router.add_get("/api/streams",stream_list);gateway.router.add_get("/api/frame.jpeg",still);runner=fixture_web.AppRunner(gateway);await runner.setup();gp=port();await fixture_web.TCPSite(runner,"127.0.0.1",gp).start()
                try:
                    fields={"url":f"http://127.0.0.1:{gp}","username":"","password":"","token":"","allow_write":False,"keep_credentials":False}
                    assert (await ws(a,"service_configure",name="go2rtc",fields=fields))["stream_count"]==2
                    info=await ws(a,"images");assert info["go2rtc"]["reachable"] and len(info["go2rtc"]["streams"])==2 and "never-display" not in str(info)
                    request={"operation":"go2rtc_snapshot","stream":"fixture-camera"};before=len(gateway_requests)
                    assert (await local.post(addr,json=tool("ha_image_read",request),headers=auth)).json()["result"]["isError"] and len(gateway_requests)==before
                    await ws(u,"image_change",False,category="go2rtc_streams",target="fixture-camera",enabled=True,confirm=True)
                    assert "fixture-camera" in (await ws(a,"image_change",category="go2rtc_streams",target="fixture-camera",enabled=True,confirm=True))["go2rtc_streams"]
                    result=(await local.post(addr,json=tool("ha_image_read",request),headers=auth)).json()["result"];assert not result["isError"] and result["content"][1]["type"]=="image",result
                    assert (await local.post(addr,json=tool("ha_image_read",{**request,"stream":"private-camera"}),headers=auth)).json()["result"]["isError"]
                    await ws(a,"service_disconnect",name="go2rtc",confirm=True)
                    assert (await local.post(addr,json=tool("ha_image_read",request),headers=auth)).json()["result"]["isError"]
                    print("PASS: genuine HA admin/native MCP via a real private go2rtc HTTP fixture, exact still grants and revocation",flush=True)
                finally:await runner.cleanup()
                # Optional extension is a separate minimal log service. Verify
                # native HA config and real MCP reads across its HTTP boundary.
                log_dir=root/"host-extension-logs";log_dir.mkdir()
                (log_dir/"log.txt").write_text("info: native fixture one\nwarning: native fixture two\n")
                port_ext=port();host_key="b2"*32
                code=f"from pathlib import Path; import host_extension,uvicorn; host_extension.ROOT=Path({str(log_dir)!r}); uvicorn.run(host_extension.app,host='127.0.0.1',port={port_ext},access_log=False,log_level='error')"
                ext=await asyncio.create_subprocess_exec(sys.executable,"-c",code,env={**os.environ,"FORGE_HOST_EXTENSION_KEY":host_key,
                    "PYTHONPATH":str(ROOT/"api")+os.pathsep+str(ROOT/"host-extension")})
                try:
                    ext_url=f"http://127.0.0.1:{port_ext}"
                    for _ in range(60):
                        try:
                            if (await local.get(ext_url+"/v1/health",headers={"Authorization":"Bearer "+host_key})).status_code==200:break
                        except httpx.HTTPError:pass
                        await asyncio.sleep(.1)
                    else:raise AssertionError("Fixture host extension did not start")
                    fields={"url":ext_url,"username":"","password":"","token":host_key,"allow_write":False,"keep_credentials":False}
                    await ws(u,"service_configure",False,name="host_extension",fields=fields)
                    result=await ws(a,"service_configure",name="host_extension",fields=fields)
                    assert result["z2m_logs_available"],result
                    response=await local.post(addr,json=tool("ha_z2m_logs",{"lines":1}),headers=auth)
                    outer=response.json()["result"];assert not outer["isError"],outer
                    got=json.loads(outer["content"][0]["text"])
                    assert got["source"]=="forge-host-extension" and got["lines"]==["warning: native fixture two"],got
                    response=await local.post(addr,json=tool("ha_z2m_logs",{"lines":1,"cursor":got["next_cursor"]}),headers=auth)
                    outer=response.json()["result"];assert not outer["isError"],outer
                    assert json.loads(outer["content"][0]["text"])["lines"]==["info: native fixture one"]
                    inventory=await ws(a,"services");assert inventory["zigbee2mqtt"]["source"]=="host_extension" and host_key not in json.dumps(inventory)
                    await ws(a,"service_disconnect",name="host_extension",confirm=True)
                    print("PASS: native HA reads optional host Z2M logs over actual authenticated HTTP with source-bound paging",flush=True)
                finally:
                    if ext.returncode is None:ext.terminate()
                    await ext.wait()
                # Actual local_calendar and automation blueprint route: no
                # mock service dispatch, calendar contains test data only.
                flow=(await h.post("/api/config/config_entries/flow",json={"handler":"local_calendar"},headers=headers)).json()
                assert flow["step_id"]=="user",flow
                calendar_entry=(await h.post("/api/config/config_entries/flow/"+flow["flow_id"],json={"calendar_name":"Forge Fixture Calendar","import":"create_empty"},headers=headers)).json()
                assert calendar_entry["type"]=="create_entry",calendar_entry
                for _ in range(25):
                    calendars=[x.entity_id for x in hass.states.async_all("calendar") if x.attributes.get("friendly_name")=="Forge Fixture Calendar"]
                    if calendars:break
                    await asyncio.sleep(.2)
                assert len(calendars)==1,calendars
                calendar=calendars[0]
                async def plan_native(domain,command,payload):
                    response=await local.post(addr,json=tool("ha_read_batch",{"requests":[{"type":"integration","domain":domain,"command":command,"payload":payload}]}),headers=auth)
                    outer=response.json()["result"];assert not outer["isError"],outer
                    item=json.loads(outer["content"][0]["text"])["results"][0];assert item["ok"],item
                    return item["result"]["result"]
                async def wait_config_entity(domain,key):
                    # HA's REST config save enqueues a non-blocking reload.
                    # Wait for the real registry identity and loaded state before
                    # hashing the next plan; do not retry an approved stale plan.
                    from homeassistant.helpers import entity_registry as er
                    platform="homeassistant" if domain=="scene" else domain
                    registry=er.async_get(hass)
                    deadline=asyncio.get_running_loop().time()+10
                    while asyncio.get_running_loop().time()<deadline:
                        ident=registry.async_get_entity_id(domain,platform,key)
                        if ident and hass.states.get(ident) is not None:
                            return ident
                        await asyncio.sleep(.05)
                    raise AssertionError(f"HA did not load fixture configuration {domain}/{key}")
                async def apply_native(domain,command,payload,oid):
                    body={"domain":domain,"command":command,"payload":payload,"confirm_write":True}
                    response=await local.post(addr,json=tool("ha_integration",body,oid),headers=auth)
                    outer=response.json()["result"]
                    if outer["isError"] and "admin_approval_required" in json.dumps(outer):
                        detail=outer.get("structuredContent") or json.loads(outer["content"][0]["text"])
                        await ws(a,"risk_decide",plan=detail["approval_id"],approve=True)
                        response=await local.post(addr,json=tool("ha_integration",body,oid),headers=auth);outer=response.json()["result"]
                    assert not outer["isError"],outer
                    response=outer.get("structuredContent") or json.loads(outer["content"][0]["text"])
                    return response.get("upstream_response",response)
                # HA's native subentry WS handlers, not a mock transport.
                from homeassistant.config_entries import ConfigSubentry
                from types import MappingProxyType
                parent=hass.config_entries.async_entries("local_calendar")[0]
                sub=ConfigSubentry(data=MappingProxyType({"password":"synthetic-private-subentry-data"}),subentry_type="fixture",title="Fixture old name",unique_id="synthetic-private-unique-id")
                sibling=ConfigSubentry(data=MappingProxyType({}),subentry_type="fixture",title="Fixture sibling",unique_id=None)
                hass.config_entries.async_add_subentry(parent,sub);hass.config_entries.async_add_subentry(parent,sibling)
                sublist=await plan_native("config_subentries","@subentries",{"entry_id":parent.entry_id,"limit":1})
                assert sublist["total"]==2 and len(sublist["items"])==1 and "synthetic-private" not in json.dumps(sublist),sublist
                args={"entry_id":parent.entry_id,"subentry_id":sub.subentry_id,"title":"Fixture new name"}
                subplan=await plan_native("config_subentries","@subentry_plan",args)
                assert subplan["before"]["title"]=="Fixture old name"
                assert "synthetic-private" not in json.dumps(subplan)
                denied=await local.post(addr,json=tool("ha_integration",{"domain":"config_subentries","command":"@subentry_apply","payload":{**args,"plan_hash":"0"*64},"confirm_write":True},"subentry-stale"),headers=auth)
                assert denied.json()["result"]["isError"] and parent.subentries[sub.subentry_id].title=="Fixture old name",denied.json()
                renamed=await apply_native("config_subentries","@subentry_apply",{**args,"plan_hash":subplan["plan_hash"]},"subentry-rename")
                assert renamed["verified"] and parent.subentries[sub.subentry_id].title=="Fixture new name" and parent.subentries[sibling.subentry_id].title=="Fixture sibling",renamed
                assert parent.subentries[sub.subentry_id].data["password"]=="synthetic-private-subentry-data"
                hass.config_entries.async_remove_subentry(parent,sub.subentry_id);hass.config_entries.async_remove_subentry(parent,sibling.subentry_id)
                print("PASS: actual HA Config Subentry bounded metadata, revision-bound title change, stale plan denied, data and sibling preserved",flush=True)
                # Container/Core updates remain owned by the installation; no
                # invented Supervisor. Thread test uses only dummy local datasets.
                sys_updates=await plan_native("system_updates","@system_updates",{})
                assert not sys_updates["supported"] and not sys_updates["updates"],sys_updates
                assert "thread" in hass.config.components,sorted(hass.config.components)
                from homeassistant.components.thread import dataset_store
                for idx,label in [(1,b"Fixture A"),(2,b"Fixture B")]:
                    # No live radio; generated private fixture Thread TLV.
                    packet=bytes([2,8])+bytes([idx])*8+bytes([14,8])+bytes([idx])*8+bytes([3,len(label)])+label+bytes([5,16])+bytes([idx])*16
                    await dataset_store.async_add_dataset(hass,"fixture",packet.hex())
                datasets=(await plan_native("radio_network","@radio_status",{"radio":"thread"}))["datasets"]
                assert len(datasets)==2 and all("tlv" not in x and "network_key" not in x for x in datasets),datasets
                selected=next(x for x in datasets if not x["preferred"])
                arg={"radio":"thread","action":"set_preferred","dataset_id":selected["dataset_id"]}
                proposal=await plan_native("radio_network","@radio_plan",arg)
                applied=await apply_native("radio_network","@radio_apply",{**arg,"plan_hash":proposal["plan_hash"]},"native-thread-preference")
                assert applied["verified"],applied
                assert any(x["dataset_id"]==selected["dataset_id"] and x["preferred"] for x in (await plan_native("radio_network","@radio_status",{"radio":"thread"}))["datasets"])
                print("PASS: native HA Thread dataset preference confirmed; no dataset keys exposed; Container system updates correctly unavailable",flush=True)
                # The actual HA check_config, disk write, security policy and
                # subsequent readback exercise the narrow module rename, not
                # generic configuration.yaml file_patch.
                module_args={"old_url":"/hacsfiles/fixture-module/old.js","new_url":"/local/community/fixture-module/new.js"}
                before_config=(conf/"configuration.yaml").read_text()
                listing=await plan_native("frontend_modules","@modules",{})
                assert listing["modules"]==[{"url":module_args["old_url"],"installed":False}],listing
                module_plan=await plan_native("frontend_modules","@module_plan",module_args)
                result=await apply_native("frontend_modules","@module_apply",{**module_args,"plan_hash":module_plan["plan_hash"],"confirm_third_party_code":True},"native-frontend-module-migration")
                assert result["verified"] and result["restart_required"],result
                assert (conf/"configuration.yaml").read_text()==before_config.replace(module_args["old_url"],module_args["new_url"])
                assert (await plan_native("frontend_modules","@modules",{}))["modules"]==[{"url":module_args["new_url"],"installed":True}]
                print("PASS: native HA check_config, explicit local approval, backed-up frontend module URL migration and readback; no restart",flush=True)
                locations=await plan_native("yaml_files","@file_locations",{})
                assert {row.get("directory") or row["file"] for row in locations["locations"]}=={"packages","fixture_themes","dashboards/forge.yaml"},locations
                yaml_dashboard={"action":"update","path":"dashboards/forge.yaml","yaml":"views:\n  - title: Forge YAML updated\n    cards:\n      - type: button\n        entity: input_boolean.forge_test\n        tap_action:\n          action: toggle\n"}
                proposal=await plan_native("yaml_files","@file_plan",yaml_dashboard)
                result=await apply_native("yaml_files","@file_apply",{**yaml_dashboard,"plan_hash":proposal["plan_hash"]},"native-yaml-dashboard-update")
                assert result["verified"] and "Forge YAML updated" in (conf/yaml_dashboard["path"]).read_text(),result
                rid=ids.get(id(a),0)+1;ids[id(a)]=rid;await a.send_json({"id":rid,"type":"lovelace/config","url_path":"forge-yaml","force":True})
                live=await a.receive_json();assert live["success"] and live["result"]["views"][0]["title"]=="Forge YAML updated",live
                print("PASS: configured YAML dashboard edited, validated and read back through real HA Lovelace",flush=True)
                yaml_args={"action":"create","path":"packages/forge_fixture.yaml","yaml":"script:\n  forge_package_test:\n    sequence:\n      - action: input_boolean.turn_on\n        target:\n          entity_id: input_boolean.forge_test\n"}
                proposal=await plan_native("yaml_files","@file_plan",yaml_args)
                result=await apply_native("yaml_files","@file_apply",{**yaml_args,"plan_hash":proposal["plan_hash"]},"native-package-create")
                assert result["verified"] and (conf/yaml_args["path"]).read_text()==yaml_args["yaml"],result
                yaml_args={"action":"delete","path":"packages/forge_fixture.yaml"}
                proposal=await plan_native("yaml_files","@file_plan",yaml_args)
                result=await apply_native("yaml_files","@file_apply",{**yaml_args,"plan_hash":proposal["plan_hash"]},"native-package-delete")
                assert result["verified"] and not (conf/yaml_args["path"]).exists(),result
                print("PASS: native HA validates included package file create and confirmed deletion",flush=True)
                theme_args={"action":"create","path":"fixture_themes/forge_fixture.yaml","yaml":"forge_fixture:\n  primary-color: '#287ca1'\n"}
                proposal=await plan_native("yaml_files","@file_plan",theme_args)
                result=await apply_native("yaml_files","@file_apply",{**theme_args,"plan_hash":proposal["plan_hash"]},"native-theme-file-create")
                assert result["verified"],result
                theme_args.update(action="update",yaml="forge_fixture:\n  primary-color: '#217897'\n")
                proposal=await plan_native("yaml_files","@file_plan",theme_args)
                result=await apply_native("yaml_files","@file_apply",{**theme_args,"plan_hash":proposal["plan_hash"]},"native-theme-file-update")
                assert result["verified"],result
                args={"action":"reload"};proposal=await plan_native("frontend_themes","@theme_plan",args)
                result=await apply_native("frontend_themes","@theme_apply",{**args,"plan_hash":proposal["plan_hash"]},"native-theme-reload")
                assert "forge_fixture" in result["themes"]["names"],result
                for index,names in enumerate([{"name":"forge_fixture"},{"name":"default","name_dark":"none"}]):
                    args={"action":"set_default",**names};proposal=await plan_native("frontend_themes","@theme_plan",args)
                    result=await apply_native("frontend_themes","@theme_apply",{**args,"plan_hash":proposal["plan_hash"]},"native-theme-default-"+str(index))
                    assert result["verified"],result
                print("PASS: actual HA theme file create/update/reload and backend default readback",flush=True)
                event={"summary":"Forge isolated appointment","start":"2027-01-03T10:00:00+00:00","end":"2027-01-03T11:00:00+00:00"}
                from homeassistant.helpers import device_registry as dr,entity_registry as er
                from homeassistant.setup import async_setup_component
                fixture_entry=hass.config_entries.async_entries("local_calendar")[0]
                device=dr.async_get(hass).async_get_or_create(config_entry_id=fixture_entry.entry_id,identifiers={("local_calendar","forge-detail-fixture")},name="Forge Detail Fixture")
                reg=er.async_get(hass)
                for index in range(2):
                    reg.async_get_or_create("sensor","local_calendar","forge-detail-"+str(index),suggested_object_id="forge_detail_"+str(index),config_entry=fixture_entry,device_id=device.id)
                assert await async_setup_component(hass,"search",{})
                assert await async_setup_component(hass,"device_automation",{})
                detail_body={"type":"devices","mode":"detail","device_id":device.id,"include":["entities","related","automation_options"],"limit":1}
                async def device_detail(body):
                    res=(await local.post(addr,json=tool("ha_read_batch",{"requests":[body]}),headers=auth)).json()["result"]
                    assert not res["isError"],res
                    result=json.loads(res["content"][0]["text"])["results"][0];assert result["ok"],result
                    return result["result"]
                info=await device_detail(detail_body)
                assert info["device"]["id"]==device.id and info["sections"]["entities"]["count"]==2 and info["sections"]["entities"]["next_offset"]==1,info
                again=await device_detail({**detail_body,"section_offsets":{"entities":1}})
                assert info["sections"]["entities"]["items"]!=again["sections"]["entities"]["items"] and again["sections"]["entities"]["next_offset"] is None,again
                assert "related" in info["sections"] and all(k in info["sections"] for k in ("trigger","condition","action")),info
                print("PASS: actual HA device registry, associated entities, related search, automation options and independent section paging",flush=True)
                # Exercise official HA configuration CRUD (not direct YAML
                # editing), including the exact run target and safe readback.
                for domain,cfg in (
                    ("automation",{"alias":"Forge Native Automation","triggers":[{"trigger":"event","event_type":"forge_native_test_event"}],"actions":[{"action":"input_boolean.turn_off","target":{"entity_id":"input_boolean.forge_test"}}]}),
                    ("script",{"alias":"Forge Native Script","sequence":[{"action":"input_boolean.turn_on","target":{"entity_id":"input_boolean.forge_test"}}]}),
                    ("scene",{"name":"Forge Native Scene","entities":{"input_boolean.forge_test":"off"}}),
                ):
                    key="forge_native_"+domain
                    args={"action":"create","config_key":key,"config":cfg}
                    proposal=await plan_native(domain,"@config_plan",args)
                    assert proposal["apply_payload"]=={**args,"plan_hash":proposal["plan_hash"]},proposal
                    assert proposal["compact_apply_payload"]=={"plan_hash":proposal["plan_hash"]},proposal
                    answer=await apply_native(domain,"@config_apply",proposal["compact_apply_payload"],"native-config-create-"+domain)
                    assert answer["verified"],answer
                    await wait_config_entity(domain,key)
                    args={"action":"update","config_key":key,"config":{**cfg,("name" if domain=="scene" else "alias"):"Forge updated "+domain}}
                    proposal=await plan_native(domain,"@config_plan",args)
                    assert proposal["apply_payload"]=={**args,"plan_hash":proposal["plan_hash"]},proposal
                    answer=await apply_native(domain,"@config_apply",proposal["compact_apply_payload"] if domain!="scene" else proposal["apply_payload"],"native-config-update-"+domain)
                    assert answer["verified"],answer
                    assert answer["object_backup_id"],answer
                    history=await plan_native("forge_config_history","@config_history",{"config_domain":domain,"config_key":key})
                    assert history["items"][0]["backup_id"]==answer["object_backup_id"],history
                    original=await plan_native("forge_config_history","@config_backup",{"config_domain":domain,"config_key":key,"backup_id":answer["object_backup_id"]})
                    current=await plan_native(domain,"@config_get",{"config_key":key})
                    args={"config_domain":domain,"config_key":key,"backup_id":answer["object_backup_id"],"expected_hash":current["config_hash"]}
                    proposal=await plan_native("forge_config_history","@config_restore_plan",args)
                    answer=await apply_native("forge_config_history","@config_restore_apply",{**args,"plan_hash":proposal["plan_hash"]},"native-config-restore-"+domain)
                    assert answer["verified"],answer
                    current=await plan_native(domain,"@config_get",{"config_key":key})
                    assert current["config_hash"]==original["hash"],current
                    args={"action":"run","config_key":key}
                    proposal=await plan_native(domain,"@config_plan",args)
                    assert "compact_apply_payload" not in proposal,proposal
                    rejected=await local.post(addr,json=tool("ha_integration",{"domain":domain,"command":"@config_apply","confirm_write":True,"payload":{"plan_hash":proposal["plan_hash"]}},"native-config-short-run-"+domain),headers=auth)
                    assert rejected.json()["result"]["isError"],rejected.text
                    answer=await apply_native(domain,"@config_apply",proposal["apply_payload"],"native-config-run-"+domain)
                    assert answer["status"]=="accepted",answer
                    for _ in range(20):
                        if hass.states.get("input_boolean.forge_test").state==("on" if domain=="script" else "off"):break
                        await asyncio.sleep(.1)
                    assert hass.states.get("input_boolean.forge_test").state==("on" if domain=="script" else "off")
                    if domain=="automation":
                        hass.states.async_set("input_boolean.forge_test","on")
                        event_args={"event_type":"forge_native_test_event","data":{"fixture":True}}
                        proposal=await plan_native("event_bus","@custom_event_plan",event_args)
                        answer=await apply_native("event_bus","@custom_event_apply",{**event_args,"plan_hash":proposal["plan_hash"]},"custom-event-fixture")
                        assert answer["status"]=="accepted",answer
                        for _ in range(20):
                            if hass.states.get("input_boolean.forge_test").state=="off":break
                            await asyncio.sleep(.1)
                        assert hass.states.get("input_boolean.forge_test").state=="off"
                    args={"action":"delete","config_key":key}
                    proposal=await plan_native(domain,"@config_plan",args)
                    assert "compact_apply_payload" not in proposal,proposal
                    rejected=await local.post(addr,json=tool("ha_integration",{"domain":domain,"command":"@config_apply","confirm_write":True,"payload":{"plan_hash":proposal["plan_hash"]}},"native-config-short-delete-"+domain),headers=auth)
                    assert rejected.json()["result"]["isError"],rejected.text
                    assert await plan_native(domain,"@config_get",{"config_key":key})
                    answer=await apply_native(domain,"@config_apply",proposal["apply_payload"],"native-config-delete-"+domain)
                    assert answer["verified"],answer
                print("PASS: native HA automation, script and scene create/update/individual restore/run/delete",flush=True)
                # An existing locally maintained dynamic-service script must
                # not be completely frozen. Only existing condition text can
                # change, with exact critical-policy approval, never its acts.
                protected_key="forge_protected_condition_test"
                protected_cfg={"alias":"Protected condition fixture","sequence":[{"condition":"template","value_template":"{{ false }}"},{"action":"{{ 'input_boolean.turn_on' }}","target":{"entity_id":"input_boolean.forge_test"}}]}
                endpoint="/api/config/script/config/"+protected_key
                assert (await h.post(endpoint,json=protected_cfg,headers=headers)).status_code==200
                protected_entity=await wait_config_entity("script",protected_key)
                protected_current=(await h.get(endpoint,headers=headers)).json()
                assert protected_current["sequence"][0]["value_template"]=="{{ false }}",protected_current
                renamed={**protected_current,"alias":"Renamed protected fixture","description":"Ordinary metadata update"}
                rename_args={"action":"update","config_key":protected_key,"config":renamed}
                proposal=await plan_native("script","@config_plan",rename_args)
                assert proposal["entity_id"]==protected_entity,proposal
                await ws(a,"risk_set",group="destructive",mode="block")
                response=await local.post(addr,json=tool("ha_integration",{"domain":"script","command":"@config_apply","confirm_write":True,"payload":{**rename_args,"plan_hash":proposal["plan_hash"]}},"ordinary-protected-rename"),headers=auth)
                assert not response.json()["result"]["isError"],response.text
                await ws(a,"risk_set",group="destructive",mode="confirm")
                protected_current=(await h.get(endpoint,headers=headers)).json()
                assert protected_current==renamed,protected_current
                desired=json.loads(json.dumps(protected_current));desired["sequence"][0]["value_template"]="{{ is_state('input_boolean.forge_test','off') and false }}"
                args={"action":"update","config_key":protected_key,"config":desired}
                async def rejected_plan(value):
                    response=await local.post(addr,json=tool("ha_read_batch",{"requests":[{"type":"integration","domain":"script","command":"@config_plan","payload":value}]}),headers=auth)
                    outer=response.json()["result"];item=json.loads(outer["content"][0]["text"])["results"][0]
                    assert not item["ok"] and item["status_code"]==403,item
                await rejected_plan(args)
                args["review_protected_conditions"]=True
                bad=json.loads(json.dumps(args));bad["config"]["sequence"][1]["target"]["entity_id"]="input_boolean.forge_group_a"
                await rejected_plan(bad)
                bad=json.loads(json.dumps(args));bad["config"]["sequence"].append({"action":"input_boolean.turn_off"})
                await rejected_plan(bad)
                proposal=await plan_native("script","@config_plan",args)
                assert proposal["protected_condition_changes"]==[{"path":"/sequence/0/value_template","before":"{{ false }}","after":desired["sequence"][0]["value_template"]}],proposal
                protected_before=hass.states.get("input_boolean.forge_test").state
                assert "compact_apply_payload" not in proposal,proposal
                rejected=await local.post(addr,json=tool("ha_integration",{"domain":"script","command":"@config_apply","confirm_write":True,"payload":{"plan_hash":proposal["plan_hash"]}},"native-config-short-protected-review"),headers=auth)
                assert rejected.json()["result"]["isError"],rejected.text
                assert (await h.get(endpoint,headers=headers)).json()==protected_current
                answer=await apply_native("script","@config_apply",proposal["apply_payload"],"review-protected-condition-fixture")
                assert answer["verified"],answer
                assert (await h.get(endpoint,headers=headers)).json()==desired
                assert hass.states.get("input_boolean.forge_test").state==protected_before
                assert (await h.delete(endpoint,headers=headers)).status_code==200
                print("PASS: existing protected script condition-only review through actual MCP, critical policy and HA readback; added actions/targets refused and no script execution",flush=True)
                # Generic bounded notification branch extension with proven
                # finite recipients: ordinary even under destructive=block.
                notify_key="forge_notification_condition_fixture"
                notify_endpoint="/api/config/script/config/"+notify_key
                before_notify={"alias":"Notification condition fixture","sequence":[{"if":[{"condition":"template","value_template":"{{ reminder_tag == 'other' }}"}],"then":[{"repeat":{"for_each":"{{ recipients }}","sequence":[{"variables":{"destination":"{{ repeat.item }}"}},{"repeat":{"sequence":[{"action":"{{ destination }}","data":{"message":"Fixture only"}},{"wait_for_trigger":[{"trigger":"event","event_type":"fixture_received"}],"timeout":{"seconds":1},"continue_on_timeout":True}],"until":[{"condition":"template","value_template":"{{ wait.completed or repeat.index >= 4 or old_answered }}"}]}}]}}],"else":[{"repeat":{"for_each":"{{ recipients }}","sequence":[{"action":"{{ repeat.item }}","data":{"message":"Fixture only"}}]}}]}]}
                assert (await h.post(notify_endpoint,json=before_notify,headers=headers)).status_code==200
                notification_entity=await wait_config_entity("script",notify_key)
                actual_notify=(await h.get(notify_endpoint,headers=headers)).json()
                desired_notify=json.loads(json.dumps(actual_notify));guard="(reminder_tag == 'daily' and recipients == ['notify.fixture'])"
                desired_notify["sequence"][0]["if"][0]["value_template"]="{{ reminder_tag == 'other' or "+guard+" }}"
                desired_notify["sequence"][0]["then"][0]["repeat"]["sequence"][1]["repeat"]["until"][0]["value_template"]="{{ wait.completed or repeat.index >= 4 or ("+guard+" and daily_answered) or (not "+guard+" and old_answered) }}"
                notify_args={"action":"update","config_key":notify_key,"config":desired_notify,"review_protected_conditions":True}
                proposal=await plan_native("script","@config_plan",notify_args)
                assert proposal["ordinary_notification_conditions"] is True and proposal["entity_id"]==notification_entity,proposal
                await ws(a,"risk_set",group="destructive",mode="block")
                body={"domain":"script","command":"@config_apply","payload":{**notify_args,"plan_hash":proposal["plan_hash"]},"confirm_write":True}
                preflight=await local.post(addr,json=tool("ha_write_preflight",{"action":"integration","payload":body}),headers=auth)
                dry=preflight.json()["result"];assert not dry["isError"] and dry["structuredContent"]["requires_local_confirmation"] is False and dry["structuredContent"]["requires_approval"] is False and dry["structuredContent"]["executed"] is False,dry
                response=await local.post(addr,json=tool("ha_integration",body,"ordinary-notification-conditions"),headers=auth)
                outer=response.json()["result"];assert not outer["isError"],outer
                assert (await h.get(notify_endpoint,headers=headers)).json()==desired_notify
                # Unproven dynamic service: no automatic approval even though
                # only its existing condition was edited.
                unsafe=json.loads(json.dumps(desired_notify));unsafe["sequence"][0]["if"][0]["value_template"]="{{ true }}"
                unsafe_args={**notify_args,"config":unsafe}
                proposal=await plan_native("script","@config_plan",unsafe_args);assert proposal["ordinary_notification_conditions"] is False
                body["payload"]={**unsafe_args,"plan_hash":proposal["plan_hash"]}
                response=await local.post(addr,json=tool("ha_integration",body,"unknown-notification-conditions"),headers=auth)
                outer=response.json()["result"];assert outer["isError"] and "critical_blocked" in json.dumps(outer),outer
                assert (await h.get(notify_endpoint,headers=headers)).json()==desired_notify
                await ws(a,"risk_set",group="destructive",mode="confirm")
                assert (await h.delete(notify_endpoint,headers=headers)).status_code==200
                print("PASS: exact ordinary notification-condition edit through real MCP without approval, unknown condition still blocked by policy",flush=True)


                async def flow_call(body,oid):
                    response=await local.post(addr,json=tool("ha_config_flow",body,oid),headers=auth)
                    outer=response.json()["result"]
                    if outer["isError"] and "admin_approval_required" in json.dumps(outer):
                        detail=outer.get("structuredContent") or json.loads(outer["content"][0]["text"])
                        await ws(a,"risk_decide",plan=detail["approval_id"],approve=True)
                        response=await local.post(addr,json=tool("ha_config_flow",body,oid),headers=auth)
                        outer=response.json()["result"]
                    assert not outer["isError"],outer
                    raw=json.loads(outer["content"][0]["text"]);return raw.get("upstream_response",raw)
                body={"integration_domain":"group","flow_kind":"create","operation":"start"}
                menu=await flow_call(body,"group-start-fixture");assert menu["type"]=="menu",menu
                body={**body,"operation":"submit","payload":{"flow_id":menu["flow_id"],"user_input":{"next_step_id":"sensor"}}}
                form=await flow_call(body,"group-select-fixture");assert form["type"]=="form",form
                body["payload"]={"flow_id":form["flow_id"],"user_input":{"name":"Forge Fixture Group","entities":["input_number.forge_group_a","input_number.forge_group_b"],"type":"mean","hide_members":False}}
                created=await flow_call(body,"group-create-fixture");assert created["type"]=="create_entry",created
                group_entry=hass.config_entries.async_entries("group")[0]
                body={"integration_domain":"group","operation":"execute","flow_kind":"options","item_id":group_entry.entry_id,
                      "changes":{"entities":["input_number.forge_group_a"],"type":"mean","hide_members":False}}
                updated=await flow_call(body,"group-update-fixture");assert updated.get("verified") or updated.get("status") in ("ok","changed","success"),updated
                assert group_entry.options.get("entities")==["input_number.forge_group_a"]
                group_inventory=await local.post(addr,json=tool("ha_config_flow_read",{"operation":"list","integration_domain":"group"}),headers=auth)
                outer=group_inventory.json()["result"];assert not outer["isError"],outer
                raw=json.loads(outer["content"][0]["text"]);raw=raw.get("upstream_response",raw)
                row=raw["integrations"][0]["existing_entries"][0]
                body={"integration_domain":"group","operation":"disable","item_id":group_entry.entry_id,"expected_hash":row["entry_hash"]}
                answer=await flow_call(body,"group-disable-fixture")
                assert answer["verified"] and answer["entry"]["disabled_by"]=="user",answer
                group_inventory=await local.post(addr,json=tool("ha_config_flow_read",{"operation":"list","integration_domain":"group"}),headers=auth)
                outer=group_inventory.json()["result"];assert not outer["isError"],outer
                raw=json.loads(outer["content"][0]["text"]);raw=raw.get("upstream_response",raw);row=raw["integrations"][0]["existing_entries"][0]
                answer=await flow_call({**body,"operation":"enable","expected_hash":row["entry_hash"]},"group-enable-fixture")
                assert answer["verified"] and answer["entry"]["disabled_by"] is None,answer
                group_inventory=await local.post(addr,json=tool("ha_config_flow_read",{"operation":"list","integration_domain":"group"}),headers=auth)
                outer=group_inventory.json()["result"];assert not outer["isError"],outer
                raw=json.loads(outer["content"][0]["text"]);raw=raw.get("upstream_response",raw);row=raw["integrations"][0]["existing_entries"][0]
                body={"integration_domain":"group","operation":"delete","item_id":group_entry.entry_id,"expected_hash":row["entry_hash"],"confirm_delete":True}
                answer=await flow_call(body,"group-delete-fixture")
                assert not hass.config_entries.async_entries("group"),answer
                print("PASS: real modern HA group create, options update, reversible disable/enable and confirmed delete using existing config-flow tools",flush=True)

                # Every built-in storage helper lifecycle, through the public
                # MCP tools and real HA collections, not a mock success response.
                async def lifecycle_call(name,body,oid=None,expected_error=False):
                    response=await local.post(addr,json=tool(name,body,oid),headers=auth)
                    outer=response.json()["result"]
                    if not expected_error and outer["isError"] and "admin_approval_required" in json.dumps(outer):
                        detail=outer.get("structuredContent") or json.loads(outer["content"][0]["text"])
                        await ws(a,"risk_decide",plan=detail["approval_id"],approve=True)
                        response=await local.post(addr,json=tool(name,body,oid),headers=auth)
                        outer=response.json()["result"]
                    assert outer["isError"] is expected_error,(name,body,outer)
                    raw=outer.get("structuredContent") or json.loads(outer["content"][0]["text"])
                    return raw.get("upstream_response",raw) if isinstance(raw,dict) else raw
                for domain,fields in [
                    ("input_boolean",{"initial":False}),("input_number",{"min":0,"max":100,"initial":10}),
                    ("input_select",{"options":["First","Second"],"initial":"First"}),
                    ("input_text",{"initial":"fixture"}),("input_datetime",{"has_date":True,"has_time":False}),
                    ("input_button",{}),("counter",{"initial":2,"step":1}),("timer",{}),
                    ("zone",{"latitude":0.0,"longitude":0.0,"radius":100.0,"passive":True}),
                ]:
                    body={"helper_type":"native","domain":domain}
                    label="Forge Lifecycle "+domain
                    created=await lifecycle_call("ha_helper",{**body,"operation":"create","changes":{"name":label,**fields}},"helper-create-"+domain)
                    assert created["verified"],created
                    key=created["item_id"];entity=created["entity_id"]
                    for _ in range(100):
                        if hass.states.get(entity) is not None:break
                        await asyncio.sleep(.05)
                    assert hass.states.get(entity) is not None,(domain,entity)
                    got=await lifecycle_call("ha_helper_read",{**body,"operation":"get","item_id":key})
                    assert got["config"]["name"]==label
                    found=await lifecycle_call("ha_helper_read",{**body,"operation":"search","q":label})
                    assert any(x.get("id")==key for x in found["matches"]),found
                    patch={**body,"operation":"patch","item_id":key,"expected_hash":got["hash"],"changes":{"name":label+" updated"}}
                    await lifecycle_call("ha_helper",{**patch,"expected_hash":"0"*64},"helper-stale-"+domain,True)
                    assert (await lifecycle_call("ha_helper_read",{**body,"operation":"get","item_id":key}))["hash"]==got["hash"]
                    changed=await lifecycle_call("ha_helper",patch,"helper-update-"+domain)
                    assert changed["verified"] and changed["after"]["name"]==label+" updated",changed
                    readback=await lifecycle_call("ha_helper_read",{**body,"operation":"get","item_id":key})
                    assert readback["hash"]==changed["new_hash"]
                    delete={**body,"operation":"delete","item_id":key,"expected_hash":readback["hash"],"confirm_delete":True}
                    await lifecycle_call("ha_helper",{**delete,"confirm_delete":False},"helper-unconfirmed-"+domain,True)
                    removed=await lifecycle_call("ha_helper",delete,"helper-delete-"+domain)
                    assert removed["verified"],removed
                    await lifecycle_call("ha_helper_read",{**body,"operation":"get","item_id":key},expected_error=True)
                    for _ in range(100):
                        if hass.states.get(entity) is None:break
                        await asyncio.sleep(.05)
                    assert hass.states.get(entity) is None,(domain,entity)
                    print("PASS: real HA helper create/get/search/patch/delete plus stale and unconfirmed rejection: "+domain,flush=True)
                # Exercise the remaining public MCP facades on this isolated
                # HA instance, including actual CRUD where that facade permits it.
                search=await lifecycle_call("ha_state_search",{"q":"forge_test","limit":10})
                assert "sensor.forge_test" in json.dumps(search),search
                for tool_name,body in (
                    ("ha_registry_read",{"operation":"list","kind":"area"}),
                    ("ha_repairs_read",{"operation":"list"}),
                    ("ha_system_config_read",{"operation":"capabilities","component":"recorder"}),
                    ("ha_nodered_read",{"operation":"capabilities"}),
                ):
                    assert await lifecycle_call(tool_name,body) is not None,tool_name
                for tool_name,body in (
                    ("ha_system_config",{"operation":"capabilities","component":"recorder"}),
                    ("ha_nodered",{"operation":"capabilities"}),
                    ("ha_entity_migration",{"operation":"capabilities"}),
                ):
                    assert await lifecycle_call(tool_name,body,"fixture-direct-"+tool_name) is not None,tool_name
                # Native label/floor/category administrative facades.
                for kind in ("label","floor","category"):
                    payload={"name":"Forge CRUD "+kind}
                    if kind=="category":payload["scope"]="automation"
                    created=await lifecycle_call("ha_registry",{"operation":"create","kind":kind,"payload":payload},"crud-create-"+kind)
                    assert created["verified"],created
                    ident=created[kind][kind+"_id"]
                    update={**payload,"name":payload["name"]+" edited",kind+"_id":ident}
                    revised=await lifecycle_call("ha_registry",{"operation":"update","kind":kind,"payload":update},"crud-update-"+kind)
                    assert revised["verified"] and revised[kind]["name"]==update["name"],revised
                    listed=await lifecycle_call("ha_registry_read",{"operation":"list","kind":kind,"payload":{"scope":"automation"} if kind=="category" else {}})
                    assert update["name"] in json.dumps(listed),listed
                    action={"action":"delete","kind":kind,"id":ident}
                    if kind=="category":action["scope"]="automation"
                    proposal=await plan_native("registry_admin","@registry_plan",action)
                    assert (await apply_native("registry_admin","@registry_apply",{**action,"plan_hash":proposal["plan_hash"]},"crud-delete-"+kind))["verified"]
                    listed=await lifecycle_call("ha_registry_read",{"operation":"list","kind":kind,"payload":{"scope":"automation"} if kind=="category" else {}})
                    assert ident not in json.dumps(listed),listed
                # Only fixture entities, not the live installation.
                created=await lifecycle_call("ha_helper",{"helper_type":"native","domain":"input_boolean","operation":"create","changes":{"name":"Forge migration old","initial":False}},"crud-migration-helper")
                old=created["entity_id"];new="input_boolean.forge_migration_new";key=created["item_id"]
                for _ in range(100):
                    if hass.states.get(old) is not None:break
                    await asyncio.sleep(.05)
                scan=await lifecycle_call("ha_helper_references",{"action":"scan","old_entity_id":old},"crud-helper-scan")
                assert isinstance(scan["references"],list),scan
                migration=await lifecycle_call("ha_entity_migration",{"operation":"plan","payload":{"old_entity_id":old,"new_entity_id":new}},"crud-migration-plan")
                assert migration["executable"],migration
                result=await lifecycle_call("ha_entity_migration",{"operation":"execute","payload":{"plan_hash":migration["plan_hash"]}},"crud-migration-execute")
                for _ in range(100):
                    if hass.states.get(new) is not None and hass.states.get(old) is None:break
                    await asyncio.sleep(.05)
                assert hass.states.get(new) is not None and hass.states.get(old) is None,result
                got=await lifecycle_call("ha_helper_read",{"helper_type":"native","domain":"input_boolean","operation":"get","item_id":key})
                assert (await lifecycle_call("ha_helper",{"helper_type":"native","domain":"input_boolean","operation":"delete","item_id":key,"expected_hash":got["hash"],"confirm_delete":True},"crud-migration-cleanup"))["verified"]
                # Validate and patch an actual fixture script YAML file.
                args={"action":"create","config_key":"forge_crud_yaml","config":{"alias":"Forge CRUD Before","sequence":[{"action":"input_boolean.turn_on","target":{"entity_id":"input_boolean.forge_test"}}]}}
                proposal=await plan_native("script","@config_plan",args)
                assert (await apply_native("script","@config_apply",{**args,"plan_hash":proposal["plan_hash"]},"crud-yaml-create"))["verified"]
                await wait_config_entity("script","forge_crud_yaml")
                body={"path":"scripts.yaml","old_text":"Forge CRUD Before","new_text":"Forge CRUD After","reload":"none"}
                await lifecycle_call("ha_file_patch",body,"crud-yaml-patch")
                assert "Forge CRUD After" in (conf/"scripts.yaml").read_text()
                await lifecycle_call("ha_file_patch",body,"crud-yaml-stale",True)
                args={"action":"delete","config_key":"forge_crud_yaml"}
                proposal=await plan_native("script","@config_plan",args)
                assert (await apply_native("script","@config_apply",{**args,"plan_hash":proposal["plan_hash"]},"crud-yaml-delete"))["verified"]
                assert "Forge CRUD After" not in (conf/"scripts.yaml").read_text()
                # Exercise the actual repairs read/ignore workflow with a
                # synthetic issue; never operate on an unrelated repair.
                from homeassistant.helpers import issue_registry as crud_issues
                crud_issues.async_create_issue(hass,"ha_mcp_forge","crud_fixture_issue",is_fixable=False,severity=crud_issues.IssueSeverity.WARNING,translation_key="fixture")
                rb={"domain":"ha_mcp_forge","issue_id":"crud_fixture_issue"}
                await lifecycle_call("ha_repairs_read",{"operation":"get",**rb})
                for ignored in (True,False):
                    await lifecycle_call("ha_repairs",{"operation":"ignore","ignore":ignored,**rb},"crud-repair-ignore-"+str(ignored))
                    assert (crud_issues.async_get(hass).async_get_issue("ha_mcp_forge","crud_fixture_issue").dismissed_version is not None)==ignored
                crud_issues.async_delete_issue(hass,"ha_mcp_forge","crud_fixture_issue")
                print("PASS: direct public MCP search, registry label/floor/category CRUD, migration, helper reference scan, YAML patch and repair ignore; diagnostic facades",flush=True)
                areas=[]
                for name in ("Forge Fixture Area A","Forge Fixture Area B"):
                    args={"action":"create","kind":"area","config":{"name":name}}
                    proposal=await plan_native("registry_admin","@registry_plan",args)
                    answer=await apply_native("registry_admin","@registry_apply",{**args,"plan_hash":proposal["plan_hash"]},"area-create-"+name[-1])
                    assert answer["verified"],answer;areas.append(answer["id"])
                args={"action":"reorder","kind":"area","order":list(reversed(areas))}
                proposal=await plan_native("registry_admin","@registry_plan",args)
                answer=await apply_native("registry_admin","@registry_apply",{**args,"plan_hash":proposal["plan_hash"]},"area-reorder-fixture")
                assert answer["verified"],answer
                for index,ident in enumerate(areas):
                    args={"action":"delete","kind":"area","id":ident}
                    proposal=await plan_native("registry_admin","@registry_plan",args)
                    answer=await apply_native("registry_admin","@registry_apply",{**args,"plan_hash":proposal["plan_hash"]},"area-delete-fixture-"+str(index))
                    assert answer["verified"],answer
                print("PASS: actual HA area creation, order and confirmed deletion",flush=True)
                # One exact combined local decision for independently planned
                # native deletions, with no silent stale same-file plans.
                batch_children=[]
                for domain,config in [
                    ("script",{"alias":"Forge Batch Script","sequence":[{"action":"input_boolean.turn_on","target":{"entity_id":"input_boolean.forge_test"}}]}),
                    ("scene",{"name":"Forge Batch Scene","entities":{"input_boolean.forge_test":"off"}}),
                ]:
                    key="forge_batch_"+domain
                    args={"action":"create","config_key":key,"config":config}
                    plan=await plan_native(domain,"@config_plan",args)
                    assert (await apply_native(domain,"@config_apply",{**args,"plan_hash":plan["plan_hash"]},"batch-test-create-"+domain))["verified"]
                    await wait_config_entity(domain,key)
                    args={"action":"delete","config_key":key}
                    plan=await plan_native(domain,"@config_plan",args)
                    batch_children.append({"action":"integration","payload":{"domain":domain,"command":"@config_apply","confirm_write":True,"payload":{**args,"plan_hash":plan["plan_hash"]}}})
                body={"confirm_write":True,"requests":batch_children}
                duplicate={"confirm_write":True,"requests":[batch_children[0],batch_children[0]]}
                result=await local.post(addr,json=tool("ha_write_preflight",{"action":"write_batch","payload":duplicate}),headers=auth)
                assert result.json()["result"]["isError"]
                oid="batch-test-native-delete"
                response=await local.post(addr,json=tool("ha_write_batch",body,oid),headers=auth)
                approval=response.json()["result"];assert approval["isError"],approval
                data=approval.get("structuredContent") or json.loads(approval["content"][0]["text"])
                assert data["status"]=="admin_approval_required" and len(data["changes"])==2 and all(x.get("object_name") for x in data["changes"]),data
                await ws(a,"risk_decide",plan=data["approval_id"],approve=True)
                outer=(await local.post(addr,json=tool("ha_write_batch",body,oid),headers=auth)).json()["result"]
                assert not outer["isError"],outer
                receipt=outer.get("structuredContent") or json.loads(outer["content"][0]["text"])
                assert receipt["upstream_response"]["confirmed"]==2 and receipt["verification"]["status"]=="confirmed",receipt
                approval_archive=await ws(a,"risk_archive",limit=20)
                assert any(x["id"]==data["approval_id"] and x["outcome"]=="confirmed" and x["decision"]=="approved" for x in approval_archive["items"]),approval_archive
                await ws(u,"risk_archive",False,limit=20)
                archive_page=await ws(a,"risk_archive_page",outcome="confirmed",limit=20)
                summary=next(x for x in archive_page["items"] if x["id"]==data["approval_id"])
                assert archive_page["total"]>=1 and summary["change_count"]==2 and summary["outcome"]=="confirmed" and all("targets" not in x for x in summary["changes"]),summary
                archive_detail=await ws(a,"risk_archive_detail",ident=data["approval_id"])
                assert archive_detail["changes"]==next(x for x in approval_archive["items"] if x["id"]==data["approval_id"])["changes"]
                assert type(await ws(a,"risk_count")) is int
                await ws(u,"risk_archive_page",False,limit=20);await ws(u,"risk_archive_detail",False,ident=data["approval_id"]);await ws(u,"risk_count",False)
                print("PASS: native archive paging, bounded summaries, exact detail, read-only badge and administrator denial",flush=True)
                # Real HA registry metadata, but only synthetic historical
                # approval ledger entries: no live statistic writes involved.
                from homeassistant.helpers import device_registry as dr,entity_registry as er
                devreg=dr.async_get(hass);entreg=er.async_get(hass)
                fixture_device=devreg.async_get_or_create(config_entry_id=fixture_entry.entry_id,identifiers={("local_calendar","forge-archive-search-fixture")},name="Fixture power strip",manufacturer="Shelly")
                child_device=devreg.async_get_or_create_child(config_entry_id=fixture_entry.entry_id,identifiers={("local_calendar","forge-archive-child-fixture")},parent_device_id=fixture_device.id,name="Socket 1")
                assert isinstance(child_device,dr.ChildDeviceEntry)
                fixture_target=entreg.async_get_or_create("sensor","local_calendar","forge-archive-shelly",suggested_object_id="fixture_archive_target",config_entry=fixture_entry,device_id=child_device.id).entity_id
                old_target="sensor.fixture_archive_old"
                def seed_archive():
                    policy=runtime.backend.app.state.critical_policy
                    for op,targets in [("native_prepend",[old_target,fixture_target]),("clear_statistics",[old_target])]:
                        body={"component":"recorder","operation":op,"payload":{"migration":{"source":old_target,"target":fixture_target}} if op=="native_prepend" else {"statistic_ids":targets}}
                        changes=[{"group":"destructive","kind":"recorder_"+op,"targets":targets,"requester":"fixture-archive-client"}]
                        result=policy.check("fixture","fixture-actor","archive-fixture-"+op,"system_config",body,changes)
                        if result["state"]=="pending":policy.decide(result["id"],True)
                        assert policy.claim("fixture","fixture-actor","archive-fixture-"+op,"system_config",body,changes),result
                        policy.record_outcome(result["id"],"confirmed")
                await hass.async_add_executor_job(seed_archive)
                shelly_page=await ws(a,"risk_archive_page",query="Shelly",limit=20)
                types={x["changes"][0]["kind"] for x in shelly_page["items"] if x["changes"]}
                assert {"recorder_native_prepend","recorder_clear_statistics"}<=types,shelly_page
                label_page=await ws(a,"risk_archive_page",query="Statistik löschen",match_labels=["recorder_clear_statistics"],limit=20)
                assert any(x["changes"][0]["kind"]=="recorder_clear_statistics" for x in label_page["items"]),label_page
                no_page=await ws(a,"risk_archive_page",query="definitely-not-a-manufacturer",limit=20);assert no_page["total"]==0,no_page
                child_page=await ws(a,"risk_archive_page",query="Socket 1",limit=20)
                assert child_page["total"]==shelly_page["total"],child_page
                parent_page=await ws(a,"risk_archive_page",query="Fixture power strip",limit=20)
                assert parent_page["total"]==shelly_page["total"],parent_page
                entreg.async_remove(fixture_target);devreg.async_remove_device(child_device.id);devreg.async_remove_device(fixture_device.id)
                print("PASS: native archive searches device manufacturer, exact verified historical source link and translated operation",flush=True)

                print("PASS: actual HA script and scene deleted with one exact combined approval, verified children and local archive",flush=True)
                definition={"title":"Fixture reusable query","inputs":{"which":"entity_id"},"steps":[
                    {"id":"current","type":"state","params":{"entity_id":{"$input":"which"},"fields":["entity_id","state"]}},
                    {"id":"turn_off","type":"prepare_write","params":{"action":"service","payload":{"domain":"input_boolean","service":"turn_off","target":{"entity_id":{"$input":"which"}}}},
                     "when":{"step":"current","field":"state","op":"eq","value":"on"}}],"outputs":["current"]}
                args={"action":"create","name":"fixture-query","definition":definition}
                plan=await plan_native("forge_workflows","@workflow_plan",args)
                result=await apply_native("forge_workflows","@workflow_apply",{**args,"plan_hash":plan["plan_hash"]},"workflow-create-fixture")
                assert result["verified"],result
                args={"name":"fixture-query","inputs":{"which":"input_boolean.forge_test"}}
                await lifecycle_call("ha_service",{"domain":"input_boolean","service":"turn_on","target":{"entity_id":"input_boolean.forge_test"}},"workflow-fixture-on")
                preview=await plan_native("forge_workflows","@workflow_run",args)
                assert not preview["writes_executed"] and hass.states.get("input_boolean.forge_test").state=="on",preview
                applied=await lifecycle_call("ha_write_batch",preview["prepared_write_batch"],"workflow-fixture-batch")
                assert applied["confirmed"]==1 and hass.states.get("input_boolean.forge_test").state=="off",applied
                saved=await plan_native("forge_workflows","@workflow_get",{"name":"fixture-query"})
                args={"action":"delete","name":"fixture-query","expected_hash":saved["hash"]}
                plan=await plan_native("forge_workflows","@workflow_plan",args)
                deleted=await apply_native("forge_workflows","@workflow_apply",{**args,"plan_hash":plan["plan_hash"]},"workflow-delete-fixture")
                assert deleted["verified"],deleted
                print("PASS: saved declarative workflow through actual native read/plan/write, conditional preview no mutation, confirmed existing batch, deletion policy",flush=True)


                path="www/forge-fixture.txt"
                args={"action":"create","path":path,"content":"Fixture A"}
                proposal=await plan_native("forge_files","@asset_plan",args)
                answer=await apply_native("forge_files","@asset_apply",{**args,"plan_hash":proposal["plan_hash"]},"asset-create-fixture")
                assert answer["verified"],answer
                initial=answer["asset"]["sha256"]
                args={"action":"update","path":path,"expected_hash":initial,"content":"Fixture B"}
                proposal=await plan_native("forge_files","@asset_plan",args)
                answer=await apply_native("forge_files","@asset_apply",{**args,"plan_hash":proposal["plan_hash"]},"asset-update-fixture")
                assert answer["verified"] and answer["backup"],answer
                backup_id=answer["backup"]
                args={"action":"delete","path":path,"expected_hash":answer["asset"]["sha256"]}
                proposal=await plan_native("forge_files","@asset_plan",args)
                assert (await apply_native("forge_files","@asset_apply",{**args,"plan_hash":proposal["plan_hash"]},"asset-delete-fixture"))["verified"]
                args={"action":"restore","path":path,"expected_hash":None,"backup_id":backup_id}
                proposal=await plan_native("forge_files","@asset_plan",args)
                answer=await apply_native("forge_files","@asset_apply",{**args,"plan_hash":proposal["plan_hash"]},"asset-restore-fixture")
                assert answer["verified"] and answer["asset"]["sha256"]==initial,answer
                asset=await plan_native("forge_files","@asset_get",{"path":path,"content":True})
                assert asset["content"]=="Fixture A",asset
                args={"action":"delete","path":path,"expected_hash":initial}
                proposal=await plan_native("forge_files","@asset_plan",args)
                assert (await apply_native("forge_files","@asset_apply",{**args,"plan_hash":proposal["plan_hash"]},"asset-final-cleanup"))["verified"]
                print("PASS: native MCP web asset create, update, gated delete, restore and readback",flush=True)

                dash_path="forge-restore-fixture"
                original_dash={"views":[{"title":"Original Fixture","path":"fixture","cards":[]}]}
                updated_dash={"views":[{"title":"Changed Fixture","path":"fixture","cards":[]}]}
                created=await lifecycle_call("ha_dashboard_manage",{"operation":"create","url_path":dash_path,"title":"Forge Restore Fixture","config":original_dash,"require_admin":True},"dashboard-history-create")
                assert created["verified"],created
                updated=await lifecycle_call("ha_dashboard_patch",{"mode":"full","url_path":dash_path,"old_config":original_dash,"new_config":updated_dash,"expected_dashboard_hash":created["hash"]},"dashboard-history-update")
                history=await plan_native("forge_config_history","@config_history",{"config_domain":"dashboard","config_key":dash_path})
                assert history["items"],history
                args={"config_domain":"dashboard","config_key":dash_path,"backup_id":history["items"][0]["backup_id"],"expected_hash":updated["new_hash"]}
                proposal=await plan_native("forge_config_history","@config_restore_plan",args)
                answer=await apply_native("forge_config_history","@config_restore_apply",{**args,"plan_hash":proposal["plan_hash"]},"dashboard-history-restore")
                assert answer["verified"],answer
                deleted=await lifecycle_call("ha_dashboard_manage",{"operation":"delete","url_path":dash_path,"expected_hash":created["hash"],"confirm_delete":True},"dashboard-history-delete")
                assert deleted["verified"],deleted
                history=await plan_native("forge_config_history","@config_history",{"config_domain":"dashboard","config_key":dash_path})
                args={"config_domain":"dashboard","config_key":dash_path,"backup_id":history["items"][0]["backup_id"],"expected_hash":None}
                proposal=await plan_native("forge_config_history","@config_restore_plan",args)
                assert proposal["recreate"] and proposal["metadata"]["require_admin"],proposal
                answer=await apply_native("forge_config_history","@config_restore_apply",{**args,"plan_hash":proposal["plan_hash"]},"dashboard-history-recreate")
                assert answer["verified"],answer
                await lifecycle_call("ha_dashboard_manage",{"operation":"delete","url_path":dash_path,"expected_hash":created["hash"],"confirm_delete":True},"dashboard-history-final-cleanup")
                print("PASS: actual dashboard individual content rollback and deleted dashboard recreation with original admin flag",flush=True)

                # Local fixture speech engines: consume real binary audio frames
                # and return a generated silent WAV; no external provider or
                # production microphone/intent/speaker is contacted.
                import io,wave
                from homeassistant.components import stt,tts
                from homeassistant.components.stt.const import DATA_COMPONENT as STT_COMPONENT
                from homeassistant.components.tts.const import DATA_COMPONENT as TTS_COMPONENT
                from homeassistant.setup import async_setup_component
                from homeassistant.components.demo.stt import DemoProviderEntity
                class FixtureSTT(DemoProviderEntity):
                    _attr_name="Forge Fixture STT"
                    @property
                    def supported_channels(self):return [stt.AudioChannels.CHANNEL_MONO]
                    async def async_process_audio_stream(self,metadata,stream):
                        received=b"".join([chunk async for chunk in stream])
                        assert received
                        return stt.SpeechResult("Forge fixture transcription",stt.SpeechResultState.SUCCESS)
                def silent_wav():
                    out=io.BytesIO()
                    with wave.open(out,"wb") as w:
                        w.setparams((1,2,16000,0,"NONE","not compressed"));w.writeframes(b"\0"*32000)
                    return out.getvalue()
                class FixtureTTS(tts.TextToSpeechEntity):
                    _attr_name="Forge Fixture TTS"
                    _attr_default_language="en"
                    _attr_supported_languages=["en"]
                    def get_tts_audio(self,message,language,options):
                        return "wav",silent_wav()
                assert await async_setup_component(hass,"stt",{})
                assert await async_setup_component(hass,"tts",{})
                stt_entity=FixtureSTT();tts_entity=FixtureTTS()
                await hass.data[STT_COMPONENT].async_add_entities([stt_entity])
                await hass.data[TTS_COMPONENT].async_add_entities([tts_entity])
                await hass.async_block_till_done()
                speech_pipelines=await plan_native("assist_pipeline","@assist_list",{})
                speech_args={"action":"create","base_pipeline_id":speech_pipelines["preferred_pipeline"],"changes":{"name":"Forge Speech Fixture","stt_engine":stt_entity.entity_id,"stt_language":"en","tts_engine":tts_entity.entity_id,"tts_language":"en"}}
                proposal=await plan_native("assist_pipeline","@assist_plan",speech_args)
                answer=await apply_native("assist_pipeline","@assist_apply",{**speech_args,"plan_hash":proposal["plan_hash"]},"speech-fixture-create")
                assert answer["verified"],answer
                speech_id=answer["pipeline_id"]
                result=(await local.post(addr,json=tool("ha_assist_audio",{"operation":"transcribe","pipeline_id":speech_id,"audio_base64":base64.b64encode(silent_wav()).decode()}),headers=auth)).json()["result"]
                assert not result["isError"] and json.loads(result["content"][0]["text"])["text"]=="Forge fixture transcription",result
                result=(await local.post(addr,json=tool("ha_assist_audio",{"operation":"synthesize","pipeline_id":speech_id,"text":"Forge fixture only"}),headers=auth)).json()["result"]
                assert not result["isError"] and result["content"][1]["type"]=="audio",result
                assert base64.b64decode(result["content"][1]["data"]),result
                assert "token" not in result["content"][0]["text"]
                # Actual debug entries from the just-completed isolated speech runs.
                runs=await plan_native("forge_diagnostics","@assist_runs",{"pipeline_id":speech_id})
                assert runs["status"]=="ok" and runs["total"]>=2,runs
                debug=await plan_native("forge_diagnostics","@assist_run",{"pipeline_id":speech_id,"run_id":runs["items"][0]["pipeline_run_id"]})
                assert debug["status"]=="ok" and debug["total"]>0 and debug["transcripts_included"] is False,debug
                assert "Forge fixture only" not in json.dumps(debug) and "Forge fixture transcription" not in json.dumps(debug)
                devices=await plan_native("forge_diagnostics","@assist_devices",{})
                assert devices["status"]=="ok",devices
                for diag in ("@cloud_status","@bluetooth_scanners"):
                    absent=await plan_native("forge_diagnostics",diag,{})
                    assert absent["status"]=="not_loaded",absent
                print("PASS: actual Assist debug runs, paged event metadata without transcript; unconfigured diagnostics")
                speech_args={"action":"delete","pipeline_id":speech_id}
                proposal=await plan_native("assist_pipeline","@assist_plan",speech_args)
                assert (await apply_native("assist_pipeline","@assist_apply",{**speech_args,"plan_hash":proposal["plan_hash"]},"speech-fixture-delete"))["verified"]
                print("PASS: actual HA Assist STT binary framing and native TTS audio MCP block with local fixture engines",flush=True)

                inventory=await plan_native("assist_pipeline","@assist_list",{})
                preferred=inventory["preferred_pipeline"]
                args={"action":"create","base_pipeline_id":preferred,"changes":{"name":"Forge Fixture Assist"}}
                proposal=await plan_native("assist_pipeline","@assist_plan",args)
                answer=await apply_native("assist_pipeline","@assist_apply",{**args,"plan_hash":proposal["plan_hash"]},"assist-create-fixture")
                assert answer["verified"],answer;pipeline_id=answer["pipeline_id"]
                args={"action":"update","pipeline_id":pipeline_id,"changes":{"name":"Forge Updated Assist"}}
                proposal=await plan_native("assist_pipeline","@assist_plan",args)
                assert (await apply_native("assist_pipeline","@assist_apply",{**args,"plan_hash":proposal["plan_hash"]},"assist-update-fixture"))["verified"]
                for index,pid in enumerate([pipeline_id,preferred]):
                    args={"action":"set_preferred","pipeline_id":pid};proposal=await plan_native("assist_pipeline","@assist_plan",args)
                    assert (await apply_native("assist_pipeline","@assist_apply",{**args,"plan_hash":proposal["plan_hash"]},"assist-default-fixture-"+str(index)))["verified"]
                args={"action":"process","pipeline_id":pipeline_id,"text":"What time is it?"}
                proposal=await plan_native("assist_pipeline","@assist_plan",args)
                answer=await apply_native("assist_pipeline","@assist_apply",{**args,"plan_hash":proposal["plan_hash"]},"assist-process-fixture")
                assert answer["status"]=="accepted" and "response" in answer["result"],answer
                args={"action":"delete","pipeline_id":pipeline_id};proposal=await plan_native("assist_pipeline","@assist_plan",args)
                assert (await apply_native("assist_pipeline","@assist_apply",{**args,"plan_hash":proposal["plan_hash"]},"assist-delete-fixture"))["verified"]
                print("PASS: native HA Assist pipeline create, update, preference, process and delete",flush=True)


                args={"action":"create","entity_id":calendar,"event":event}
                plan=await plan_native("calendar","@event_plan",args)
                result=await apply_native("calendar","@event_apply",{**args,"plan_hash":plan["plan_hash"]},"calendar-create-fixture")
                assert result["verified"] and result["uid"],result
                args={"action":"update","entity_id":calendar,"uid":result["uid"],"window_start":"2027-01-03T00:00:00+00:00","window_end":"2027-01-04T00:00:00+00:00","event":{"summary":"Forge revised appointment"}}
                plan=await plan_native("calendar","@event_plan",args)
                assert (await apply_native("calendar","@event_apply",{**args,"plan_hash":plan["plan_hash"]},"calendar-update-fixture"))["verified"]
                args.pop("event");args["action"]="delete"
                plan=await plan_native("calendar","@event_plan",args)
                assert (await apply_native("calendar","@event_apply",{**args,"plan_hash":plan["plan_hash"]},"calendar-delete-fixture"))["verified"]
                args={"action":"create","domain":"automation","path":"forge/fixture.yaml","yaml":"blueprint:\n  name: Forge Fixture\n  domain: automation\n  input:\n    target_entity:\n      name: Target\n      selector:\n        entity: {}\ntriggers:\n  - trigger: event\n    event_type: forge_blueprint_fixture\nactions:\n  - action: input_boolean.turn_on\n    target:\n      entity_id: !input target_entity\n"}
                plan=await plan_native("blueprint","@blueprint_plan",args)
                result=await apply_native("blueprint","@blueprint_apply",{**args,"plan_hash":plan["plan_hash"]},"blueprint-create-fixture")
                assert result["verified"],result
                rendered=await plan_native("blueprint","@blueprint_render",{"domain":"automation","path":"forge/fixture.yaml","input":{"target_entity":"input_boolean.forge_test"}})
                assert rendered["config"]["actions"][0]["target"]["entity_id"]=="input_boolean.forge_test",rendered
                instance={"action":"create","config_key":"forge_blueprint_instance","config":{"alias":"Forge Blueprint Instance","use_blueprint":{"path":"forge/fixture.yaml","input":{"target_entity":"input_boolean.forge_test"}}}}
                proposal=await plan_native("automation","@config_plan",instance)
                created=await apply_native("automation","@config_apply",{**instance,"plan_hash":proposal["plan_hash"]},"fixture-blueprint-instance-create")
                assert created["verified"],created
                instance={"action":"delete","config_key":"forge_blueprint_instance"};proposal=await plan_native("automation","@config_plan",instance)
                assert (await apply_native("automation","@config_apply",{**instance,"plan_hash":proposal["plan_hash"]},"fixture-blueprint-instance-delete"))["verified"]
                print("PASS: actual HA blueprint substitution and native automation instance create/delete",flush=True)
                args.pop("yaml");args["action"]="delete"
                plan=await plan_native("blueprint","@blueprint_plan",args)
                assert (await apply_native("blueprint","@blueprint_apply",{**args,"plan_hash":plan["plan_hash"]},"blueprint-delete-fixture"))["verified"]
                # Configure the isolated HA backup manager with its local agent.
                async def raw_ws(action,**kw):
                    i=ids.get(id(a),0)+1;ids[id(a)]=i;await a.send_json({"id":i,"type":action,**kw})
                    r=await a.receive_json();assert r["id"]==i and r["success"],r
                    return r.get("result")
                assert (await plan_native("recorder_admin","@recorder_info",{}))["recording"]
                installed=await plan_native("forge_inventory","@installed_packages",{})
                assert any(x["domain"]=="ha_mcp_forge" and x["loaded"] is True for x in installed["custom_integrations"]),installed
                activity=await plan_native("recorder_admin","@recorded_activity",{"minutes":5,"limit":10})
                assert isinstance(activity["rows"],list) and activity["database_bytes"]>0,activity
                print("PASS: native file/loaded integration inventory and bounded actual Recorder activity",flush=True)
                # Real HA resource registration and one exact shared approval for removal.
                first=await raw_ws("lovelace/resources/create",url="/local/forge-fixture-unreferenced-a.js",res_type="module")
                second=await raw_ws("lovelace/resources/create",url="/local/forge-fixture-unreferenced-b.js",res_type="module")
                chosen=[first["id"],second["id"]]
                before_resources=await raw_ws("lovelace/resources/list")
                response=await local.post(addr,json=tool("ha_integration",{"domain":"lovelace","command":"@critical_prepare","payload":{"action":"delete_many","resource_ids":chosen},"confirm_write":False},"resource-batch-prepare-fixture"),headers=auth)
                outer=response.json()["result"];assert not outer["isError"],outer
                value=outer.get("structuredContent") or json.loads(outer["content"][0]["text"]);proposal=value.get("upstream_response",value)
                assert proposal["ha_mutated"] is False and len(proposal["plan"]["preview"]["resources"])==2,proposal
                if proposal.get("admin_approval_required"):
                    await ws(a,"risk_decide",plan=hashlib.sha256(proposal["plan_id"].encode()).hexdigest(),approve=True)
                removed=await apply_native("lovelace","@critical_execute",{"plan_id":proposal["plan_id"]},"resource-batch-execute-fixture")
                assert removed["verified"] and len(removed["completed"])==2,removed
                after_resources=await raw_ws("lovelace/resources/list")
                assert {r["id"]:r for r in after_resources}=={r["id"]:r for r in before_resources if r["id"] not in chosen}
                print("PASS: actual HA two resource removals after one revision-bound admin approval; other resources preserved",flush=True)
                for index,action in enumerate(["pause","resume"]):
                    args={"action":action};proposal=await plan_native("recorder_admin","@recorder_plan",args)
                    result=await apply_native("recorder_admin","@recorder_apply",{**args,"plan_hash":proposal["plan_hash"]},"recorder-toggle-fixture-"+str(index))
                    assert result["verified"] and result["enabled"]==(action=="resume"),result
                args={"logger":"forge_fixture.logger","level":"debug"};proposal=await plan_native("logger_admin","@logger_plan",args)
                result=await apply_native("logger_admin","@logger_apply",{**args,"plan_hash":proposal["plan_hash"]},"logger-fixture")
                assert result["status"]=="accepted" and logging.getLogger("forge_fixture.logger").level==logging.DEBUG
                from datetime import datetime,timezone,timedelta
                sample_start=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)-timedelta(hours=4)
                stat_id="forge_fixture:energy"
                await raw_ws("recorder/import_statistics",metadata={"statistic_id":stat_id,"source":"forge_fixture","name":"Fixture Energy","has_sum":True,"mean_type":0,"unit_class":"energy","unit_of_measurement":"kWh"},stats=[{"start":(sample_start+timedelta(hours=i)).isoformat(),"sum":float(i*10),"state":float(i*10)} for i in range(3)])
                for _ in range(50):
                    stats=await raw_ws("recorder/statistics_during_period",statistic_ids=[stat_id],start_time=sample_start.isoformat(),end_time=(sample_start+timedelta(hours=3)).isoformat(),period="hour",types=["sum","state"])
                    if len(stats.get(stat_id,[]))==3:break
                    await asyncio.sleep(.2)
                assert len(stats.get(stat_id,[]))==3,stats
                # Exercise Energy preferences on actual HA using only the
                # imported, synthetic kWh statistics. Verify create/edit/remove
                # and the stale hash refusal through the public MCP facade.
                from homeassistant.setup import async_setup_component
                assert await async_setup_component(hass,"energy",{})
                await raw_ws("energy/save_prefs",energy_sources=[],device_consumption=[])
                pref_base={"component":"energy","operation":"get"}
                pref=await lifecycle_call("ha_system_config_read",pref_base)
                original= pref["preferences"]["device_consumption"]
                assert original==[],original
                for index,desired in enumerate([
                    [{"stat_consumption":stat_id,"name":"Forge Fixture Energy"}],
                    [{"stat_consumption":stat_id,"name":"Forge Revised Energy"}],
                    original,
                ]):
                    body={"component":"energy","operation":"patch","expected_hash":pref["hash"],"changes":{"device_consumption":desired}}
                    await lifecycle_call("ha_system_config", {**body,"expected_hash":"0"*64},"crud-energy-stale-"+str(index),True)
                    answer=await lifecycle_call("ha_system_config",body,"crud-energy-"+str(index))
                    assert answer["verified"],answer
                    pref=await lifecycle_call("ha_system_config_read",pref_base)
                    assert pref["preferences"]["device_consumption"]==desired,pref
                print("PASS: actual HA Energy preference create, read, update, delete and rejected stale hashes",flush=True)
                agents=(await raw_ws("backup/agents/info"))["agents"]
                local_agents=[v["agent_id"] for v in agents if "local" in v["agent_id"]]
                assert len(local_agents)==1,agents
                await raw_ws("backup/config/update",automatic_backups_configured=True,schedule={"recurrence":"never"},create_backup={"agent_ids":local_agents,"include_database":True,"include_all_addons":False,"include_folders":[],"name":"Forge fixture backup"})
                # HA Core can enumerate an atomic storage temp file just before
                # its writer renames it (HA Core #144963). Only in this isolated
                # fixture, allow one fresh attempt after a proven terminal failure.
                # Never skip the backup, retry an uncertain dispatch or hide other errors.
                from securetar import AddFileError
                def is_storage_temp_race(error):
                    if not isinstance(error, AddFileError) or not isinstance(error.__cause__, FileNotFoundError):
                        return False
                    path=Path(error.path)
                    return (path.parent==conf/".storage" and re.fullmatch(r"tmp[a-z0-9_]{8}", path.name) is not None
                            and error.__cause__.filename==str(path) and not path.exists())
                class BackupErrors(logging.Handler):
                    def __init__(self):
                        super().__init__(logging.ERROR);self.errors=[]
                    def emit(self,record):
                        self.errors.append(record.exc_info[1] if record.exc_info else None)
                async def create_fixture_backup(operation_id):
                    before=await raw_ws("backup/info")
                    assert before["state"]=="idle" and before["agent_errors"]=={},before
                    previous={row["backup_id"] for row in before["backups"]}
                    logger=logging.getLogger("homeassistant.components.backup")
                    capture=BackupErrors();logger.addHandler(capture)
                    try:
                        for attempt in range(2):
                            capture.errors.clear()
                            await hass.async_block_till_done()
                            args={"action":"create"};plan=await plan_native("backup","@backup_plan",args)
                            result=await apply_native("backup","@backup_apply",{**args,"plan_hash":plan["plan_hash"]},operation_id+("-retry" if attempt else ""))
                            assert result["status"]=="accepted",result
                            for _ in range(150):
                                data=await raw_ws("backup/info")
                                current={row["backup_id"] for row in data["backups"]}
                                added=[row for row in data["backups"] if row["backup_id"] not in previous]
                                event=data.get("last_action_event") or {}
                                if data["state"]=="idle" and added:
                                    assert previous<=current and len(added)==1 and data["agent_errors"]=={},data
                                    assert added[0]["name"]=="Forge fixture backup" and added[0]["database_included"] and event.get("state")=="completed",data
                                    assert not capture.errors,capture.errors
                                    return added[0]
                                if data["state"]=="idle" and event.get("state")=="failed":
                                    # Log callback can run just after manager returns to idle.
                                    await asyncio.sleep(.2)
                                    if (attempt==0 and current==previous and data["agent_errors"]=={}
                                            and capture.errors and all(is_storage_temp_race(err) for err in capture.errors)):
                                        print("RETRY: isolated HA storage temporary file vanished during backup; confirmed failed, no new archive",flush=True)
                                        await asyncio.sleep(1)
                                        break
                                    raise AssertionError(data)
                                await asyncio.sleep(.2)
                            else:
                                raise AssertionError(f"Unverified backup, not retrying: {data}")
                        raise AssertionError("Backup did not complete")
                    finally:
                        logger.removeHandler(capture)
                first_backup=await create_fixture_backup("backup-create-fixture")
                restore=await plan_native("backup","@restore_plan",{"backup_id":first_backup["backup_id"]})
                assert restore["backup"]["backup_id"]==first_backup["backup_id"] and not restore["restore_execution_available"],restore
                original_backup=first_backup["backup_id"]
                await create_fixture_backup("backup-second-fixture")
                args={"action":"delete","backup_id":original_backup}
                plan=await plan_native("backup","@backup_plan",args)
                answer=await apply_native("backup","@backup_apply",{**args,"plan_hash":plan["plan_hash"]},"backup-delete-fixture")
                assert answer["verified"],answer
                print("PASS: actual HA native backup creation and confirmed deletion; another backup retained",flush=True)
                # Create a separate newer recovery backup for database-only restore.
                retained=(await raw_ws("backup/info"))["backups"][0]
                assert retained["database_included"],retained
                recovery=[await create_fixture_backup("backup-recovery-fixture")]
                sum_args={"action":"adjust_sum","statistic_id":stat_id,"start_time":(sample_start+timedelta(hours=1)).isoformat(),"adjustment":5.0,"unit":"kWh","backup_id":recovery[0]["backup_id"]}
                proposal=await plan_native("recorder_admin","@recorder_plan",sum_args)
                corrected=await apply_native("recorder_admin","@recorder_apply",{**sum_args,"plan_hash":proposal["plan_hash"]},"recorder-adjust-fixture")
                assert corrected["sample_verified"],corrected
                stats=await raw_ws("recorder/statistics_during_period",statistic_ids=[stat_id],start_time=sample_start.isoformat(),end_time=(sample_start+timedelta(hours=3)).isoformat(),period="hour",types=["sum","state"])
                assert [row["sum"] for row in stats[stat_id]]==[0,15,25] and [row["state"] for row in stats[stat_id]]==[0,10,20],stats
                print("PASS: actual HA recorder pause/resume, named logger level and exact sum-only adjustment with newer backup",flush=True)
                # The actual HA restore API queues a restart. In the isolated
                # fixture only, defer process exit until all other checks finish.
                restart_dispatch=[]
                async def defer_restart(call):restart_dispatch.append(True)
                hass.services.async_register("homeassistant","restart",defer_restart)
                restore_args={"backup_id":retained["backup_id"],"agent_id":local_agents[0],"recovery_backup_id":recovery[0]["backup_id"],"restore_database":True}
                proposal=await plan_native("backup","@restore_selection_plan",restore_args)
                response=await apply_native("backup","@restore_selection_apply",{**restore_args,"plan_hash":proposal["plan_hash"]},"restore-database-fixture")
                assert response["status"]=="accepted" and restart_dispatch,[response,restart_dispatch]
                instruction=json.loads((conf/".HA_RESTORE").read_text())
                assert instruction["restore_database"] and not instruction["restore_homeassistant"],instruction
                print("PASS: actual HA selected database restore dispatch and native restart instruction; will execute after fixture stops",flush=True)



                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=auth)).status_code==503
                r=await local.post(addr,json=tool("ha_integration",{"domain":"homeassistant","command":"@critical_prepare","payload":{"action":"restart"},"confirm_write":False},"native-restart-plan-test"),headers=auth)
                assert not r.json()["result"]["isError"],r.text
                pending=(await ws(a,"risk"))["pending"];assert pending and pending[0]["changes"][0]["group"]=="restart",pending
                # The aggregate notification can still refer to the prior
                # approval while the asynchronous watcher is between polls.
                # Wait for the *exact new* repair as well as the notification,
                # never treat a stale notification as proof of this request.
                from homeassistant.helpers.issue_registry import async_get as approval_issues
                ident=notify.PREFIX+pending[0]["id"]
                for _ in range(50):
                    if (notify.ID in _async_get_or_create_notifications(hass)
                        and approval_issues(hass).async_get_issue("ha_mcp_forge",ident) is not None):break
                    await asyncio.sleep(.1)
                assert notify.ID in _async_get_or_create_notifications(hass),"HA approval notification missing"
                assert approval_issues(hass).async_get_issue("ha_mcp_forge",ident) is not None, "Exact new approval repair missing"
                await ws(u,"risk_decide",False,plan=pending[0]["id"],approve=True)
                repair={"handler":"ha_mcp_forge","issue_id":ident}
                endpoint="/api/repairs/issues/fix"
                assert (await h.post(endpoint,json=repair,headers={"Authorization":"Bearer "+ut})).status_code in (401,403)
                decision=(await h.post(endpoint,json=repair,headers=headers)).json()
                assert decision["type"]=="form" and decision["step_id"]=="decision",decision
                denied=(await h.post(endpoint+"/"+decision["flow_id"],json={"decision":"deny"},headers=headers)).json()
                assert denied["type"]=="create_entry",denied
                print("PASS: native HA approval repair dialog directly denies exact request; regular user rejected",flush=True)
                assert (await ws(a,"risk"))["pending"][0]["state"]=="denied"
                for _ in range(30):
                    if notify.ID not in _async_get_or_create_notifications(hass):break
                    await asyncio.sleep(.1)
                assert notify.ID not in _async_get_or_create_notifications(hass),"HA approval notification not dismissed"
                # Actual HA event bus and notify service, with a synthetic
                # explicitly selected device (no phone or third-party service).
                from homeassistant.core import Context,EventOrigin
                admin_user=next(user for user in await hass.auth.async_get_users() if user.name=="Admin")
                regular_user=next(user for user in await hass.auth.async_get_users() if user.name=="Regular")
                original_targets=notify.mobile_targets
                async def fake_targets(hass):return {"fixture-mobile":{"id":"fixture-mobile","title":"Fixture phone","service":"mobile_app_forge_fixture","user_id":admin_user.id},"fixture-mobile-2":{"id":"fixture-mobile-2","title":"Second phone","service":"mobile_app_forge_fixture2","user_id":admin_user.id}}
                sent_notifications=[];other_notifications=[]
                async def fake_other(call):other_notifications.append(dict(call.data))
                hass.services.async_register("notify","fixture_gotify",fake_other)
                async def fake_push(call):sent_notifications.append((call.service,dict(call.data)))
                hass.services.async_register("notify","mobile_app_forge_fixture",fake_push)
                hass.services.async_register("notify","mobile_app_forge_fixture2",fake_push)
                hass.services.async_register("notify","fixture_other",fake_other)
                notify.mobile_targets=fake_targets
                try:
                    options=await ws(a,"approval_notify",selected="fixture-mobile",other_selected="service:fixture_gotify",confirm=True)
                    assert options["selected_devices"]==["fixture-mobile"] and options["other_selected_targets"]==["service:fixture_gotify"]
                    await ws(u,"approval_notify",False,selected_devices=["fixture-mobile","fixture-mobile-2"],confirm=True)
                    await ws(a,"approval_notify",False,selected_devices=["fixture-mobile","missing"],confirm=True)
                    options=await ws(a,"approval_notify",selected_devices=["fixture-mobile","fixture-mobile-2"],other_selected_targets=["service:fixture_gotify","service:fixture_other"],confirm=True)
                    assert len(options["selected_devices"])==len(options["other_selected_targets"])==2 and all(not row["id"].startswith("service:mobile_app_") for row in options["other_targets"])
                    await ws(a,"approval_notify",False,other_selected="service:notify",confirm=True)
                    r=await local.post(addr,json=tool("ha_integration",{"domain":"homeassistant","command":"@critical_prepare","payload":{"action":"restart"},"confirm_write":False},"fixture-mobile-approval-plan"),headers=auth)
                    assert not r.json()["result"]["isError"],r.text
                    for _ in range(40):
                        if len(sent_notifications)>=2 and len(other_notifications)>=2:break
                        await asyncio.sleep(.1)
                    assert len(sent_notifications)==2,"Missing push fixture notification"
                    assert len(other_notifications)==2 and all(set(x)=={"message"} for x in other_notifications),other_notifications
                    actions=sent_notifications[0][1]["data"]["actions"];assert actions[0]["action"]!=sent_notifications[1][1]["data"]["actions"][0]["action"];assert len(actions)==3 and actions[2]["uri"].endswith("tab=approvals")
                    action=actions[0]["action"]
                    pending=(await ws(a,"risk"))["pending"]
                    selected=next(x for x in pending if x["state"]=="pending")
                    hass.bus.async_fire("mobile_app_notification_action",{"action":action},EventOrigin.remote,Context(user_id=regular_user.id))
                    await asyncio.sleep(.15)
                    assert next(x for x in (await ws(a,"risk"))["pending"] if x["id"]==selected["id"])["state"]=="pending"
                    hass.bus.async_fire("mobile_app_notification_action",{"action":action},EventOrigin.remote,Context(user_id=admin_user.id))
                    for _ in range(30):
                        if next(x for x in (await ws(a,"risk"))["pending"] if x["id"]==selected["id"])["state"]=="approved":break
                        await asyncio.sleep(.1)
                    assert next(x for x in (await ws(a,"risk"))["pending"] if x["id"]==selected["id"])["state"]=="approved"
                    # A second action cannot change the approved request.
                    hass.bus.async_fire("mobile_app_notification_action",{"action":sent_notifications[1][1]["data"]["actions"][1]["action"]},EventOrigin.remote,Context(user_id=admin_user.id))
                    await asyncio.sleep(.15)
                    assert next(x for x in (await ws(a,"risk"))["pending"] if x["id"]==selected["id"])["state"]=="approved"
                    for _ in range(30):
                        if len([v for v in sent_notifications if v[1].get("message")=="clear_notification"])==2:break
                        await asyncio.sleep(.1)
                    clears=[(service,v) for service,v in sent_notifications if v.get("message")=="clear_notification"]
                    assert {service for service,v in clears}=={"mobile_app_forge_fixture","mobile_app_forge_fixture2"} and all(v["data"]["tag"]=="forge_approval_"+selected["id"] for _,v in clears)
                    await ws(a,"approval_notify",selected_devices=[],other_selected_targets=[],confirm=True)
                    print("PASS: multiple Companion devices, first valid decision wins, both exact notification tags cleared; multiple informational destinations",flush=True)
                finally:
                    notify.mobile_targets=original_targets
                    hass.services.async_remove("notify","mobile_app_forge_fixture")
                    hass.services.async_remove("notify","mobile_app_forge_fixture2")
                    hass.services.async_remove("notify","fixture_other")
                for _ in range(10):
                    stats=await ws(a,"metrics",period="minute",limit=60)
                    if stats.get("total") and stats["total"]["count"]>=4:break
                    await asyncio.sleep(.2)
                assert stats["total"]["count"]>=4 and key not in json.dumps(stats),stats
                page=await ws(a,"activity_page",limit=2);assert len(page["items"])==2 and page["next_before_id"] and page["total_matching"]>=4
                older=await ws(a,"activity_page",limit=2,before_id=page["next_before_id"]);assert all(x["id"]<page["next_before_id"] for x in older["items"])
                await ws(u,"activity_page",False,limit=2)
                detail_page=await ws(a,"activity_page",limit=50);detail_row=next(r for r in detail_page["items"] if r.get("has_request_details"))
                assert (await ws(a,"activity_request",row_id=detail_row["id"]))["request"] is not None
                await ws(u,"activity_request",False,row_id=detail_row["id"])
                # Only a local HA admin may acknowledge a synthetic uncertain
                # operation; that operation remains impossible to redispatch.
                guard=entry.runtime_data.state().write_guard
                def seed_journal():
                    _,ref=guard.reserve(state["server_id"],"service","native-journal-fixture",{})
                    guard.finish(ref,{"isError":True,"outcome_unknown":True},uncertain=True)
                    return ref
                ref=await hass.async_add_executor_job(seed_journal)
                await ws(u,"journal_snapshot",False)
                await ws(u,"journal_review",False,key=ref,confirm=True)
                await ws(a,"journal_review",False,key=ref,confirm=False)
                assert any(x["journal_id"]==ref for x in (await ws(a,"journal_snapshot"))["items"])
                assert (await ws(a,"journal_review",key=ref,confirm=True))["outcome"]=="reviewed"
                assert not any(x["journal_id"]==ref for x in (await ws(a,"journal_snapshot"))["items"])
                assert (await hass.async_add_executor_job(guard.reserve,state["server_id"],"service","native-journal-fixture",{}))[0]=="replay"

                hass.config.external_url=ORIGIN
                assert (await ws(a,"external",enabled=True))["external_enabled"]
                assert hass.states.get(external_id).state=="on"
                callback="https://another-client.example/callback"
                await ws(u,"oauth_redirects",False)
                await ws(u,"oauth_redirect_change",False,uri=callback,add=True,confirm=True)
                await ws(a,"oauth_redirect_change",False,uri=callback,add=True,confirm=False)
                assert callback in (await ws(a,"oauth_redirect_change",uri=callback,add=True,confirm=True))["redirects"]
                assert callback in (await ws(a,"oauth_redirects"))["redirects"]
                assert callback not in (await ws(a,"oauth_redirect_change",uri=callback,add=False,confirm=True))["redirects"]

                assert (await public.get("/.well-known/oauth-authorization-server"+PREFIX)).json()["issuer"]==ORIGIN+PREFIX
                resource=ORIGIN+PREFIX+"/mcp"
                assert (await public.get("/.well-known/oauth-protected-resource"+PREFIX+"/mcp")).json()["resource"]==resource
                for _ in range(100):
                    if (await ws(a,"status"))["network_status"]["chatgpt_ready"]:break
                    await asyncio.sleep(.05)
                net_status=(await ws(a,"status"))["network_status"]
                assert net_status["chatgpt_ready"] and net_status["chatgpt_checked"]>0
                await ws(u,"provider_networks",False,provider="chatgpt")
                await ws(a,"provider_networks",False,provider="unknown")
                assert len((await ws(a,"provider_networks",provider="chatgpt"))["networks"])==net_status["chatgpt_count"]
                cnet=await ws(a,"provider_networks",provider="claude")
                assert cnet["ready"] and len(cnet["networks"])==net_status["claude_count"]==2 and cnet["checked"] is None and cnet["verified_date"]
                cloud_peer={"X-Forwarded-For":"8.8.8.8"}
                claude_peer={"X-Forwarded-For":"160.79.104.1"}
                callback="https://chatgpt.com/connector_platform_oauth_redirect";verifier="v"*64
                assert (await public.post(PREFIX+"/oauth/register",json={"redirect_uris":[callback]},headers=claude_peer)).status_code==403
                assert (await public.post(PREFIX+"/oauth/register",json={"redirect_uris":[callback]},headers={"X-Forge-Verified-Peer":"8.8.8.8"})).status_code==400
                assert (await public.post(PREFIX+"/oauth/register",json={"redirect_uris":[callback,"https://claude.ai/api/mcp/auth_callback"]},headers=cloud_peer)).status_code==400
                assert (await public.post(PREFIX+"/oauth/register",json={"redirect_uris":["https://claude.ai/api/mcp/auth_callback"]},headers=cloud_peer)).status_code==403
                # Complete the second provider's flow with the browser on an unrelated IP.
                claude_callback="https://claude.ai/api/mcp/auth_callback"
                claude_reg=await public.post(PREFIX+"/oauth/register",json={"redirect_uris":[claude_callback]},headers=claude_peer)
                assert claude_reg.status_code==201,claude_reg.text
                claude_id=claude_reg.json()["client_id"]
                claude_args={"response_type":"code","client_id":claude_id,"redirect_uri":claude_callback,"code_challenge":base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),"code_challenge_method":"S256","state":"native-test","scope":"ha:read","resource":resource}
                login=await public.get(PREFIX+"/oauth/authorize",params=claude_args)
                assert login.status_code==200,login.text
                lid=re.search(r"name='login_id' value='([^']+)'",login.text)[1]
                aid=(await ws(a,"access_create",label="Fixture Claude",kind="oauth",provider="claude"))["id"]
                password=(await ws(a,"access_secret",client=aid,reveal=True))["secret"]
                login=await public.post(PREFIX+"/oauth/authorize",data={"login_id":lid,"password":password},headers={"Cookie":"mcp_login_nonce="+login.cookies["mcp_login_nonce"]})
                assert login.status_code==303,login.text
                data={"grant_type":"authorization_code","client_id":claude_id,"redirect_uri":claude_callback,"code":parse_qs(urlparse(login.headers["location"]).query)["code"][0],"code_verifier":verifier,"resource":resource}
                assert (await public.post(PREFIX+"/oauth/token",data=data,headers=cloud_peer)).status_code==403
                exchanged=await public.post(PREFIX+"/oauth/token",data=data,headers=claude_peer);assert exchanged.status_code==200,exchanged.text
                token=exchanged.json()
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers={**cloud_peer,"Authorization":"Bearer "+token["access_token"]})).status_code==401
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers={**claude_peer,"Authorization":"Bearer "+token["access_token"]})).status_code==200
                refresh={"grant_type":"refresh_token","client_id":claude_id,"refresh_token":token["refresh_token"],"resource":resource}
                assert (await public.post(PREFIX+"/oauth/token",data=refresh,headers=cloud_peer)).status_code==403
                assert (await public.post(PREFIX+"/oauth/token",data=refresh,headers=claude_peer)).status_code==200
                client=next(x for x in await ws(a,"clients") if x["network_provider"]=="claude")
                await ws(a,"client_networks",False,client=client["client"],networks=["8.8.8.0/24"],confirm=True)
                await ws(a,"revoke_client",client=client["client"],confirm=True)
                await ws(a,"remove_client",client=client["client"],confirm=True)
                print("PASS: verified provider ranges, cross-provider registration/token/refresh/MCP denied, browser login independent",flush=True)
                # Generic DCR clients need a locally approved exact callback;
                # bind to the registration peer until an admin changes ranges.
                custom_callback="http://localhost:7777/oauth/callback"
                await ws(a,"oauth_redirect_change",uri=custom_callback,add=True,confirm=True)
                first_peer={"X-Forwarded-For":"203.0.113.10"};other_peer={"X-Forwarded-For":"203.0.113.11"}
                r=await public.post(PREFIX+"/oauth/register",json={"redirect_uris":[custom_callback]},headers=first_peer)
                assert r.status_code==201,r.text
                custom_id=r.json()["client_id"]
                custom_client=next(x for x in await ws(a,"clients") if x["network_provider"]=="custom")
                assert custom_client["networks"]==["203.0.113.10/32"]
                await ws(u,"client_networks",False,client=custom_client["client"],networks=["203.0.113.0/24"],confirm=True)
                await ws(a,"client_networks",False,client=custom_client["client"],networks=["0.0.0.0/0"],confirm=True)
                custom_aid=(await ws(a,"access_create",label="Fixture custom",kind="oauth",provider="custom"))["id"]
                password=(await ws(a,"access_secret",client=custom_aid,reveal=True))["secret"]
                login=await public.get(PREFIX+"/oauth/authorize",params={**claude_args,"client_id":custom_id,"redirect_uri":custom_callback})
                lid=re.search(r"name='login_id' value='([^']+)'",login.text)[1]
                login=await public.post(PREFIX+"/oauth/authorize",data={"login_id":lid,"password":password},headers={"Cookie":"mcp_login_nonce="+login.cookies["mcp_login_nonce"]})
                assert login.status_code==303,login.text
                data={**data,"client_id":custom_id,"redirect_uri":custom_callback,"code":parse_qs(urlparse(login.headers["location"]).query)["code"][0]}
                assert (await public.post(PREFIX+"/oauth/token",data=data,headers=other_peer)).status_code==403
                assert (await ws(a,"client_networks",client=custom_client["client"],networks=["203.0.113.0/24"],confirm=True))["networks"]==["203.0.113.0/24"]
                r=await public.post(PREFIX+"/oauth/token",data=data,headers=other_peer)
                assert r.status_code==200,r.text
                access={"Authorization":"Bearer "+r.json()["access_token"]}
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers={**cloud_peer,**access})).status_code==401
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers={**other_peer,**access})).status_code==200
                await ws(a,"revoke_client",client=custom_client["client"],confirm=True)
                await ws(a,"remove_client",client=custom_client["client"],confirm=True)
                await ws(a,"oauth_redirect_change",uri=custom_callback,add=False,confirm=True)
                print("PASS: custom client exact IP binding, local admin CIDR changes, invalid ranges denied",flush=True)

                r=await public.post(PREFIX+"/oauth/register",json={"redirect_uris":[callback]},headers=cloud_peer);assert r.status_code==201,r.text
                cid=r.json()["client_id"]
                args={"response_type":"code","client_id":cid,"redirect_uri":callback,"code_challenge":base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),"code_challenge_method":"S256","state":"native-test","scope":"ha:read ha:write","resource":resource}
                for malformed in ("fixture' OR 'x'='x","é"*64,"a"*65):
                    assert (await public.get(PREFIX+"/oauth/authorize",params={**args,"client_id":malformed})).status_code==400
                    assert (await public.post(PREFIX+"/oauth/token",data={"grant_type":"refresh_token","client_id":cid,"refresh_token":malformed,"resource":resource},headers=cloud_peer)).status_code==400
                r=await public.get(PREFIX+"/oauth/authorize",params=args,headers={"Accept-Language":"de-DE"});assert r.status_code==200,r.text
                assert r.headers["content-language"]=="de" and "OAuth-Anmeldepasswort" in r.text and "img-src data:;" in r.headers["content-security-policy"]
                mascot=re.search(r"src='data:image/webp;base64,([^']+)'",r.text)
                assert mascot and base64.b64decode(mascot[1])==(ROOT/"api/forge-mascot.webp").read_bytes()
                lid=re.search(r"name='login_id' value='([^']+)'",r.text)[1];nonce=r.cookies["mcp_login_nonce"]
                chat_aid=(await ws(a,"access_create",label="Fixture ChatGPT",kind="oauth",provider="chatgpt"))["id"]
                await ws(a,"access_change",client=chat_aid,label="Fixture ChatGPT",enabled=True,read_only=False)
                password=(await ws(a,"access_secret",client=chat_aid,reveal=True))["secret"]
                for invalid in ("fixture' OR 'x'='x","é"*64):
                    denied=await public.post(PREFIX+"/oauth/authorize",data={"login_id":lid,"password":invalid},headers={"Cookie":"mcp_login_nonce="+nonce})
                    assert denied.status_code==403 and invalid not in denied.text

                r=await public.post(PREFIX+"/oauth/authorize",data={"login_id":lid,"password":password},headers={"Cookie":"mcp_login_nonce="+nonce})
                assert r.status_code==303,r.text
                code=parse_qs(urlparse(r.headers["location"]).query)["code"][0]
                r=await public.post(PREFIX+"/oauth/token",data={"grant_type":"authorization_code","client_id":cid,"redirect_uri":callback,"code":code,"code_verifier":verifier,"resource":resource},headers=cloud_peer)
                assert r.status_code==200,r.text
                external_auth={**cloud_peer,"Authorization":"Bearer "+r.json()["access_token"]}
                success=await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)
                assert success.status_code==200 and success.headers["x-content-type-options"]=="nosniff" and success.headers["x-frame-options"] in {"DENY","SAMEORIGIN"}
                assert success.headers["cache-control"]=="no-store" and "frame-ancestors 'none'" in success.headers["content-security-policy"]
                assert success.headers.get("strict-transport-security")=="max-age=31536000"
                plain=await h.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)
                assert plain.status_code==403 and "strict-transport-security" not in plain.headers
                print("PASS: native OAuth malformed input rejection, valid login preserved and public response headers",flush=True)
                await ws(a,"access_change",client=chat_aid,label="Fixture ChatGPT",enabled=False,read_only=False)
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)).status_code==401
                assert (await local.post(addr,json=INITIAL,headers=auth)).status_code==200
                await ws(a,"access_change",client=chat_aid,label="Fixture ChatGPT",enabled=True,read_only=False)
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)).status_code==200
                assert (await ws(a,"clients"))[0]["access_grants"]==1
                profile=(await ws(a,"clients"))[0]
                await ws(u,"client_profile",False,client=profile["client"],label="Fixture reader",read_only=True)
                assert (await ws(a,"client_profile",client=profile["client"],label="Fixture reader",read_only=True))["read_only"]
                assert (await ws(a,"clients"))[0]["label"]=="Fixture reader"
                assert not (await public.post(PREFIX+"/mcp",json=tool("ha_state_get",{"entity_id":"sensor.forge_test"}),headers=external_auth)).json()["result"]["isError"]
                before=hass.states.get("input_boolean.forge_test").state
                r=await public.post(PREFIX+"/mcp",json=tool("ha_service",{"domain":"input_boolean","service":"toggle","target":{"entity_id":"input_boolean.forge_test"}},"fixture-readonly-write"),headers=external_auth)
                assert r.json()["result"]["isError"] and "read-only" in r.text and hass.states.get("input_boolean.forge_test").state==before,r.text
                assert (await ws(a,"client_profile",client=profile["client"],label="Fixture scoped reader",read_only=True,entities=["sensor.forge_test"]))["entities"]==["sensor.forge_test"]
                catalogue=(await public.post(PREFIX+"/mcp",json={"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}},headers=external_auth)).json()["result"]["tools"]
                assert {x["name"] for x in catalogue}=={"ha_state_get","ha_read_batch"}
                assert not (await public.post(PREFIX+"/mcp",json=tool("ha_state_get",{"entity_id":"sensor.forge_test"}),headers=external_auth)).json()["result"]["isError"]
                for name,body in [("ha_state_get",{"entity_id":"input_boolean.forge_test"}),("ha_state_search",{"q":"forge"}),("ha_read_batch",{"requests":[{"type":"state","entity_id":"sensor.forge_test"},{"type":"state","entity_id":"input_boolean.forge_test"}]})]:
                    scoped=(await public.post(PREFIX+"/mcp",json=tool(name,body),headers=external_auth)).json()["result"];assert scoped["isError"] and "limited to exact state reads" in json.dumps(scoped)
                await ws(a,"client_profile",False,client=profile["client"],label="Fixture writer",read_only=False)
                assert not (await ws(a,"client_profile",client=profile["client"],label="Fixture writer",read_only=False,entities=[]))["read_only"]
                r=await public.post(PREFIX+"/mcp",json=tool("ha_service",{"domain":"input_boolean","service":"toggle","target":{"entity_id":"input_boolean.forge_test"}},"fixture-profile-write"),headers=external_auth)
                assert not r.json()["result"]["isError"] and hass.states.get("input_boolean.forge_test").state!=before,r.text
                print("PASS: native per-client read-only profile denied a live OAuth write, retained reads, and allowed writes after local admin change",flush=True)
                # Reproduce the original client contract through real public
                # OAuth, not only the trusted local MCP fixture. A short plan
                # from one authenticated access must never work on another.
                oauth_key="forge_oauth_compact_config"
                oauth_cfg={"alias":"Forge OAuth compact fixture","initial_state":False,"triggers":[{"trigger":"event","event_type":"forge_oauth_fixture_never_fired"}],"actions":[{"stop":"Isolated fixture"}]}
                oauth_args={"action":"create","config_key":oauth_key,"config":oauth_cfg}
                async def oauth_config_plan(args):
                    response=await public.post(PREFIX+"/mcp",json=tool("ha_read_batch",{"requests":[{"type":"integration","domain":"automation","command":"@config_plan","payload":args}]}),headers=external_auth)
                    outer=response.json()["result"];assert not outer["isError"],outer
                    item=json.loads(outer["content"][0]["text"])["results"][0];assert item["ok"],item
                    return item["result"]["result"]
                proposal=await oauth_config_plan(oauth_args)
                short=proposal["compact_apply_payload"]
                body={"domain":"automation","command":"@config_apply","confirm_write":True,"payload":short}
                wrong=await local.post(addr,json=tool("ha_integration",body,"oauth-compact-wrong-access"),headers=auth)
                assert wrong.json()["result"]["isError"],wrong.text
                await ws(a,"client_profile",client=profile["client"],label="Fixture writer",read_only=True,entities=[])
                blocked=await public.post(PREFIX+"/mcp",json=tool("ha_integration",body,"oauth-compact-read-only"),headers=external_auth)
                assert blocked.json()["result"]["isError"] and "read-only" in blocked.text,blocked.text
                await ws(a,"client_profile",client=profile["client"],label="Fixture writer",read_only=False,entities=[])
                result=await public.post(PREFIX+"/mcp",json=tool("ha_integration",body,"oauth-compact-create"),headers=external_auth)
                assert not result.json()["result"]["isError"],result.text
                oauth_entity=await wait_config_entity("automation",oauth_key)
                assert hass.states.get(oauth_entity).state=="off"
                oauth_args={"action":"update","config_key":oauth_key,"config":{**oauth_cfg,"description":"OAuth compact update"}}
                proposal=await oauth_config_plan(oauth_args)
                result=await public.post(PREFIX+"/mcp",json=tool("ha_integration",{**body,"payload":proposal["compact_apply_payload"]},"oauth-compact-update"),headers=external_auth)
                assert not result.json()["result"]["isError"],result.text
                current=await plan_native("automation","@config_get",{"config_key":oauth_key})
                assert current["config"]["description"]=="OAuth compact update"
                assert hass.states.get(oauth_entity).state=="off"
                proposal=await plan_native("automation","@config_plan",{"action":"delete","config_key":oauth_key})
                answer=await apply_native("automation","@config_apply",proposal["apply_payload"],"oauth-compact-cleanup")
                assert answer["verified"],answer
                print("PASS: real external OAuth compact automation creation/update; other access and read-only denied, no execution, confirmed cleanup",flush=True)
                locked=(await local.post(addr,json=tool("ha_service",{"domain":"switch","service":"turn_off","target":{"entity_id":external_id}},"native-fixture-exact-self-lock"),headers=auth)).json()["result"]
                assert not locked["isError"] and hass.states.get(external_id).state=="off",locked
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)).status_code==503
                denied=(await local.post(addr,json=tool("ha_service",{"domain":"switch","service":"turn_on","target":{"entity_id":external_id}},"native-fixture-no-self-unlock"),headers=auth)).json()["result"]
                assert denied["isError"] and hass.states.get(external_id).state=="off"
                assert (await direct_setting(at,"switch","turn_on",{"entity_id":external_id})).status_code==200
                assert hass.states.get(external_id).state=="on" and (await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)).status_code==200
                before_password=(await ws(a,"access_secret",client=chat_aid,reveal=True))["secret"]
                assert (await direct_setting(at,"button","press",{"entity_id":revoke_id})).status_code==200
                assert (await ws(a,"access_secret",client=chat_aid,reveal=True))["secret"]==before_password
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)).status_code==401
                assert (await local.post(addr,json=INITIAL,headers=auth)).status_code==200
                assert (await direct_setting(at,"button","press",{"entity_id":diagnostic_id("button","rotate_oauth_password")})).status_code==200
                assert (await ws(a,"access_secret",client=chat_aid,reveal=True))["secret"]!=before_password
                print("PASS: exact API self-lock only, human re-enable, local OAuth revoke without changing password, local renewal",flush=True)
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)).status_code==401
                assert (await local.post(addr,json=INITIAL,headers=auth)).status_code==200
                await ws(a,"external",enabled=False)
                assert hass.states.get(external_id).state=="off"
                assert (await local.post(addr,json=INITIAL,headers=auth)).status_code==200
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=auth)).status_code==503
                await ws(a,"access_reset",client=primary_aid,operation="rotate",confirm=True);new=(await ws(a,"access_secret",client=primary_aid,reveal=True))["secret"]
                assert new!=key and (await local.post(addr,json=INITIAL,headers=auth)).status_code==401
                assert (await local.post(addr,json=INITIAL,headers={"Authorization":"Bearer "+new})).status_code==200
                changed=await ws(a,"local_port",port=port());assert not changed["external_enabled"]
                panel_before=hass.data[frontend.DATA_PANELS]["ha-mcp-forge"]
                assert await hass.config_entries.async_reload(entry.entry_id)
                assert frontend.async_panel_exists(hass,"ha-mcp-forge") and hass.data[frontend.DATA_PANELS]["ha-mcp-forge"] is panel_before
                assert (await ws(a,"status"))["local_mcp_port"]==changed["local_mcp_port"]
                # Persisted, user-selected port remains stable even if another
                # service occupies it after restart; admin can repair locally.
                assert await hass.config_entries.async_unload(entry.entry_id)
                with socket.socket() as occupied:
                    occupied.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                    occupied.bind(("127.0.0.1",changed["local_mcp_port"]));occupied.listen()
                    assert await hass.config_entries.async_setup(entry.entry_id)
                    blocked=await ws(a,"status")
                    assert blocked["ready"] and blocked["local_mcp_port"]==changed["local_mcp_port"] and blocked["local_mcp_url"] is None,blocked
                    assert blocked["startup_error"]=="local_mcp_unavailable"
                    recovered=await ws(a,"local_port",port=port())
                    assert recovered["local_mcp_url"] and recovered["startup_error"] is None,recovered
                print("PASS: occupied saved port retains local admin and explicit repair without silent reassignment",flush=True)
                # Bulk knowledge cleanup is restricted to local administrators.
                await ws(u,"knowledge",False,operation="cleanup_preview",payload={"scope":"archive_completed"})
                plan=await ws(a,"knowledge",operation="cleanup_preview",payload={"scope":"archive_completed"})
                await ws(a,"knowledge",False,operation="cleanup_apply",payload={"scope":"archive_completed","plan_hash":plan["plan_hash"]},confirm=False)
                await ws(a,"knowledge",False,operation="cleanup_apply",payload={"scope":"archive_all","plan_hash":plan["plan_hash"]},confirm=True)
                cleaned=await ws(a,"knowledge",operation="cleanup_apply",payload={"scope":"archive_completed","plan_hash":plan["plan_hash"]},confirm=True)
                assert cleaned["verified"] and cleaned["count"]==plan["count"]
                archived=await ws(a,"knowledge",operation="cleanup_preview",payload={"scope":"purge_archived"})
                assert (await ws(a,"knowledge",operation="cleanup_apply",payload={"scope":"purge_archived","plan_hash":archived["plan_hash"]},confirm=True))["verified"]
                print("PASS: actual HA admin bulk knowledge cleanup, stale scope and non-admin denied",flush=True)
                # Reconfigure without deleting the HA entry, knowledge or policy.
                await ws(u,"identity_configure",False,server_id="fixture-new",origin="https://custom-forge.example",confirm=True)
                await ws(a,"identity_configure",False,server_id="fixture-new",origin="http://insecure.example",confirm=True)
                await ws(a,"identity_configure",False,server_id="bad id",origin="",confirm=True)
                await ws(a,"identity_configure",False,server_id="fixture-new",origin="https://custom-forge.example",confirm=False)
                assert (await ws(a,"status"))["server_id"]=="fixture-primary"
                old_key=(await ws(a,"access_secret",client=primary_aid,reveal=True))["secret"]
                old_count=(await ws(a,"knowledge",operation="status",payload={}))["total"]
                changed=await ws(a,"identity_configure",server_id="fixture-new",origin="https://custom-forge.example",confirm=True)
                assert changed["server_id"]=="fixture-new" and changed["mcp_url"]=="https://custom-forge.example"+PREFIX+"/mcp" and not changed["external_enabled"],changed
                assert (await ws(a,"knowledge",operation="status",payload={}))["total"]==old_count
                assert (await local.post(changed["local_mcp_url"],json=INITIAL,headers={"Authorization":"Bearer "+old_key})).status_code==401
                key2=(await ws(a,"access_secret",client=primary_aid,reveal=True))["secret"]
                assert key2!=old_key
                assert (await local.post(changed["local_mcp_url"],json=INITIAL,headers={"Authorization":"Bearer "+key2})).status_code==200
                assert (await h.get(PREFIX+"/connection-check",params={"nonce":"unknown"})).status_code==404
                rt=entry.runtime_data;rt.connection_probe=("fixture-nonce","fixture-proof")
                assert (await h.get(PREFIX+"/connection-check",params={"nonce":"bad"})).status_code==404
                assert (await h.get(PREFIX+"/connection-check",params={"nonce":"fixture-nonce"})).text=="fixture-proof"
                rt.connection_probe=None
                await ws(u,"identity_probe",False)
                assert (await ws(a,"external",enabled=True))["external_enabled"]
                assert (await public.get("/.well-known/oauth-authorization-server"+PREFIX)).json()["issuer"]=="https://custom-forge.example"+PREFIX
                assert (await public.post(PREFIX+"/mcp",json=INITIAL,headers=external_auth)).status_code==401
                await ws(a,"external",enabled=False)
                assert await hass.config_entries.async_reload(entry.entry_id)
                assert (await ws(a,"status"))["server_id"]=="fixture-new" and not (await ws(a,"status"))["external_enabled"]
                print("PASS: editable identity and canonical HTTPS issuer, admin-only, credentials revoked, knowledge retained, challenge scoped and restart persistence",flush=True)
                from homeassistant.helpers.issue_registry import async_get as issue_get
                repository.ref="v4.99.97"
                # Simulate a genuinely newer release asset (not source or
                # production files), then confirm old imported code cannot
                # claim it has been loaded just because disk files changed.
                replacement=root/"fixture-updated.zip"
                with zipfile.ZipFile(archive) as old,zipfile.ZipFile(replacement,"w") as new:
                    for member in old.namelist():
                        value=old.read(member)
                        if member=="manifest.json":
                            m=json.loads(value);m["version"]="4.99.97";value=json.dumps(m).encode()
                        elif member=="_backend/release.json":value=b'{"version":"4.99.97"}'
                        elif member=="panel.py":value=value.replace((ROOT/"VERSION").read_text().strip().encode(),b"4.99.97")
                        new.writestr(member,value)
                replacement.replace(archive)
                persistent_notification.async_create(hass,"Fixture new version",title="Forge",notification_id=restart_notice.NOTIFICATION_ID)
                # Core already loaded the integration in this process. A
                # follow-up install creates the actual Marketplace repair.
                await install_zip()
                assert not await restart_notice.clear_restart_notice(hass)
                assert restart_notice.NOTIFICATION_ID in _async_get_or_create_notifications(hass)
                assert await restart_notice.create_restart_issue(hass,"4.99.97")
                assert restart_notice.NOTIFICATION_ID not in _async_get_or_create_notifications(hass)
                try:
                    from homeassistant.helpers import system_state
                    native_restart=hasattr(system_state,"async_set_home_assistant_restart_required")
                except ImportError:
                    native_restart=False
                if native_restart:
                    # Use HA's actual global restart state, not our own
                    # repair or notification. A second version does not
                    # clear the latch or dispatch a restart.
                    assert system_state.async_get(hass).home_assistant_restart_required
                    assert "ha_mcp_forge" in system_state.async_get(hass).home_assistant_restart_sources
                    assert issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID) is None
                    assert not await restart_notice.create_restart_issue(hass,"4.99.96")
                    manifest=conf/"custom_components"/"ha_mcp_forge"/"manifest.json"
                    def set_native_disk_version():
                        data=json.loads(manifest.read_text());data["version"]="4.99.98"
                        manifest.write_text(json.dumps(data))
                    dispatch_before=len(restart_dispatch)
                    await hass.async_add_executor_job(set_native_disk_version)
                    assert await restart_notice.create_restart_issue(hass,"4.99.98")
                    assert system_state.async_get(hass).home_assistant_restart_required
                    assert issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID) is None
                    assert len(restart_dispatch)==dispatch_before
                    print("PASS: actual HA global restart flag, consecutive update latch; no duplicate Forge notice or restart dispatch",flush=True)
                else:
                    assert issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID) is not None
                    assert not await restart_notice.create_restart_issue(hass,"4.99.96")
                    # Actual HA's admin REST repairs flow, not a bespoke MCP action.
                    repair={"handler":"ha_mcp_forge","issue_id":restart_notice.ISSUE_ID}
                    endpoint="/api/repairs/issues/fix"
                    assert (await h.post(endpoint,json=repair,headers={"Authorization":"Bearer "+ut})).status_code in (401,403)
                    assert issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID).is_fixable
                    # Reproduce consecutive releases before restart: a backend-only
                    # update advances the installed manifest but retains the old issue.
                    manifest=conf/"custom_components"/"ha_mcp_forge"/"manifest.json"
                    def set_disk_version(version):
                        data=json.loads(manifest.read_text());data["version"]=version
                        manifest.write_text(json.dumps(data))
                    await hass.async_add_executor_job(set_disk_version,"4.99.98")
                    from homeassistant.components.backup import async_get_manager
                    dispatch_before=len(restart_dispatch)
                    manager=async_get_manager(hass);previous=manager.last_event
                    try:
                        response=await h.post(endpoint,json=repair,headers=headers)
                        initial=response.json();assert initial["type"]=="form" and initial["step_id"]=="confirm_restart",initial
                        assert len(restart_dispatch)==dispatch_before
                        path=endpoint+"/"+initial["flow_id"]
                        assert initial["description_placeholders"]["version"]=="4.99.98",initial
                        assert issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID).translation_placeholders["version"]=="4.99.98"
                        await hass.async_add_executor_job(set_disk_version,"4.99.99")
                        updated=(await h.post(path,json={},headers=headers)).json()
                        assert updated["type"]=="form" and updated["description_placeholders"]["version"]=="4.99.99",updated
                        assert len(restart_dispatch)==dispatch_before
                        manager.last_event=SimpleNamespace(manager_state="create_backup")
                        denied=(await h.post(path,json={},headers=headers)).json();assert denied.get("errors",{}).get("base")=="backup_busy",denied
                        assert len(restart_dispatch)==dispatch_before and issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID)
                        manager.last_event=previous
                        # The real native flow calls HA restart, using the existing fixture
                        # service stub to avoid stopping this test instance.
                        result=(await h.post(path,json={},headers=headers)).json();assert result["type"]=="create_entry" and len(restart_dispatch)==dispatch_before+1,(result,restart_dispatch)
                        assert issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID) is None
                    finally:
                        manager.last_event=previous
                    print("PASS: actual admin repairs button survives consecutive updates, reconfirms changed version, backup blocks it, regular user denied",flush=True)
                # The verified manual updater's marker must yield a real
                # entry in Repairs even on Core with a global restart flag.
                manual_manifest=conf/"custom_components"/"ha_mcp_forge"/"manifest.json"
                manual_marker=conf/restart_notice.MANUAL_MARKER
                def prepare_manual_marker():
                    data=json.loads(manual_manifest.read_text());data["version"]="4.99.100"
                    manual_manifest.write_text(json.dumps(data))
                    manual_marker.write_text("4.99.100\n");manual_marker.chmod(0o600)
                await hass.async_add_executor_job(prepare_manual_marker)
                dispatch_before=len(restart_dispatch)
                assert await restart_notice.create_restart_issue(hass,"4.99.100")
                repair=issue_get(hass).async_get_issue("ha_mcp_forge",restart_notice.ISSUE_ID)
                assert repair and repair.is_fixable and repair.translation_placeholders["version"]=="4.99.100"
                assert len(restart_dispatch)==dispatch_before
                await hass.async_add_executor_job(manual_marker.unlink)
                print("PASS: verified manual update marker produces standard native Repairs item, no automatic restart",flush=True)
                assert repository.pending_restart
                issues=issue_get(hass).issues
                store_domain="hacs" if hacs_fixture else "marketplace"
                assert any(domain==store_domain and "restart_required" in key for domain,key in issues),issues
                print("PASS: "+store_domain+" creates its own native restart repair after update",flush=True)
                # Removal is HA's config-entry lifecycle, not CLI/Shell.
                await ws(u,"removal_policy",False,purge=True,confirm=True)
                await ws(a,"removal_policy",False,purge=True,confirm=False)
                assert not (await ws(a,"status"))["purge_on_remove"]
                assert (await ws(a,"removal_policy",purge=True,confirm=True))["purge_on_remove"]
                root_on_disk=entry.runtime_data.root;assert root_on_disk.is_dir()
                from custom_components.ha_mcp_forge.credentials import CredentialStore
                store=CredentialStore(hass,entry.data["storage_id"]);old_creds=await store.async_load()
                assert old_creds and hass.auth.async_get_refresh_token(old_creds["refresh_id"])
                actual_runtime_refresh=hass.auth.async_get_refresh_token(old_creds.get("runtime_refresh_id",old_creds["refresh_id"]))
                system_user=actual_runtime_refresh.user
                from homeassistant.auth.const import GROUP_ID_READ_ONLY
                await hass.auth.async_update_user(system_user,group_ids=[GROUP_ID_READ_ONLY])
                for _ in range(100):
                    if not entry.runtime_data.ready:break
                    await asyncio.sleep(.05)
                assert not entry.runtime_data.ready and not entry.runtime_data.gate.enabled
                await hass.auth.async_update_user(system_user,group_ids=[GROUP_ID_ADMIN])
                print("PASS: HA system identity role revoked immediately closes Forge access without owner-token fallback",flush=True)
                entry_id=entry.entry_id
                await hass.config_entries.async_remove(entry_id)
                assert hass.config_entries.async_get_entry(entry_id) is None
                assert not root_on_disk.exists() and await store.async_load() is None
                assert not (conf/".storage"/"ha_mcp_forge_knowledge"/"knowledge.sqlite3").exists()
                assert hass.auth.async_get_refresh_token(old_creds["refresh_id"]) is None
                assert hass.auth.async_get_refresh_token(actual_runtime_refresh.id) is None
                await repository.remove_local_directory()
                await repository.async_post_uninstall()
                assert not (conf/"custom_components"/"ha_mcp_forge").exists()
                print("PASS: admin-controlled complete native data removal, credential revocation and Marketplace uninstall",flush=True)

                assert len(advertised_tools)==28 and advertised_tools<=successful_tools, sorted(advertised_tools-successful_tools)
                print(f"PASS: all {len(advertised_tools)} advertised MCP tools had a successful client-level call; {tool_counts['ok']} successes, {tool_counts['error']} rejected calls. Facade coverage is not exhaustive operation coverage.",flush=True)
                print("PASS: actual HA Core native installation, 28 real MCP tools, actual read/write, seven risk groups, admin-only approval, separate local/external control, key and port changes, reload")
    finally:await hass.async_stop(force=True)
    # Execute the real HA boot-time database restore on isolated fixture files.
    import sqlite3
    db=conf/"home-assistant_v2.db";before=(conf/"configuration.yaml").read_bytes()
    with sqlite3.connect(db) as conn:conn.execute("CREATE TABLE fixture_after_backup (value INTEGER)")
    from homeassistant.backup_restore import restore_backup
    assert restore_backup(str(conf)),"HA database restore not performed"
    with sqlite3.connect(db) as conn:assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='fixture_after_backup'").fetchall()
    assert (conf/"configuration.yaml").read_bytes()==before and not (conf/".HA_RESTORE").exists()
    print("PASS: actual HA boot-time database-only restore changed database and preserved configuration",flush=True)
with tempfile.TemporaryDirectory() as work:asyncio.run(run(Path(work)))
