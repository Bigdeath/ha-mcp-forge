"""HA repairs and optional, explicitly configured Companion approval actions."""
import asyncio
import re
import secrets
import time
from homeassistant.components import persistent_notification
from homeassistant.helpers import issue_registry as ir
from homeassistant.core import EventOrigin
CONF_USER_ID="user_id"  # Mobile App registration owner field
from homeassistant.util import slugify
from .const import DOMAIN

ID="ha_mcp_forge_pending"
PREFIX="approval_"
HASH=re.compile(r"^[a-f0-9]{64}$")
POLL_INTERVAL=10
OPTION="approval_mobile_entry"
SIDEBAR_OPTION="approval_sidebar_notification"
OTHER_OPTION="approval_other_notification"

def current_runtime(data):
    return data.get("native_server_runtime")

def clean_label(value):
    # No markdown links, control characters, secrets or raw configuration in
    # a notification. Exact complete change remains in the admin panel.
    return re.sub(r"[\x00-\x1f\x7f\[\]<>\x60*]", " ", str(value or ""))[:180].strip()

def summary(plan,german):
    groups={"restart":("Home Assistant neu starten","Restart Home Assistant"),"host_restart":("Host neu starten","Restart host"),"service_restart":("Dienst neu starten","Restart service"),"updates":("Aktualisierung","Update"),"installations":("Installation","Installation"),"destructive":("Löschen / Migration / Wiederherstellung","Delete / migration / restore"),"security":("Zugänge / Sicherheit","Access / security")}
    changes=plan.get("changes") or []
    parts=[]
    for change in changes[:3]:
        group=(("Dashboard-Aufnahme","Dashboard capture") if change.get("kind")=="dashboard_profile_render" else groups.get(change.get("group"),("Kritische Änderung","Critical change")))[0 if german else 1]
        name=change.get("object_name") or change.get("entity_id") or change.get("location") or ""
        targets=change.get("targets") or []
        if not name and targets:name=", ".join(str(x) for x in targets[:3])
        text=group+(": "+clean_label(name) if name else "")
        if text not in parts:parts.append(text)
    if len(changes)>3:parts.append(("Weitere Änderungen: " if german else "More changes: ")+str(len(changes)-3))
    return "\n".join(parts)[:560] or ("Kritische Änderung" if german else "Critical change")

async def mobile_targets(hass):
    """Expose only push-enabled mobiles owned by a currently active HA admin.
    No webhook IDs, app secrets or arbitrary notify targets reach the frontend.
    """
    if "mobile_app" not in hass.config.components:return {}
    try:
        from homeassistant.components.mobile_app.notify import push_registrations
        registrations=push_registrations(hass)
    except (ImportError,KeyError,AttributeError):return {}
    result={}
    for entry in hass.config_entries.async_entries("mobile_app"):
        user_id=entry.data.get(CONF_USER_ID)
        if not isinstance(user_id,str):continue
        user=await hass.auth.async_get_user(user_id)
        if not user or not user.is_active or not user.is_admin or user.system_generated:continue
        webhook=entry.data.get("webhook_id")
        if not webhook:continue
        names=[name for name,ident in registrations.items() if ident==webhook]
        if len(names)!=1:continue
        name=names[0];service=slugify("mobile_app_"+name)
        if not hass.services.has_service("notify",service):continue
        # Reject a slug collision rather than accidentally selecting another phone.
        if sum(slugify("mobile_app_"+n)==service for n in registrations)!=1:continue
        result[entry.entry_id]={"id":entry.entry_id,"title":entry.title,"service":service,"user_id":user_id}
    return result

def other_targets(hass):
    """Explicit, individually addressable HA notifications, never broadcast or mobile actions."""
    result={}
    services=hass.services.async_services().get("notify",{})
    for name in services:
        if name in {"notify","persistent_notification","send_message"} or name.startswith("mobile_app_") or not re.fullmatch(r"[a-z0-9_]{1,100}",name):continue
        result["service:"+name]={"id":"service:"+name,"title":name.replace("_"," "),"service":name}
    if hass.services.has_service("notify","send_message"):
        for state in hass.states.async_all("notify"):
            if state.state=="unavailable" or not re.fullmatch(r"notify\.[a-z0-9_]{1,126}",state.entity_id):continue
            result["entity:"+state.entity_id]={"id":"entity:"+state.entity_id,"title":state.name,"entity_id":state.entity_id}
    return result

async def notification_options(hass,entry):
    targets=await mobile_targets(hass)
    return {"sidebar":entry.options.get(SIDEBAR_OPTION,True),"selected":entry.options.get(OPTION,""),"targets":[{"id":row["id"],"title":row["title"]} for row in targets.values()],"other_selected":entry.options.get(OTHER_OPTION,""),"other_targets":[{"id":row["id"],"title":row["title"]} for row in other_targets(hass).values()]}

async def notification_set(hass,entry,selected=None,sidebar=None,other_selected=None):
    if selected and selected not in await mobile_targets(hass):raise ValueError("Select an available admin mobile")
    if other_selected and other_selected not in other_targets(hass):raise ValueError("Select an available notification destination")
    options=dict(entry.options)
    if selected is not None:options[OPTION]=selected
    if sidebar is not None:options[SIDEBAR_OPTION]=sidebar
    if other_selected is not None:options[OTHER_OPTION]=other_selected
    hass.config_entries.async_update_entry(entry,options=options)
    return await notification_options(hass,entry)

async def pending_plan(hass,ident):
    if not isinstance(ident,str) or not HASH.fullmatch(ident):return None
    runtime=current_runtime(hass.data.get(DOMAIN,{}))
    if not runtime:return None
    try:
        policy=await runtime.pending_notifications(ident) if hasattr(runtime,"pending_notifications") else await runtime.risk()
    except Exception:return None
    item=next((x for x in policy.get("pending",[]) if x.get("id")==ident and x.get("state")=="pending" and x.get("expires",0)>time.time()),None)
    return item

async def watch(hass,data,entry):
    prior=set();sent=set();other_sent=set();nonces={};lock=asyncio.Lock();maintenance_due=0.0;prior_sidebar=None
    async def mobile_action(event):
        # Mobile App webhook assigns the registration's actual HA user context.
        # An action nonce is sent only to the explicitly selected admin device.
        if event.origin!=EventOrigin.remote:return
        action=event.data.get("action")
        if not isinstance(action,str):return
        async with lock:
            record=nonces.get(action)
            if not record:return
            ident,approve,user_id,device,expiry=record
            if expiry<=time.time() or event.context.user_id!=user_id or entry.options.get(OPTION)!=device:return
            user=await hass.auth.async_get_user(user_id)
            if not user or not user.is_active or not user.is_admin or user.system_generated:return
            current=await mobile_targets(hass)
            if current.get(device,{}).get("user_id")!=user_id:return
            if not await pending_plan(hass,ident):return
            # Single use. The common backend also requires the exact unexpired
            # pending plan and existing authorization policy.
            for key in list(nonces):
                if nonces[key][0]==ident:nonces.pop(key,None)
            runtime=current_runtime(data)
            if runtime:
                try:await runtime.risk_decide(ident,approve)
                except Exception:pass
    unsubscribe=hass.bus.async_listen("mobile_app_notification_action",mobile_action)
    try:
        while True:
            try:
                runtime=current_runtime(data)
                if runtime:
                    status=await runtime.status()
                    if status.get("ready") and (status.get("installation")=="native" or status.get("critical_policy_active")):
                        if hasattr(runtime,"pending_notifications"):
                            # Keep archive retention/expiry housekeeping, but do not reserve a
                            # write transaction or query resolved requests every ten seconds.
                            if time.monotonic()>=maintenance_due:
                                maintenance_due=time.monotonic()+3600
                                await runtime.risk()
                            policy=await runtime.pending_notifications()
                        else:policy=await runtime.risk()
                        pending={p["id"]:p for p in policy.get("pending",[]) if isinstance(p.get("id"),str) and HASH.fullmatch(p["id"]) and p.get("state")=="pending" and p.get("expires",0)>time.time()}
                        current=set(pending);german=str(hass.config.language).lower().startswith("de")
                        for ident in prior-current:
                            ir.async_delete_issue(hass,DOMAIN,PREFIX+ident)
                        for ident in current-prior:
                            ir.async_create_issue(hass,DOMAIN,PREFIX+ident,is_fixable=True,is_persistent=False,
                                                  severity=ir.IssueSeverity.WARNING,translation_key="pending_approval",
                                                  translation_placeholders={"summary":summary(pending[ident],german)})
                        sidebar=entry.options.get(SIDEBAR_OPTION,True)
                        if current!=prior or sidebar!=prior_sidebar:
                            if current and sidebar:
                                message=(f"Ausstehende Freigaben: {len(current)}. Entscheide im HA-Reparaturdialog oder öffne die Details in Forge." if german else f"Pending approvals: {len(current)}. Decide in HA Repairs or open the details in Forge.")
                                persistent_notification.async_create(hass,message+"\n\n["+("Reparaturen" if german else "Repairs")+"](/config/repairs) · ["+("Details in Forge" if german else "Details in Forge")+"](/ha-mcp-forge?tab=approvals)",title="HA MCP Forge",notification_id=ID)
                            else:persistent_notification.async_dismiss(hass,ID)
                            prior=current;prior_sidebar=sidebar
                        # Other notification integrations receive an informational hint only.
                        # No plan content, access credentials or action nonces are sent.
                        other_selected=entry.options.get(OTHER_OPTION,"")
                        other=other_targets(hass).get(other_selected) if other_selected else None
                        other_sent={pair for pair in other_sent if pair[0] in current}
                        if other:
                            new=[ident for ident in current if (ident,other_selected) not in other_sent]
                            if new:
                                other_sent.update((ident,other_selected) for ident in new)
                                message=("HA MCP Forge: Eine Freigabe wartet. Öffne Home Assistant → HA MCP Forge → Freigaben." if german else "HA MCP Forge: An approval is pending. Open Home Assistant → HA MCP Forge → Approvals.")
                                try:
                                    if other.get("entity_id"):
                                        await hass.services.async_call("notify","send_message",{"message":message},blocking=True,target={"entity_id":other["entity_id"]})
                                    else:await hass.services.async_call("notify",other["service"],{"message":message},blocking=True)
                                except Exception:pass
                        # Mobile pushes are optional and only one per exact plan/device.
                        selected=entry.options.get(OPTION)
                        target=(await mobile_targets(hass)).get(selected) if selected else None
                        sent={pair for pair in sent if pair[0] in current}
                        for key,record in list(nonces.items()):
                            if record[0] not in current or record[3]!=selected or record[4]<=time.time():nonces.pop(key,None)
                        if target:
                            for ident,p in pending.items():
                                if (ident,selected) in sent:continue
                                sent.add((ident,selected))
                                approve="FORGE_APPROVE_"+secrets.token_urlsafe(24);deny="FORGE_DENY_"+secrets.token_urlsafe(24)
                                for action,decision in ((approve,True),(deny,False)):nonces[action]=(ident,decision,target["user_id"],selected,p["expires"])
                                actions=[{"action":approve,"title":"Freigeben" if german else "Approve","authenticationRequired":True},
                                         {"action":deny,"title":"Ablehnen" if german else "Decline","authenticationRequired":True},
                                         {"action":"URI","title":"Details","uri":"/ha-mcp-forge?tab=approvals","authenticationRequired":True}]
                                try:await hass.services.async_call("notify",target["service"],{"title":"HA MCP Forge","message":summary(p,german),"data":{"actions":actions,"tag":"forge_approval_"+ident,"visibility":"private"}},blocking=True)
                                except Exception:
                                    nonces.pop(approve,None);nonces.pop(deny,None)
            except Exception:pass
            await asyncio.sleep(POLL_INTERVAL)
    finally:
        unsubscribe()
        for ident in prior:ir.async_delete_issue(hass,DOMAIN,PREFIX+ident)
        if prior:persistent_notification.async_dismiss(hass,ID)

def start_watch(hass,entry):
    task=hass.async_create_background_task(watch(hass,hass.data.setdefault(DOMAIN,{}),entry),"Forge pending approvals")
    async def stop():
        task.cancel()
        try:await task
        except asyncio.CancelledError:pass
    entry.async_on_unload(stop)
