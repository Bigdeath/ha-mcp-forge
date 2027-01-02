"""One admin-only websocket contract for native and Docker management."""
try:import probatio as vol
except ImportError:import voluptuous as vol
from homeassistant.components import websocket_api
from .const import DOMAIN

def register_admin(hass):
    data=hass.data.setdefault(DOMAIN,{})
    if data.get("admin_registered"):return
    def add(name,method,fields,params=(),confirm=None):
        async def command(hass,connection,msg):
            if connection.user.system_generated or not connection.user.is_active:
                connection.send_error(msg["id"],"unauthorized","Local HA administrator required")
                return
            try:
                runtime=hass.data.get(DOMAIN,{}).get("native_server_runtime")
                if runtime is None or (confirm and msg.get(confirm) is not True):raise ValueError
                result=await getattr(runtime,method)(*(msg[key] for key in params))
            except Exception as exc:
                if name=="lan_configure" and isinstance(exc,(ValueError,OSError)):
                    code="lan_invalid" if isinstance(exc,ValueError) else "lan_bind_failed"
                    connection.send_error(msg["id"],code,"Invalid private LAN settings" if code=="lan_invalid" else "LAN listener could not start")
                else:connection.send_error(msg["id"],"not_available","Forge action unavailable")
                return
            connection.send_result(msg["id"],result)
        schema={vol.Required("type"):"ha_mcp_forge/native_"+name,**fields}
        fn=websocket_api.websocket_command(schema)(websocket_api.require_admin(websocket_api.async_response(command)))
        websocket_api.async_register_command(hass,fn)
    add("status","status",{})
    add("provider_networks","provider_networks",{vol.Required("provider"):vol.In(("chatgpt","claude"))},("provider",))
    add("sidebar_set","sidebar_set",{vol.Required("visible"):bool},("visible",))
    add("tool_contract_acknowledge","tool_contract_acknowledge",{vol.Required("notice_id"):vol.Match(r"^[a-f0-9]{64}$")},("notice_id",))
    add("metrics","metrics",{vol.Optional("period",default="minute"):vol.In(("second","minute","hour","day","week","month")),vol.Optional("limit",default=60):vol.All(int,vol.Range(min=1,max=500)),vol.Optional("include_recent",default=True):bool,vol.Optional("time_zone",default=None):vol.Any(None,vol.All(str,vol.Length(min=1,max=80)))},("period","limit","include_recent","time_zone"))
    add("clients","clients",{})
    add("accesses","accesses",{})
    add("access_create","access_create",{vol.Required("label"):vol.All(str,vol.Length(min=1,max=80)),vol.Required("kind"):vol.In(("oauth","local","lan")),vol.Required("provider"):vol.In(("chatgpt","claude","custom"))},("label","kind","provider"))
    add("access_secret","access_secret",{vol.Required("client"):vol.Match(r"^[a-f0-9]{20}$"),vol.Required("reveal"):bool},("client",),"reveal")
    add("access_change","access_change",{vol.Required("client"):vol.Match(r"^[a-f0-9]{20}$"),vol.Required("label"):str,vol.Required("enabled"):bool,vol.Required("read_only"):bool},("client","label","enabled","read_only"))
    add("access_risk","access_risk",{vol.Required("client"):vol.Match(r"^[a-f0-9]{20}$"),vol.Required("group"):vol.In(("restart","host_restart","service_restart","updates","installations","destructive","security")),vol.Required("mode"):vol.In(("inherit","allow","confirm","block"))},("client","group","mode"))
    add("access_reset","access_reset",{vol.Required("client"):vol.Match(r"^[a-f0-9]{20}$"),vol.Required("operation"):vol.In(("rotate","revoke","remove")),vol.Required("confirm"):bool},("client","operation"),"confirm")
    add("oauth_redirects","oauth_redirects",{})
    add("oauth_redirect_change","oauth_redirect_change",{vol.Required("uri"):vol.All(str,vol.Length(max=512)),vol.Required("add"):bool,vol.Required("confirm"):bool},("uri","add"),"confirm")
    add("external","external",{vol.Required("enabled"):bool},("enabled",))
    add("revoke_client","revoke_client",{vol.Required("client"):str,vol.Required("confirm"):bool},("client",),"confirm")
    add("remove_client","remove_client",{vol.Required("client"):str,vol.Required("confirm"):bool},("client",),"confirm")
    add("client_profile","client_profile",{vol.Required("client"):str,vol.Required("label"):vol.All(str,vol.Length(max=80)),vol.Required("read_only"):bool,vol.Optional("entities",default=None):vol.Any(None,vol.All([str],vol.Length(max=128)))},("client","label","read_only","entities"))
    add("client_networks","client_networks",{vol.Required("client"):str,vol.Required("networks"):vol.All([str],vol.Length(min=1,max=32)),vol.Required("confirm"):bool},("client","networks"),"confirm")
    add("oauth_password","reveal_oauth",{vol.Required("reveal"):bool},confirm="reveal")
    add("rotate_oauth","rotate_oauth",{vol.Required("confirm"):bool},confirm="confirm")
    add("local_key","reveal_local",{vol.Required("reveal"):bool},confirm="reveal")
    add("rotate_local","rotate_local",{vol.Required("confirm"):bool},confirm="confirm")
    add("lan_configure","lan_configure",{vol.Required("address"):str,vol.Required("network"):str,vol.Required("port"):vol.All(int,vol.Range(min=1024,max=65535)),vol.Required("enabled"):bool,vol.Required("confirm"):bool},("address","network","port","enabled"),"confirm")
    add("lan_key","reveal_lan",{vol.Required("reveal"):bool},confirm="reveal")
    add("rotate_lan","rotate_lan",{vol.Required("confirm"):bool},confirm="confirm")
    add("local_port","local_port",{vol.Required("port"):vol.All(int,vol.Range(min=1024,max=65535))},("port",))
    add("identity_probe","identity_probe",{})
    add("identity_configure","identity_configure",{vol.Required("server_id"):vol.All(str,vol.Length(min=2,max=64)),vol.Required("origin"):vol.All(str,vol.Length(max=253)),vol.Required("confirm"):bool},("server_id","origin"),"confirm")
    add("removal_policy","removal_policy",{vol.Required("purge"):bool,vol.Required("confirm"):bool},("purge",),"confirm")
    add("risk","risk",{})
    add("risk_archive","risk_archive",{vol.Optional("before",default=None):vol.Any(None,vol.All(str,vol.Length(max=128))),vol.Optional("limit",default=20):vol.All(int,vol.Range(min=1,max=30))},("before","limit"))
    add("risk_archive_page","risk_archive_page",{vol.Optional("offset",default=0):vol.All(int,vol.Range(min=0,max=1000000)),vol.Optional("limit",default=25):vol.All(int,vol.Range(min=1,max=100)),vol.Optional("query",default=""):vol.All(str,vol.Length(max=128)),vol.Optional("outcome",default="all"):vol.In(("all","confirmed","failed","not_confirmed","accepted","expired","denied","invalidated","blocked")),vol.Optional("client",default=""):vol.All(str,vol.Length(max=80)),vol.Optional("days",default=0):vol.In((0,1,7,30)),vol.Optional("match_labels",default=[]):vol.All([vol.All(str,vol.Length(min=1,max=80))],vol.Length(max=24)),vol.Optional("match_clients",default=[]):vol.All([vol.All(str,vol.Length(min=1,max=80))],vol.Length(max=24))},("offset","limit","query","outcome","client","days","match_labels","match_clients"))
    add("risk_archive_detail","risk_archive_detail",{vol.Required("ident"):vol.Match(r"^[a-f0-9]{64}$")},("ident",))
    add("risk_count","risk_count",{})

    add("risk_set","risk_set",{vol.Required("group"):vol.In(("restart","host_restart","service_restart","updates","installations","destructive","security")),vol.Required("mode"):vol.In(("allow","confirm","block"))},("group","mode"))
    add("restart_after_update_set","restart_after_update_set",{vol.Required("enabled"):bool},("enabled",))
    add("risk_import","risk_import",{vol.Required("expected"):dict,vol.Required("profile"):dict,vol.Required("confirm"):bool},("expected","profile"),"confirm")
    add("risk_decide","risk_decide",{vol.Required("plan"):str,vol.Required("approve"):bool},("plan","approve"))
    add("images","images",{})
    add("image_profile_set","image_profile_set",{vol.Required("profile_id"):vol.Match(r"^[a-f0-9]{32}$"),vol.Required("dashboard"):vol.All(str,vol.Length(max=128)),vol.Optional("view",default=None):vol.Any(None,vol.All(str,vol.Length(max=128))),vol.Required("mode"):vol.In(("block","confirm","allow")),vol.Required("sidebar"):bool,vol.Required("confirm"):bool},("profile_id","dashboard","view","mode","sidebar"),"confirm")
    add("image_dashboard","image_dashboard",{vol.Required("dashboard"):vol.All(str,vol.Length(max=128))},("dashboard",))
    add("image_change","image_change",{vol.Required("category"):vol.In(("entities","dashboards","screenshots","assets","dashboard_views","screenshot_views","go2rtc_streams")),vol.Required("target"):vol.All(str,vol.Length(max=512)),vol.Required("enabled"):bool,vol.Required("confirm"):bool},("category","target","enabled"),"confirm")
    add("knowledge","knowledge",{vol.Required("operation"):vol.In(("status","list","get","plan","apply","cleanup_preview","cleanup_apply")),vol.Required("payload"):dict,vol.Optional("confirm",default=False):bool},("operation","payload","confirm"))
    add("services","services",{})
    add("log_candidates","log_candidates",{})
    add("z2m_log_set","z2m_log_set",{vol.Required("source"):vol.In(("history","live")),vol.Required("enabled"):bool,vol.Required("confirm"):bool},("source","enabled"),"confirm")
    add("log_change","log_change",{vol.Required("operation"):vol.In(("add","remove","enable","disable")),vol.Required("ident"):str,vol.Required("name"):str,vol.Required("path"):str,vol.Required("confirm"):bool},("operation","ident","name","path"),"confirm")
    add("pair_renderer","pair_renderer",{vol.Required("confirm"):bool},(),"confirm")
    add("start_renderer","start_renderer",{vol.Required("confirm"):bool},(),"confirm")
    add("nodered_update_inventory","nodered_update_inventory",{})
    add("nodered_update_select","nodered_update_select",{vol.Required("module"):vol.All(str,vol.Length(max=128)),vol.Required("enabled"):bool},("module","enabled"))
    add("nodered_update_configure","nodered_update_configure",{vol.Required("modules"):vol.All([str],vol.Length(max=128))},("modules",))
    add("z2m_mqtt_configure","z2m_mqtt_configure",{vol.Required("base_topic"):vol.All(str,vol.Length(max=160))},("base_topic",))
    add("service_configure","service_configure",{vol.Required("name"):vol.In(("nodered","matter_hub","host_extension","go2rtc")),vol.Required("fields"):dict},("name","fields"))
    add("service_disconnect","service_disconnect",{vol.Required("name"):vol.In(("nodered","matter_hub","host_extension","go2rtc")),vol.Required("confirm"):bool},("name",),"confirm")
    add("activity_audit","activity_audit",{vol.Required("ref"):str},("ref",))
    add("activity_request","activity_request",{vol.Required("row_id"):vol.All(int,vol.Range(min=1,max=2**63-1))},("row_id",))
    add("activity_page","activity_page",{vol.Optional("limit",default=50):vol.All(int,vol.Range(min=1,max=100)),vol.Optional("before_id",default=None):vol.Any(None,vol.All(int,vol.Range(min=1,max=2**63-1))),vol.Optional("client",default=None):vol.Any(None,str),vol.Optional("access",default="all"):vol.In(("all","read","write","error")),vol.Optional("query",default=""):vol.All(str,vol.Length(max=128))},("limit","before_id","client","access","query"))
    add("journal_snapshot","journal_snapshot",{})
    add("journal_review","journal_review",{vol.Required("key"):vol.All(str,vol.Match(r"^[a-f0-9]{64}$")),vol.Required("confirm"):bool},("key",),"confirm")
    @websocket_api.websocket_command({vol.Required("type"):"ha_mcp_forge/native_approval_notify",vol.Optional("selected"):str,vol.Optional("selected_devices"):vol.All([vol.All(str,vol.Length(min=1,max=140))],vol.Length(max=32)),vol.Optional("sidebar"):bool,vol.Optional("other_selected"):vol.All(str,vol.Length(max=140)),vol.Optional("other_selected_targets"):vol.All([vol.All(str,vol.Length(min=1,max=140))],vol.Length(max=32)),vol.Optional("confirm",default=False):bool})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def approval_notify(hass,connection,msg):
        if connection.user.system_generated or not connection.user.is_active:
            connection.send_error(msg["id"],"unauthorized","Local HA administrator required");return
        from .admin_notify import notification_options,notification_set
        try:
            entries=hass.config_entries.async_entries(DOMAIN)
            if len(entries)!=1:raise ValueError
            if any(key in msg for key in ("selected","sidebar","other_selected","selected_devices","other_selected_targets")):
                if msg["confirm"] is not True:raise ValueError
                result=await notification_set(hass,entries[0],msg.get("selected"),msg.get("sidebar"),msg.get("other_selected"),msg.get("selected_devices"),msg.get("other_selected_targets"))
            else:result=await notification_options(hass,entries[0])
            connection.send_result(msg["id"],result)
        except Exception:connection.send_error(msg["id"],"not_available","Approval notification settings unavailable")
    websocket_api.async_register_command(hass,approval_notify)
    # Core's recorder/info reports listener attachment, not the service's
    # enabled flag. Read the actual native in-process flag for both modes.
    @websocket_api.websocket_command({vol.Required("type"):"ha_mcp_forge/recorder_enabled"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def recorder_enabled(hass,connection,msg):
        try:
            from homeassistant.components.recorder import get_instance
            value=get_instance(hass).enabled
            if type(value) is not bool:raise ValueError
            connection.send_result(msg["id"],{"enabled":value})
        except Exception:connection.send_error(msg["id"],"not_available","Recorder enable status unavailable")
    websocket_api.async_register_command(hass,recorder_enabled)
    @websocket_api.websocket_command({vol.Required("type"):"ha_mcp_forge/restart_notice",vol.Required("version"):str})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def restart_notice(hass,connection,msg):
        from .restart_notice import create_restart_issue
        try:created=await create_restart_issue(hass,msg["version"])
        except Exception:created=False
        connection.send_result(msg["id"],{"issue_created":created})
    websocket_api.async_register_command(hass,restart_notice)
    @websocket_api.websocket_command({vol.Required("type"):"ha_mcp_forge/boot_status"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def boot_status(hass,connection,msg):
        # psutil is a Home Assistant dependency; actual process creation,
        # not config-entry reload or API-container uptime.
        try:
            import psutil
            from homeassistant.core import CoreState
            started=await hass.async_add_executor_job(lambda:psutil.Process().create_time())
            connection.send_result(msg["id"],{"process_started_at":started,"running":hass.state == CoreState.running})
        except Exception:connection.send_error(msg["id"],"not_available","HA process status unavailable")
    websocket_api.async_register_command(hass,boot_status)
    data["admin_registered"]=True
