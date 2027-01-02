"""Small, durable MCP critical-action policy.

Independent update and installation permissions, one local approval ledger. An approval authorizes exactly a
single previously inspected operation; it never replaces the existing API
schema, target validation, backup, readback or write journal. No raw request
payload, token or password is stored by this module.
"""
from __future__ import annotations

from contextlib import closing
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

V2_GROUPS = ("restart", "host_restart", "service_restart", "updates", "destructive", "security")
GROUPS = (*V2_GROUPS[:4], "installations", *V2_GROUPS[4:])
DEFAULT_GROUPS = {k: "confirm" for k in GROUPS}
LEGACY_GROUPS=("restart","updates","destructive")
_MODE_RANK={"allow":0,"confirm":1,"block":2}
MODES = frozenset({"allow", "confirm", "block"})
TTL = 1800
RETENTION = 30 * 86400
MAX_PENDING = 1000
ACCESS_ID=ContextVar("forge_access_id",default=None)
# Internal HA credential only. Never accepted from an MCP caller or serialized.
HA_ACTOR_TOKEN=ContextVar("forge_ha_actor_token",default=None)
APPROVED_FIRMWARE=ContextVar("forge_approved_firmware",default=None)
APPROVED_CONDITION_EDITS=ContextVar("forge_approved_condition_edits",default=())
APPROVED_EFFECTS=ContextVar("forge_approved_effects",default=())
SAFE_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+~-]{0,255}")
HASH = re.compile(r"[a-f0-9]{64}")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                                     allow_nan=False).encode()).hexdigest()


def _targets(*values):
    """Project exact identifiers only; never raw text, fields or credentials."""
    output=[]
    def add(value):
        if isinstance(value,list):
            for item in value:add(item)
        elif isinstance(value,str) and SAFE_IDENT.fullmatch(value) and value not in output:
            output.append(value)
    for value in values:add(value)
    return output


def _change(group, kind, *targets):
    return {"group":group,"kind":kind,"targets":_targets(*targets)}


def _impact_words(value):
    """Split option/metadata words, including camelCase and separator names."""
    if not isinstance(value,str):return set()
    value=re.sub(r"([a-z0-9])([A-Z])",r"\1 \2",value)
    return set(re.findall(r"[a-z0-9]+",value.casefold()))

_SECURITY_WORDS={"auth","authentication","authorization","credential","credentials","password","secret","token","key","keys","ssl","tls","https","certificate","certificates","cert","network","firewall","listen","bind","port","ports","host","hostname","remote","public","expose","exposed","access","allowlist","denylist","privileged","privilege","permission","permissions","protection","protected","security","secure","insecure","unsafe","shell","command","exec","script","code","restore","reset","factory","wipe","erase","delete","remove","lock","unlock","alarm","safety","emergency","overload","limit","limits","voltage","current","power","motor","calibration"}
_RADIO_ROUTINE_WORDS={"report","reporting","interval","poll","polling","display","backlight","led","indicator","brightness","sensitivity","units","unit","beep","beeper","volume"}
def critical_app_options(changes):
    if not isinstance(changes,dict) or not changes:return True
    for key in changes:
        if not isinstance(key,str):return True
        words=_impact_words(key)
        compact=re.sub(r"[^a-z0-9]","",key.casefold())
        if words&_SECURITY_WORDS or compact in {"noauth","disableauth","allowanonymous","hostnetwork","networkmode","httpport","httpsport","allowremote","allowunsafe","protectmode","verifyssl"}:return True
    return False

def ordinary_radio_parameter(parameter):
    if not isinstance(parameter,dict) or not isinstance(parameter.get("metadata"),dict):return False
    metadata=parameter["metadata"];label=metadata.get("label")
    if not isinstance(label,str) or not label.strip():return False
    label_words=_impact_words(label)
    words=label_words|_impact_words(metadata.get("description"))
    risks=words&_SECURITY_WORDS
    if label_words&{"report","reporting","poll","polling"}:
        # Measuring/reporting current is distinct from changing a current
        # limit or the actual output state. Keep limits, alarms etc. critical.
        risks=risks-{"power","current","voltage"}
    return bool(label_words&_RADIO_ROUTINE_WORDS) and not bool(risks)

def needs_approval(change):
    # Only the trusted live classifier may add this proof; the caller can
    # never supply a policy summary. Retain the summary for exact execution
    # authorization, audit and deduplication even when no prompt is warranted.
    return not (change.get("kind") in {"protected_condition_update","radio_set_parameter","automation_config_run","button_press"} and change.get("ordinary_verified") is True)


def classify(action, body):
    """Classify explicit high-impact routes, not routine edits.

    The transport must apply existing schema/static policy checks before a
    pending request is created. Critical @prepare/@execute plans are bound
    inside the original plan transaction, not gated twice here.
    """
    if not isinstance(body,dict):return []
    operation=body.get("operation",body.get("action"))
    payload=body.get("payload")
    payload=payload if isinstance(payload,dict) else {}
    if action=="write_batch":
        children=body.get("requests")
        if not isinstance(children,list):return []
        result=[]
        for child in children:
            if isinstance(child,dict) and child.get("action")!="write_batch":
                result.extend(classify(child.get("action"),child.get("payload",{})))
        return result
    if action=="service":
        domain,service=body.get("domain"),body.get("service")
        target=body.get("target") if isinstance(body.get("target"),dict) else {}
        data=body.get("service_data") if isinstance(body.get("service_data"),dict) else {}
        if (domain,service)==("button","press"):
            # Runtime metadata distinguishes ordinary buttons from restart,
            # update, destructive and uninspectable actions.
            return [_change("restart","button_press",target.get("entity_id"),data.get("entity_id"))]
        if domain=="omv" and service in {"container_command","compose_command"}:
            command=data.get("command")
            if command in {"start","unpause"}:return []
            group=("service_restart" if command=="restart" and service=="container_command" and isinstance(data.get("container"),str) and data["container"] else
                   "host_restart" if command=="restart" else "destructive")
            return [_change(group,"infrastructure_command",domain,service,command,data.get("config_entry_id"),data.get("container"),data.get("project"))]
        if domain!="homeassistant" and (_impact_words(service)|_impact_words(data.get("command")))&{"restart","reboot","shutdown","poweroff"}:
            return [_change("host_restart" if domain in {"omv","hassio","supervisor","homeassistant_os"} else "restart","restart_service",domain,service,target.get("entity_id"),data.get("entity_id"))]
    if action=="repairs" and operation in {"fix_start","fix_submit"}:
        if operation=="fix_start":
            group=("host_restart" if body.get("domain") in {"omv","hassio","supervisor","homeassistant_os"} else "restart") if _impact_words(body.get("issue_id"))&{"restart","reboot","shutdown","poweroff"} else "destructive"
            return [_change(group,"repair_start",body.get("domain"),body.get("issue_id"))]
        # A third-party repair can perform any side effect. A running flow
        # does not prove its next step is harmless; resolve its exact origin.
        return [_change("destructive","repair_submit",body.get("flow_id"))]
    if action=="service" and body.get("domain")=="update" and body.get("service")=="install":
        target=body.get("target") if isinstance(body.get("target"),dict) else {}
        data=body.get("service_data") if isinstance(body.get("service_data"),dict) else {}
        return [_change("updates","firmware_install",target.get("entity_id"),data.get("entity_id"),data.get("version"))]
    if action=="service" and body.get("domain")=="homeassistant" and body.get("service") in {"restart","restart_safe_mode","stop"}:
        # The existing generic service guard still rejects these. A restart
        # can only be executed through its exact dedicated critical plan.
        return [_change("restart","restart_service",body.get("service"))]
    if action=="nodered" and operation=="runtime_control" and body.get("runtime_state")=="stop":
        return [_change("destructive","nodered_runtime_stop")]
    if action=="nodered" and operation=="context_persistent":
        return [_change("destructive","nodered_context_store",body.get("context_source"),body.get("context_store"))]
    if action=="nodered" and operation in {"module_install","module_upgrade","module_remove"}:
        return [_change("destructive" if operation=="module_remove" else "installations" if operation=="module_install" else "updates",
                        "nodered_"+operation,body.get("module"),body.get("target_version"))]
    if action=="dashboard_manage" and operation=="delete":
        return [_change("destructive","dashboard_delete",body.get("url_path"))]
    if action=="config_flow" and operation=="delete":
        return [_change("destructive","config_entry_delete",body.get("integration_domain"),payload.get("integration_domain"),body.get("item_id"),payload.get("item_id"))]
    if action=="helper" and operation=="delete":
        return [_change("destructive","helper_delete",body.get("domain"),payload.get("domain"),
                        body.get("item_id"),payload.get("item_id"))]
    if action=="system_config" and body.get("component")=="recorder" and operation in {
            "clear_statistics","merge_import","native_prepend","native_prepend_rollback"}:
        # Existing recorder preview/hash/backup requirements always remain.
        migration=payload.get("migration") if isinstance(payload.get("migration"),dict) else {}
        return [_change("destructive","recorder_"+operation,payload.get("statistic_id"),payload.get("statistic_ids"),
                        payload.get("target"),payload.get("source"),migration.get("source"),migration.get("target"))]
    if action=="integration" and body.get("domain")=="frontend_modules" and body.get("command")=="@module_apply":
        return [_change("security","frontend_module_migrate",payload.get("old_url"),payload.get("new_url"))]
    if action=="integration" and body.get("domain")=="yaml_files" and body.get("command")=="@file_apply" and payload.get("action")=="delete":
        return [_change("destructive","yaml_file_delete",payload.get("path"))]
    if action=="integration" and body.get("domain")=="recorder_admin" and body.get("command")=="@recorder_apply" and payload.get("action") in {"pause","adjust_sum"}:
        return [_change("destructive","recorder_"+payload["action"],payload.get("statistic_id"),payload.get("backup_id"))]
    if action=="integration" and body.get("domain")=="system_updates" and body.get("command")=="@system_apply":
        return [_change("updates","system_update",payload.get("component"),payload.get("version"))]
    if action=="integration" and body.get("domain")=="radio_network" and body.get("command")=="@radio_apply" and payload.get("action") in {"permit_join","set_preferred","set_parameter","network_restore","nvm_restore"}:
        return [_change("security" if payload["action"] in {"permit_join","set_preferred"} else "destructive","radio_"+payload["action"],payload.get("radio"),payload.get("device_id"),payload.get("dataset_id"),payload.get("backup_id"),payload.get("entry_id"))]
    if action=="integration" and body.get("domain")=="supervisor_apps" and body.get("command")=="@repository_apply":
        subaction=payload.get("action")
        return [_change("destructive" if subaction=="remove" else "installations","supervisor_repository_"+str(subaction),payload.get("slug"),payload.get("url"))]
    if action=="integration" and body.get("domain")=="supervisor_apps" and body.get("command")=="@app_apply":
        subaction=payload.get("action")
        if subaction=="configure_options" and not critical_app_options(payload.get("changes")):return []
        if subaction in {"install","update","uninstall","stop","restart","configure_options"}:
            group=("installations" if subaction=="install" else "updates" if subaction=="update" else "security" if subaction=="configure_options" else "service_restart" if subaction=="restart" else "destructive")
            return [_change(group,"supervisor_app_"+subaction,payload.get("slug"),payload.get("version"),payload.get("backup_id"))]
    if action=="integration" and body.get("domain")=="assist_pipeline" and body.get("command")=="@assist_apply" and payload.get("action")=="delete":
        return [_change("destructive","assist_pipeline_delete",payload.get("pipeline_id"))]
    if action=="integration" and body.get("domain")=="backup" and body.get("command")=="@restore_selection_apply":
        changes=[_change("destructive","backup_restore_selection",payload.get("backup_id"),payload.get("recovery_backup_id"),payload.get("restore_addons"),payload.get("restore_folders"))]
        if payload.get("restore_database") is True:changes.append(_change("restart","backup_restore_database_restart",payload.get("backup_id")))
        return changes
    if action=="integration" and body.get("domain")=="backup" and body.get("command")=="@backup_apply" and payload.get("action")=="delete":
        return [_change("destructive","backup_delete",payload.get("backup_id"))]
    if action=="integration" and body.get("domain")=="registry_admin" and body.get("command")=="@registry_apply" and payload.get("action")=="delete":
        return [_change("destructive","registry_delete",payload.get("kind"),payload.get("id"))]
    if action=="integration" and body.get("domain") in {"automation","script","scene"} and body.get("command")=="@config_apply":
        if body["domain"] in {"automation","script"} and payload.get("action")=="update" and payload.get("review_protected_conditions") is True:
            return [_change("destructive","protected_condition_update",payload.get("config_key"),payload.get("entity_id"))]
        if payload.get("action")=="delete" or payload.get("action")=="run" and payload.get("skip_condition") is True:
            return [_change("destructive",body["domain"]+"_config_"+payload["action"],payload.get("config_key"),payload.get("entity_id"))]
    if action=="integration" and body.get("domain")=="forge_config_history" and body.get("command")=="@config_restore_apply":
        return [_change("destructive","native_object_restore",payload.get("config_domain"),payload.get("config_key"),payload.get("backup_id"))]
    if action=="integration" and body.get("domain")=="forge_files" and body.get("command")=="@asset_apply":
        path=payload.get("path")
        if payload.get("action") in {"delete","restore"}:
            return [_change("destructive","asset_file_"+payload["action"],path)]
        if isinstance(path,str) and path.lower().endswith((".css",".js",".mjs",".html",".jinja")):
            return [_change("security","asset_active_content",path)]
    if action=="integration" and body.get("domain")=="forge_workflows" and body.get("command")=="@workflow_apply" and payload.get("action")=="delete":
        return [_change("destructive","saved_workflow_delete",payload.get("name"))]
    if action=="integration" and body.get("domain")=="calendar" and body.get("command")=="@event_apply" and payload.get("action")=="delete":
        return [_change("destructive","calendar_event_delete",payload.get("entity_id"),payload.get("uid"))]
    if action=="integration" and body.get("domain")=="blueprint" and body.get("command")=="@blueprint_apply" and payload.get("action")=="delete":
        return [_change("destructive","blueprint_"+payload["action"],payload.get("domain"),payload.get("path"))]
    if action=="entity_migration" and operation in {"execute","batch_execute"}:
        return [_change("destructive","entity_migration",payload.get("plan_hash"),body.get("plan_hash"))]
    return []


def classify_plan(plan):
    domain=plan.get("domain")
    payload=plan.get("payload")
    if not isinstance(payload,dict):return []
    operation=payload.get("action")
    if domain=="homeassistant" and payload=={"action":"restart"}:
        return [_change("restart","restart")]
    if domain=="homeassistant" and operation=="restart_after_update":
        return [_change("updates","restart_after_update",payload.get("update_audit_id"))]
    if domain in {"hacs","marketplace"} and operation in {"register","install","uninstall","unregister"}:
        preview=plan.get("preview") or {};repository=preview.get("repository") or {}
        update=operation=="install" and preview.get("verified_update") is True and repository.get("installed") is True and isinstance(repository.get("installed_version"),str) and bool(repository["installed_version"])
        return [_change("destructive" if operation in {"uninstall","unregister"} else "updates" if update else "installations",
                        domain+("_update" if update else "_"+operation),payload.get("repository"),payload.get("repository_id"),payload.get("version"))]
    if domain=="nodered" and operation in {"install","upgrade","remove"}:
        return [_change("destructive" if operation=="remove" else "updates","nodered_"+operation,
                        payload.get("module"),payload.get("version"))]
    if domain=="lovelace" and operation=="delete_many":
        # Present readable local package/file names as well as exact IDs; no URL query or credentials.
        names=[]
        for row in (plan.get("preview") or {}).get("resources",[]):
            url=row.get("url") if isinstance(row,dict) else None
            if isinstance(url,str) and url.startswith(("/local/","/hacsfiles/")):
                leaf=url.split("?",1)[0].split("#",1)[0].rsplit("/",1)[-1]
                if SAFE_IDENT.fullmatch(leaf):names.append(leaf)
        return [_change("destructive","lovelace_resource_delete_many",names,payload.get("resource_ids"))]
    if domain=="lovelace" and operation in {"create","update","delete"}:
        return [_change("destructive" if operation=="delete" else "installations",
                        "lovelace_resource_"+operation,payload.get("resource_id"),payload.get("url"))]
    return []


class RiskPolicy:
    def __init__(self, backup_root):
        root=Path(backup_root).parent/"critical_plans"
        root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if root.is_symlink() or root.resolve()!=root.absolute() or root.stat().st_mode&0o077:
            raise OSError("Unsafe critical policy directory")
        self.access_policy=None
        self.render_profile_policy=None
        self.path=root/"plans.sqlite3"
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        os.close(fd)
        if self.path.stat().st_mode&0o077:raise OSError("Unsafe critical policy database")
        with closing(self.connect()) as con:self.tables(con)

    def connect(self):
        if self.path.is_symlink():raise OSError("Unsafe critical policy database")
        return sqlite3.connect(self.path,timeout=10,isolation_level=None)

    @staticmethod
    def tables(con):
        con.execute("CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, expires REAL, body TEXT, used INTEGER NOT NULL DEFAULT 0)")
        legacy_exists=con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_risk_group'").fetchone() is not None
        con.execute("CREATE TABLE IF NOT EXISTS forge_risk_group (group_name TEXT PRIMARY KEY, mode TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS forge_risk_group_v2 (group_name TEXT PRIMARY KEY, mode TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS forge_risk_group_v3 (group_name TEXT PRIMARY KEY, mode TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS forge_risk_settings (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        con.execute("INSERT OR IGNORE INTO forge_risk_settings VALUES ('restart_after_update',0)")
        con.execute("""CREATE TABLE IF NOT EXISTS forge_update_restart (
            id TEXT PRIMARY KEY, actor TEXT NOT NULL, boot TEXT NOT NULL, evidence TEXT NOT NULL, expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0)""")
        if not con.execute("SELECT 1 FROM forge_risk_group_v3 LIMIT 1").fetchone():
            groups=dict(DEFAULT_GROUPS)
            v2=dict(con.execute("SELECT group_name,mode FROM forge_risk_group_v2"))
            if v2:
                if set(v2)!=set(V2_GROUPS) or any(m not in MODES for m in v2.values()):raise ValueError("Invalid previous permission policy")
                groups.update(v2)
            elif legacy_exists:
                legacy={**{g:"confirm" for g in LEGACY_GROUPS},**dict(con.execute("SELECT group_name,mode FROM forge_risk_group"))}
                if set(legacy)!=set(LEGACY_GROUPS) or any(m not in MODES for m in legacy.values()):raise ValueError("Invalid legacy permission policy")
                groups.update(legacy,host_restart=legacy["restart"],service_restart=legacy["restart"],security=legacy["destructive"])
            # Old permission to update/install combined never silently grants
            # new installation privileges in the split policy.
            groups["installations"]=max(("confirm",groups["updates"]),key=_MODE_RANK.get)
            RiskPolicy._store_modes(con,groups)

        con.execute("""CREATE TABLE IF NOT EXISTS forge_risk_request(
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, actor TEXT NOT NULL, body_hash TEXT NOT NULL,
          changes TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,state TEXT NOT NULL
        )""")
        con.execute("CREATE TABLE IF NOT EXISTS forge_risk_access(id TEXT PRIMARY KEY,access_id TEXT NOT NULL)")
        con.execute("CREATE INDEX IF NOT EXISTS forge_risk_expiry ON forge_risk_request(expires)")
        con.execute("""CREATE TABLE IF NOT EXISTS forge_risk_history (
            id TEXT PRIMARY KEY, decision TEXT, decided_at REAL, used_at REAL, outcome TEXT, audit_ref TEXT
        )""")


    @staticmethod
    def _store_modes(con,groups):
        for name,mode in groups.items():
            con.execute("INSERT OR REPLACE INTO forge_risk_group_v3 VALUES (?,?)",(name,mode))
        old_updates=max((groups["updates"],groups["installations"]),key=_MODE_RANK.get)
        for name in V2_GROUPS:
            con.execute("INSERT OR REPLACE INTO forge_risk_group_v2 VALUES (?,?)",(name,old_updates if name=="updates" else groups[name]))
        # On rollback the old combined group is never less restrictive.
        umbrella={"restart":max((groups[g] for g in ("restart","host_restart","service_restart")),key=_MODE_RANK.get),
                  "updates":old_updates,"destructive":max((groups[g] for g in ("destructive","security")),key=_MODE_RANK.get)}
        for name,mode in umbrella.items():con.execute("INSERT OR REPLACE INTO forge_risk_group VALUES (?,?)",(name,mode))

    @staticmethod
    def modes(con):
        groups=dict(con.execute("SELECT group_name,mode FROM forge_risk_group_v3"))
        if set(groups)!=set(GROUPS) or any(m not in MODES for m in groups.values()):
            raise ValueError("Invalid persisted critical policy")
        return groups

    def effective_modes(self,con,aid=None):
        result=self.modes(con)
        aid=aid or ACCESS_ID.get()
        if aid:
            if not self.access_policy:raise ValueError("Access policy unavailable")
            for key,mode in self.access_policy(aid).items():
                result[key]=max((result[key],mode),key=_MODE_RANK.get)
        return result

    def _mode(self,con,changes,aid=None):
        if any(c.get("kind")=="dashboard_profile_render" for c in changes):
            if not self.render_profile_policy or any(c.get("kind")!="dashboard_profile_render" for c in changes):return "block"
            try:return self.render_profile_policy(changes)
            except Exception:return "block"
        policy=self.effective_modes(con,aid)
        values={policy[x["group"]] for x in changes if needs_approval(x)}
        return "block" if "block" in values else "confirm" if "confirm" in values else "allow"

    @staticmethod
    def _bind_access(con,key):
        if aid:=ACCESS_ID.get():
            con.execute("INSERT OR REPLACE INTO forge_risk_access VALUES (?,?)",(key,aid))

    @staticmethod
    def _summary(changes):
        # The caller only invokes the classifier above, never accepts user
        # supplied summary objects; defend against oversized nested batches.
        raw=json.dumps(changes,separators=(",",":"),ensure_ascii=True)
        if len(changes)>128 or len(raw)>32768:raise ValueError("Critical request summary exceeds supported size")
        return raw

    @classmethod
    def _prune(cls,con,now):
        con.execute("UPDATE forge_risk_request SET state='expired' WHERE expires<=? AND state IN ('pending','approved')",(now,))
        con.execute("DELETE FROM forge_risk_request WHERE expires<?",(now-RETENTION,))
        con.execute("DELETE FROM forge_risk_history WHERE id NOT IN (SELECT id FROM forge_risk_request)")
        con.execute("DELETE FROM forge_risk_access WHERE id NOT IN (SELECT id FROM forge_risk_request)")
        con.execute("DELETE FROM forge_update_restart WHERE expires<=?",(now,))

    @classmethod
    def _capacity(cls,con):
        if con.execute("SELECT COUNT(*) FROM forge_risk_request WHERE state IN ('pending','approved')").fetchone()[0]>=MAX_PENDING:
            raise ValueError("Too many pending critical requests")

    def prior(self,server,actor,operation_id,action,body):
        """Consumed exact requests retrieve journal evidence without a fresh live preview."""
        key=digest(["mcp-operation-v1",server,operation_id])
        with closing(self.connect()) as con:
            row=con.execute("SELECT actor,body_hash,changes,state FROM forge_risk_request WHERE id=?",(key,)).fetchone()
        if row and row[:2]==(actor,digest([action,body])) and row[3]=="consumed":
            return json.loads(row[2])
        return None

    def check(self,server,actor,operation_id,action,body,changes,local_approval=False):
        """Check or create a pending direct MCP approval before journal reservation."""
        key=digest(["mcp-operation-v1",server,operation_id])
        request_hash=digest([action,body])
        summary=self._summary(changes)
        now=time.time()
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE");self._prune(con,now)
            row=con.execute("SELECT actor,body_hash,changes,expires,state FROM forge_risk_request WHERE id=?",(key,)).fetchone()
            current=self._mode(con,changes)
            if row:
                if row[:2]!=(actor,request_hash):
                    return {"state":"conflict","id":key}
                if row[2]!=summary and row[4]!="consumed":
                    con.execute("UPDATE forge_risk_request SET state='invalidated' WHERE id=?",(key,))
                    con.commit()
                    return {"state":"stale_preview","id":key}
                # A consumed request may only reach the durable journal
                # replay path. claim() will never authorize a new dispatch.
                if row[4]=="consumed":return {"state":"consumed","id":key}
                if row[3]<=now:return {"state":"expired","id":key}
                if current=="block":return {"state":"blocked","id":key}
                if row[4]=="pending" and local_approval is True:
                    con.execute("UPDATE forge_risk_request SET state='approved' WHERE id=?",(key,))
                    self._record_decision(con,key,True,now)
                    con.commit()
                    return {"state":"approved","id":key,"expires":row[3]}
                return {"state":row[4],"id":key,"expires":row[3]}
            if current=="block":return {"state":"blocked","id":key}
            if current=="allow":return {"state":"allowed","id":key}
            self._capacity(con)
            expires=now+TTL
            state="approved" if local_approval is True else "pending"
            con.execute("INSERT INTO forge_risk_request VALUES (?,?,?,?,?,?,?,?)",
                        (key,"operation",actor,request_hash,summary,now,expires,state))
            self._bind_access(con,key)
            con.commit()
            return {"state":state,"id":key,"expires":expires}

    def claim(self,server,actor,operation_id,action,body,changes):
        """Called only AFTER durable write-journal reservation, before dispatch."""
        key=digest(["mcp-operation-v1",server,operation_id])
        summary=self._summary(changes)
        now=time.time()
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            row=con.execute("SELECT actor,body_hash,changes,expires,state FROM forge_risk_request WHERE id=?",(key,)).fetchone()
            current=self._mode(con,changes)
            if row is None:
                if current!="allow":return False
                # Even explicit 'allow' records a consumed identity. A lost
                # write journal must not silently permit a second dispatch.
                con.execute("INSERT INTO forge_risk_request VALUES (?,?,?,?,?,?,?,?)",
                            (key,"operation",actor,digest([action,body]),summary,now,now+TTL,"consumed"))
                self._bind_access(con,key)
                con.commit();return True
            if (row[:3]!=(actor,digest([action,body]),summary) or row[3]<=now
                    or row[4]!="approved" or current=="block"):
                return False
            con.execute("UPDATE forge_risk_request SET state='consumed' WHERE id=?",(key,))
            self._record_used(con,key,now)
            con.commit();return True

    def track_plan(self,con,key,plan,expires):
        """Use the SAME transaction as the existing critical plan ledger."""
        changes=classify_plan(plan)
        if not changes:return "existing"
        self.tables(con)
        now=time.time();self._prune(con,now)
        mode=self._mode(con,changes)
        if plan.get("domain")=="homeassistant" and plan.get("payload",{}).get("action")=="restart_after_update":
            mode="allow" if self._restart_enabled(con) and self.effective_modes(con)["updates"]!="block" else "block"
        self._capacity(con)
        state={"allow":"allowed","confirm":"pending","block":"blocked"}[mode]
        con.execute("INSERT INTO forge_risk_request VALUES (?,?,?,?,?,?,?,?)",
                    (key,"plan",str(plan["actor"]),digest(plan),self._summary(changes),now,expires,state))
        self._bind_access(con,key)
        return state

    def check_plan(self,con,key,plan):
        changes=classify_plan(plan)
        if not changes:return "existing"
        self.tables(con)
        row=con.execute("SELECT actor,body_hash,changes,expires,state FROM forge_risk_request WHERE id=?",(key,)).fetchone()
        if row is None:return "prepare_again"
        if row[:3]!=(str(plan["actor"]),digest(plan),self._summary(changes)):
            return "conflict"
        if row[3]<=time.time():return "expired"
        mode=self._mode(con,changes)
        if mode=="block":return "blocked"
        restart=plan.get("domain")=="homeassistant" and plan.get("payload",{}).get("action")=="restart_after_update"
        if restart and not self._restart_enabled(con):return "blocked"
        if not restart and mode=="confirm" and row[4]=="allowed":return "prepare_again"
        return row[4]

    def accept_local_plan_proof(self,con,key,plan):
        # The existing local HA native client already collected explicit
        # administrator consent for this exact signed operation. Never
        # override a denial, block, expiration or changed policy.
        if self.check_plan(con,key,plan)=="pending":
            con.execute("UPDATE forge_risk_request SET state='approved' WHERE id=?",(key,))
            self._record_decision(con,key,True,time.time())

    def consume_plan(self,con,key,plan):
        state=self.check_plan(con,key,plan)
        if state not in {"existing","allowed","approved"}:return False
        if state!="existing":
            con.execute("UPDATE forge_risk_request SET state='consumed' WHERE id=?",(key,))
            self._record_used(con,key,time.time())
        return True

    @staticmethod
    def _record_decision(con,key,approve,now):
        con.execute("""INSERT INTO forge_risk_history(id,decision,decided_at) VALUES(?,?,?)
            ON CONFLICT(id) DO UPDATE SET decision=excluded.decision,decided_at=excluded.decided_at""",
            (key,"approved" if approve else "denied",now))

    @staticmethod
    def _record_used(con,key,now):
        con.execute("""INSERT INTO forge_risk_history(id,used_at) VALUES(?,?)
            ON CONFLICT(id) DO UPDATE SET used_at=excluded.used_at""",(key,now))

    def record_outcome(self,key,outcome,audit_ref=None):
        if not isinstance(key,str) or not HASH.fullmatch(key) or outcome not in {"confirmed","not_confirmed","failed","outcome_unknown","accepted"}:
            raise ValueError("Invalid approval outcome")
        if audit_ref is not None and not re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}",audit_ref):
            audit_ref=None
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            row=con.execute("SELECT state FROM forge_risk_request WHERE id=?",(key,)).fetchone()
            if row and row[0]=="consumed":
                con.execute("""INSERT INTO forge_risk_history(id,outcome,audit_ref) VALUES(?,?,?)
                    ON CONFLICT(id) DO UPDATE SET outcome=excluded.outcome,audit_ref=excluded.audit_ref""",(key,outcome,audit_ref))
            con.commit()

    def archive(self,before=None,limit=20):
        if type(limit) is not int or not 1<=limit<=30:raise ValueError("Invalid archive page size")
        boundary=None
        if before is not None:
            if not isinstance(before,str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?:[a-f0-9]{64}",before):raise ValueError("Invalid archive cursor")
            stamp,ident=before.split(":");boundary=(float(stamp),float(stamp),ident)
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE");self._prune(con,time.time())
            sql="""SELECT r.id,r.kind,r.changes,r.created,r.expires,r.state,h.decision,h.decided_at,h.used_at,h.outcome,h.audit_ref
                FROM forge_risk_request r LEFT JOIN forge_risk_history h ON r.id=h.id
                WHERE r.state NOT IN ('pending','approved','allowed')"""
            if boundary:sql+=" AND (r.created<? OR (r.created=? AND r.id<?))"
            rows=con.execute(sql+" ORDER BY r.created DESC,r.id DESC LIMIT ?",(*(boundary or ()),limit+1)).fetchall()
            con.commit()
        items=[];size=0
        for row in rows[:limit]:
            item=dict(zip(("id","kind","changes","created","expires","state","decision","decided_at","used_at","outcome","audit_ref"),row))
            item["changes"]=json.loads(item["changes"])
            # Protect the existing private IPC and HA UI against large batches.
            cost=len(json.dumps(item,ensure_ascii=True))
            if items and size+cost>256*1024:break
            items.append(item);size+=cost
        more=len(rows)>len(items)
        return {"items":items,"next_before":f"{items[-1]['created']}:{items[-1]['id']}" if more and items else None,"retention_days":RETENTION//86400}

    def pending_count(self):
        """Count only currently actionable requests; never prune on UI polling."""
        if self.path.is_symlink():raise OSError("Unsafe critical policy database")
        with closing(sqlite3.connect(self.path.absolute().as_uri()+"?mode=ro",uri=True,timeout=1)) as con:
            return int(con.execute("SELECT count(*) FROM forge_risk_request WHERE state='pending' AND expires>?",(time.time(),)).fetchone()[0])

    def archive_search_targets(self):
        """Only exact historic entity targets and proven source/target links."""
        with closing(self.connect()) as con:
            cutoff=time.time()-RETENTION
            rows=con.execute("""SELECT DISTINCT target FROM (
                SELECT t.value AS target FROM forge_risk_request r,json_each(r.changes) c,json_each(c.value,'$.targets') t
                WHERE r.expires>? AND r.state NOT IN ('pending','approved','allowed') AND t.type='text'
                UNION SELECT json_extract(c.value,'$.entity_id') FROM forge_risk_request r,json_each(r.changes) c
                WHERE r.expires>? AND r.state NOT IN ('pending','approved','allowed'))
                WHERE target IS NOT NULL AND length(target)<=255 ORDER BY target LIMIT 2001""",(cutoff,cutoff)).fetchall()
            links=con.execute("""SELECT DISTINCT json_extract(c.value,'$.targets[0]'),json_extract(c.value,'$.targets[1]')
                FROM forge_risk_request r JOIN forge_risk_history h ON h.id=r.id,json_each(r.changes) c
                WHERE r.expires>? AND r.state='consumed' AND h.outcome='confirmed'
                AND json_extract(c.value,'$.kind')='recorder_native_prepend'
                AND json_array_length(c.value,'$.targets')=2 LIMIT 2001""",(cutoff,)).fetchall()
        entity=lambda v:isinstance(v,str) and bool(re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",v))
        return {"ids":[x[0] for x in rows[:2000] if entity(x[0])],"links":[[a,b] for a,b in links[:2000] if entity(a) and entity(b)],"limited":len(rows)>2000 or len(links)>2000}

    def archive_page(self,offset=0,limit=20,query="",outcome="all",client="",days=0,match_labels=None,match_clients=None,match_targets=None,search_limited=False):
        """Bounded admin-only archive index. Full details are fetched by exact ID."""
        if type(offset) is not int or not 0<=offset<=1000000 or type(limit) is not int or not 1<=limit<=100:raise ValueError("Invalid archive page")
        if not isinstance(query,str) or len(query)>128 or not isinstance(client,str) or len(client)>80:raise ValueError("Invalid archive filter")
        if outcome not in {"all","confirmed","failed","not_confirmed","accepted","expired","denied","invalidated","blocked"} or type(days) is not int or days not in {0,1,7,30}:raise ValueError("Invalid archive filter")
        def bounded(values,limit,width):
            if values is None:return []
            if not isinstance(values,list) or len(values)>limit or any(not isinstance(v,str) or not 1<=len(v)<=width for v in values):raise ValueError("Invalid archive search matches")
            return list(dict.fromkeys(values))
        labels=bounded(match_labels,24,80);clients_matched=bounded(match_clients,24,80);targets=bounded(match_targets,4000,255)
        if any(not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",v) for v in targets):raise ValueError("Invalid archive search entity")
        tn=time.time();where=["r.state NOT IN ('pending','approved','allowed')"];args=[]
        if days:where.append("r.created>=?");args.append(tn-days*86400)
        if query.strip():
            parts=["instr(lower(r.changes),lower(?))>0"];args.append(query.strip())
            if labels:
                parts.append("EXISTS (SELECT 1 FROM json_each(r.changes) c WHERE json_extract(c.value,'$.kind') IN (SELECT value FROM json_each(?)) OR json_extract(c.value,'$.group') IN (SELECT value FROM json_each(?)))")
                args.extend((json.dumps(labels),json.dumps(labels)))
            if clients_matched:
                parts.append("EXISTS (SELECT 1 FROM json_each(r.changes) c WHERE json_extract(c.value,'$.requester') IN (SELECT value FROM json_each(?)))")
                args.append(json.dumps(clients_matched))
            if targets:
                parts.append("EXISTS (SELECT 1 FROM json_each(r.changes) c,json_each(c.value,'$.targets') t WHERE t.value IN (SELECT value FROM json_each(?))) OR EXISTS (SELECT 1 FROM json_each(r.changes) c WHERE json_extract(c.value,'$.entity_id') IN (SELECT value FROM json_each(?)))")
                args.extend((json.dumps(targets),json.dumps(targets)))
            where.append("("+" OR ".join(parts)+")")
        if client:where.append("EXISTS (SELECT 1 FROM json_each(r.changes) c WHERE json_extract(c.value,'$.requester')=?)");args.append(client)
        if outcome!="all":
            if outcome=="not_confirmed":where.append("r.state='consumed' AND (h.outcome IS NULL OR h.outcome IN ('not_confirmed','outcome_unknown'))")
            elif outcome in {"confirmed","failed","accepted"}:where.append("h.outcome=?");args.append(outcome)
            else:where.append("r.state=?");args.append(outcome)
        base=" FROM forge_risk_request r LEFT JOIN forge_risk_history h ON r.id=h.id WHERE "+" AND ".join(where)
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE");self._prune(con,tn)
            total=con.execute("SELECT count(*)"+base,args).fetchone()[0]
            offset=min(offset,((total-1)//limit)*limit) if total else 0
            rows=con.execute("SELECT r.id,r.kind,r.changes,r.created,r.expires,r.state,h.decision,h.decided_at,h.used_at,h.outcome,h.audit_ref"+base+" ORDER BY r.created DESC,r.id DESC LIMIT ? OFFSET ?",(*args,limit,offset)).fetchall()
            clients=[row[0] for row in con.execute("""SELECT DISTINCT json_extract(c.value,'$.requester') AS requester
                FROM forge_risk_request r,json_each(r.changes) c WHERE r.state NOT IN ('pending','approved','allowed')
                AND requester IS NOT NULL AND length(requester)<=80 ORDER BY requester LIMIT 100""").fetchall()]
            con.commit()
        items=[]
        for row in rows:
            item=dict(zip(("id","kind","changes","created","expires","state","decision","decided_at","used_at","outcome","audit_ref"),row))
            changes=json.loads(item.pop("changes"));item["change_count"]=len(changes)
            item["target_count"]=sum(1 if isinstance(c.get("app_slug"),str) and c.get("app_slug") else len(c.get("targets") or []) for c in changes)
            item["changes"]=[{k:c[k][:160] for k in ("group","kind","requester","object_name","entity_id") if isinstance(c.get(k),str)} for c in changes[:5]]
            items.append(item)
        return {"items":items,"offset":offset,"total":total,"next_offset":offset+limit if offset+limit<total else None,"clients":clients,"retention_days":RETENTION//86400,"search_limited":bool(search_limited)}

    def archive_detail(self,ident):
        if not isinstance(ident,str) or not HASH.fullmatch(ident):raise ValueError("Invalid archive ID")
        with closing(self.connect()) as con:
            row=con.execute("""SELECT r.id,r.kind,r.changes,r.created,r.expires,r.state,h.decision,h.decided_at,h.used_at,h.outcome,h.audit_ref
                FROM forge_risk_request r LEFT JOIN forge_risk_history h ON r.id=h.id
                WHERE r.id=? AND r.expires>? AND r.state NOT IN ('pending','approved','allowed')""",(ident,time.time()-RETENTION)).fetchone()
        if not row:raise ValueError("Archive entry unavailable")
        item=dict(zip(("id","kind","changes","created","expires","state","decision","decided_at","used_at","outcome","audit_ref"),row))
        item["changes"]=json.loads(item["changes"])
        return item

    @staticmethod
    def _restart_enabled(con):
        return con.execute("SELECT value FROM forge_risk_settings WHERE key='restart_after_update'").fetchone()==(1,)

    def configuration(self):
        with closing(self.connect()) as con:return {"groups":self.modes(con),"restart_after_update":self._restart_enabled(con)}

    def policy_modes(self):
        with closing(self.connect()) as con:return self.effective_modes(con)

    def set_restart_after_update(self,enabled):
        if type(enabled) is not bool:raise ValueError("Boolean required")
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("UPDATE forge_risk_settings SET value=? WHERE key='restart_after_update'",(int(enabled),))
            if not enabled:con.execute("UPDATE forge_update_restart SET used=1 WHERE used=0")
            con.commit()
        return self.snapshot()

    def record_update_restart(self,audit_id,actor,boot,evidence):
        """Only called after an exact existing integration update was verified."""
        if not isinstance(audit_id,str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}",audit_id):raise ValueError("Invalid update audit ID")
        if not isinstance(boot,str) or not HASH.fullmatch(boot):raise ValueError("Runtime identity missing")
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE");self._prune(con,time.time())
            if not self._restart_enabled(con) or self.effective_modes(con)["updates"]=="block":return False
            if con.execute("SELECT count(*) FROM forge_update_restart WHERE used=0").fetchone()[0]>=1000:return False
            con.execute("INSERT OR IGNORE INTO forge_update_restart VALUES(?,?,?,?,?,0)",(audit_id,actor,boot,json.dumps(evidence),time.time()+TTL));con.commit();return True

    def update_restart_evidence(self,con,audit_id,actor,boot):
        if not boot or not self._restart_enabled(con) or self.effective_modes(con)["updates"]=="block":raise ValueError("Restart after updates not allowed")
        row=con.execute("SELECT evidence FROM forge_update_restart WHERE id=? AND actor=? AND boot=? AND expires>? AND used=0",(audit_id,actor,boot,time.time())).fetchone()
        if not row:raise ValueError("No valid verified update restart receipt")
        return json.loads(row[0])

    def consume_update_restart(self,con,audit_id,actor,boot):
        self.update_restart_evidence(con,audit_id,actor,boot)
        # A HA restart satisfies all current same-boot update receipts. Never
        # dispatch a second restart using a different earlier update receipt.
        con.execute("UPDATE forge_update_restart SET used=1 WHERE boot=?",(boot,))

    def pending_notifications(self, ident=None):
        """UI notification polling does not prune, lock for writes or load resolved requests."""
        if ident is not None and (not isinstance(ident,str) or not re.fullmatch(r"[a-f0-9]{64}",ident)):
            raise ValueError("Invalid approval id")
        if self.path.is_symlink():raise OSError("Unsafe critical policy database")
        with closing(sqlite3.connect(self.path.absolute().as_uri()+"?mode=ro",uri=True,timeout=1)) as con:
            sql="""SELECT id,kind,changes,expires,state,created FROM forge_risk_request
                    WHERE expires>? AND state='pending'"""
            args=[time.time()]
            if ident is not None:
                sql+=" AND id=?";args.append(ident)
            rows=con.execute(sql+" ORDER BY created DESC LIMIT 100",args).fetchall()
        return {"pending":[{"id":i,"kind":k,"changes":json.loads(ch),"expires":e,"state":s,"created":created}
                            for i,k,ch,e,s,created in rows]}

    def snapshot(self):
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE");now=time.time();self._prune(con,now)
            rows=con.execute("""SELECT id,kind,changes,expires,state,created FROM forge_risk_request
               WHERE expires>? AND state IN ('pending','approved','denied','blocked')
               ORDER BY created DESC LIMIT 100""",(now,)).fetchall()
            result={"groups":self.modes(con),"restart_after_update":self._restart_enabled(con),"pending":[{"id":i,"kind":k,"changes":json.loads(ch),"expires":e,"state":s,"created":created} for i,k,ch,e,s,created in rows]}
            con.commit();return result

    def update(self,group,mode):
        if group not in GROUPS or mode not in MODES:raise ValueError("Invalid critical policy")
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            old=self.modes(con)[group]
            if old!=mode:
                self._store_modes(con,{**self.modes(con),group:mode})
                if group=="updates" and mode=="block":con.execute("UPDATE forge_update_restart SET used=1 WHERE used=0")
                for ident,kind,raw in con.execute("SELECT id,kind,changes FROM forge_risk_request WHERE state IN ('pending','approved','allowed','blocked')").fetchall():
                    if any(c["group"]==group for c in json.loads(raw)):
                        con.execute("UPDATE forge_risk_request SET state='invalidated' WHERE id=?",(ident,))
                        if kind=="plan":con.execute("UPDATE plans SET used=1 WHERE id=?",(ident,))
            con.commit()
        return self.snapshot()

    def invalidate_identity(self):
        """Close outstanding approvals and plans when the server identity changes."""
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("UPDATE forge_risk_request SET state='invalidated' WHERE state IN ('pending','approved','allowed','blocked')")
            con.execute("UPDATE plans SET used=1 WHERE used=0")
            con.execute("UPDATE forge_update_restart SET used=1 WHERE used=0")
            con.commit()

    def replace_groups(self,expected,groups):
        """Apply a portable permission profile in one transaction."""
        if any(not isinstance(value,dict) or set(value)!=set(GROUPS) or any(not isinstance(m,str) or m not in MODES for m in value.values()) for value in (expected,groups)):
            raise ValueError("Invalid permission profile")
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            current=self.modes(con)
            if expected!=current:raise ValueError("Permission policy changed; reload settings")
            changed={g for g in GROUPS if current[g]!=groups[g]}
            if changed:
                self._store_modes(con,groups)
                if groups["updates"]=="block":con.execute("UPDATE forge_update_restart SET used=1 WHERE used=0")
                for ident,kind,raw in con.execute("SELECT id,kind,changes FROM forge_risk_request WHERE state IN ('pending','approved','allowed','blocked')").fetchall():
                    if any(c["group"] in changed for c in json.loads(raw)):
                        con.execute("UPDATE forge_risk_request SET state='invalidated' WHERE id=?",(ident,))
                        if kind=="plan":con.execute("UPDATE plans SET used=1 WHERE id=?",(ident,))
            con.commit()
        return self.snapshot()

    def decide(self,key,approve):
        if not isinstance(key,str) or not HASH.fullmatch(key) or type(approve) is not bool:
            raise ValueError("Invalid approval")
        with closing(self.connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            row=con.execute("SELECT kind,changes,expires,state FROM forge_risk_request WHERE id=?",(key,)).fetchone()
            aid=con.execute("SELECT access_id FROM forge_risk_access WHERE id=?",(key,)).fetchone()
            if not row or row[2]<=time.time() or row[3]!="pending" or self._mode(con,json.loads(row[1]),aid[0] if aid else None)!="confirm":
                raise ValueError("Request is no longer awaiting approval")
            if row[0]=="plan":
                plan=con.execute("SELECT used,expires FROM plans WHERE id=?",(key,)).fetchone()
                if not plan or plan[0] or plan[1]<=time.time():raise ValueError("Plan expired or unavailable")
            con.execute("UPDATE forge_risk_request SET state=? WHERE id=?",("approved" if approve else "denied",key))
            self._record_decision(con,key,approve,time.time())
            con.commit()
        return self.snapshot()
