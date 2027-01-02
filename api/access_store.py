"""Independent, administrator-managed MCP access identities.

Only a human HA administrator can create or reveal credentials. OAuth grants
remain in the existing OAuth database; a registration alone grants no access.
"""
from contextlib import contextmanager
import re
import secrets
import sqlite3
import time
from pathlib import Path
from .oauth_admin import network_provider, _client_handle

KINDS = {"oauth", "local", "lan"}
PROVIDERS = {"chatgpt", "claude", "custom"}
MAX_ACCESSES = 64
ID = re.compile(r"[a-f0-9]{20}")

class AccessStore:
    def __init__(self, root, local_key, lan_key, seed_defaults=True):
        root = Path(root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._ha_gate=(frozenset(),False)
        self.path = root / "mcp_oauth.sqlite"
        if self.path.is_symlink(): raise ValueError("Unsafe OAuth storage")
        with self.db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS forge_accesses(
                id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL,
                provider TEXT NOT NULL, secret TEXT NOT NULL, enabled INTEGER NOT NULL,
                read_only INTEGER NOT NULL, created INTEGER NOT NULL,
                client_id TEXT UNIQUE)""")
            c.execute("CREATE TABLE IF NOT EXISTS forge_access_rebind(id TEXT PRIMARY KEY)")
            c.execute("CREATE TABLE IF NOT EXISTS forge_access_risk(access_id TEXT NOT NULL,group_name TEXT NOT NULL,mode TEXT NOT NULL,PRIMARY KEY(access_id,group_name))")
            c.execute("CREATE TABLE IF NOT EXISTS forge_access_migration(singleton INTEGER PRIMARY KEY)")
            if not c.execute("SELECT 1 FROM forge_access_migration").fetchone():
                tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if {"clients","grants"} <= tables:
                    for cid, redirects, created in c.execute("SELECT client_id,redirects,created FROM clients WHERE EXISTS (SELECT 1 FROM grants WHERE grants.client_id=clients.client_id AND kind IN ('access','refresh'))").fetchall():
                        provider=network_provider(redirects.splitlines()) or "custom"
                        label={"chatgpt":"ChatGPT","claude":"Claude","custom":"OAuth"}[provider]
                        if "forge_client_profiles" in tables:
                            profile=c.execute("SELECT label FROM forge_client_profiles WHERE client_id=?",(cid,)).fetchone()
                            if profile and profile[0]:label=profile[0]
                        c.execute("INSERT INTO forge_accesses VALUES (?,?,?,?,?,?,?,?,?)",(_client_handle(cid),label,"oauth",provider,secrets.token_hex(32),1,0,created,cid))
                for kind,key,label in (("local",local_key,"Local"),("lan",lan_key,"LAN")):
                    if key and seed_defaults:
                        c.execute("INSERT INTO forge_accesses VALUES (?,?,?,?,?,?,?,?,?)",(_client_handle("local-native" if kind=="local" else "local-lan"),label,kind,"custom",key,1,0,int(time.time()),None))
                c.execute("INSERT INTO forge_access_migration VALUES (1)")
        self.path.chmod(0o600)

    @contextmanager
    def db(self,write=True):
        if self.path.is_symlink(): raise ValueError("Unsafe OAuth storage")
        c=sqlite3.connect(self.path,timeout=5)
        try:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:c.close()

    def set_ha_gate(self,disabled_ids,all_disabled=False):
        """Publish the HA device registry gate atomically, without rewriting grants."""
        gate=(frozenset(disabled_ids),bool(all_disabled))
        changed=gate!=self._ha_gate;self._ha_gate=gate
        return changed

    def ha_disabled(self,aid):
        ids,all_disabled=self._ha_gate
        return all_disabled or aid in ids

    def inventory(self):
        with self.db(False) as c:
            grants={}
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='grants'").fetchone():
                cols={r[1] for r in c.execute("PRAGMA table_info(grants)")}
                query="SELECT DISTINCT client_id FROM grants WHERE kind IN ('access','refresh')"
                if "expires" in cols:query+=" AND expires>?"
                grants={r[0] for r in c.execute(query,(int(time.time()),) if "expires" in cols else ())}
            rows=[dict(zip(("id","label","kind","provider","enabled","read_only","created","connected","client_handle"),(*r[:4],bool(r[4]),bool(r[5]),r[6],bool(r[7] and r[7] in grants),_client_handle(r[7]) if r[7] else None))) for r in c.execute("SELECT id,label,kind,provider,enabled,read_only,created,client_id FROM forge_accesses ORDER BY created,id")]
            for row in rows:
                row["ha_disabled"]=self.ha_disabled(row["id"])
                row["effective_enabled"]=row["enabled"] and not row["ha_disabled"]
                if row["kind"]=="local" and row["id"]==_client_handle("local-native") and row["label"]=="Local":row["default_label"]="local"
                elif row["kind"]=="lan" and row["id"]==_client_handle("local-lan") and row["label"]=="LAN":row["default_label"]="lan"
            return rows

    def create(self,label,kind,provider):
        label=self.label(label)
        if kind not in KINDS or provider not in PROVIDERS or (kind!="oauth" and provider!="custom"):raise ValueError("Invalid access type")
        with self.db() as c:
            if c.execute("SELECT COUNT(*) FROM forge_accesses").fetchone()[0]>=MAX_ACCESSES:raise ValueError("Access limit")
            aid=secrets.token_hex(10)
            c.execute("INSERT INTO forge_accesses VALUES (?,?,?,?,?,?,?,?,?)",(aid,label,kind,provider,secrets.token_hex(32),1,1,int(time.time()),None))
        return {"id":aid}

    @staticmethod
    def label(value):
        if not isinstance(value,str) or not 1<=len(value.strip())<=80 or any(ord(x)<32 for x in value):raise ValueError("Invalid label")
        return value.strip()

    def reveal(self,aid):
        with self.db(False) as c:
            row=c.execute("SELECT secret FROM forge_accesses WHERE id=?",(aid,)).fetchone()
            if not row:raise ValueError("Unknown access")
            return {"secret":row[0]}

    def change(self,aid,*,label=None,enabled=None,read_only=None):
        with self.db() as c:
            row=c.execute("SELECT label,enabled,read_only FROM forge_accesses WHERE id=?",(aid,)).fetchone()
            if not row:raise ValueError("Unknown access")
            if enabled is not None and type(enabled) is not bool or read_only is not None and type(read_only) is not bool:raise ValueError("Invalid mode")
            c.execute("UPDATE forge_accesses SET label=?,enabled=?,read_only=? WHERE id=?",(self.label(label) if label is not None else row[0],int(enabled) if enabled is not None else row[1],int(read_only) if read_only is not None else row[2],aid))
        return {"id":aid}

    @staticmethod
    def _revoke(c,cid):
        if not cid:return
        c.execute("DELETE FROM grants WHERE client_id=?",(cid,))
        c.execute("DELETE FROM login_attempts WHERE login_id IN (SELECT login_id FROM logins WHERE client_id=?)",(cid,))
        c.execute("DELETE FROM logins WHERE client_id=?",(cid,))
        c.execute("DELETE FROM token_families WHERE client_id=?",(cid,))

    def reset(self,aid,action):
        if action not in {"rotate","revoke","remove"}:raise ValueError("Invalid access action")
        with self.db() as c:
            row=c.execute("SELECT client_id,kind FROM forge_accesses WHERE id=?",(aid,)).fetchone()
            if not row:raise ValueError("Unknown access")
            # A revoked bearer credential must never be recoverable.
            self._revoke(c,row[0])
            if action=="remove":
                c.execute("DELETE FROM forge_accesses WHERE id=?",(aid,))
                if row[0]:
                    for table in ("forge_client_profiles","forge_oauth_networks","forge_native_keys","forge_channel_clients","clients"):
                        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                            c.execute(f"DELETE FROM {table} WHERE client_id=?",(row[0],))
            elif action=="rotate" or row[1]!="oauth":
                c.execute("UPDATE forge_accesses SET secret=? WHERE id=?",(secrets.token_hex(32),aid))
                if row[1]=="oauth":c.execute("INSERT OR IGNORE INTO forge_access_rebind VALUES (?)",(aid,))
            if action=="remove":
                c.execute("DELETE FROM forge_access_rebind WHERE id=?",(aid,))
                c.execute("DELETE FROM forge_access_risk WHERE access_id=?",(aid,))
        return {"id":aid}

    def rotate_oauth_passwords(self):
        with self.db() as c:
            for aid,cid in c.execute("SELECT id,client_id FROM forge_accesses WHERE kind='oauth'").fetchall():
                self._revoke(c,cid)
                c.execute("INSERT OR IGNORE INTO forge_access_rebind VALUES (?)",(aid,))
                c.execute("UPDATE forge_accesses SET secret=? WHERE id=?",(secrets.token_hex(32),aid))

    def rotate_all(self):
        self.rotate_oauth_passwords()
        with self.db() as c:
            for (aid,) in c.execute("SELECT id FROM forge_accesses WHERE kind!='oauth'").fetchall():
                c.execute("UPDATE forge_accesses SET secret=? WHERE id=?",(secrets.token_hex(32),aid))

    def authenticate_key(self,kind,header):
        if not isinstance(header,str) or not re.fullmatch(r"Bearer [a-f0-9]{64}",header):return None
        with self.db(False) as c:
            for aid,key,enabled in c.execute("SELECT id,secret,enabled FROM forge_accesses WHERE kind=?",(kind,)):
                if secrets.compare_digest(header[7:],key) and enabled and not self.ha_disabled(aid):return aid
        return None

    def authenticate_oauth(self,c,cid,password):
        """Called inside the OAuth login transaction after browser nonce check."""
        if not isinstance(password,str) or not re.fullmatch(r"[a-f0-9]{64}",password):return False
        client=c.execute("SELECT redirects FROM clients WHERE client_id=?",(cid,)).fetchone()
        if not client:return False
        provider=network_provider(client[0].splitlines())
        for aid,secret,enabled,expected,bound in c.execute("SELECT id,secret,enabled,provider,client_id FROM forge_accesses WHERE kind='oauth'").fetchall():
            if not secrets.compare_digest(password,secret):continue
            if not enabled or self.ha_disabled(aid) or provider!=expected:return False
            if c.execute("SELECT 1 FROM forge_accesses WHERE client_id=? AND id!=?",(cid,aid)).fetchone():return False
            if bound and bound!=cid:
                if not c.execute("SELECT 1 FROM forge_access_rebind WHERE id=?",(aid,)).fetchone():return False
                # Preserve scoped policy and explicit custom network restriction
                # when an administrator deliberately renews a connection.
                for table in ("forge_client_profiles","forge_oauth_networks"):
                    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                        if c.execute(f"SELECT 1 FROM {table} WHERE client_id=?",(bound,)).fetchone():
                            c.execute(f"DELETE FROM {table} WHERE client_id=?",(cid,))
                            c.execute(f"UPDATE {table} SET client_id=? WHERE client_id=?",(cid,bound))
                self._revoke(c,bound)
            if c.execute("SELECT 1 FROM forge_accesses WHERE client_id=? AND id!=?",(cid,aid)).fetchone():return False
            c.execute("UPDATE forge_accesses SET client_id=? WHERE id=?",(cid,aid))
            c.execute("DELETE FROM forge_access_rebind WHERE id=?",(aid,))
            return True
        return False

    def oauth_enabled(self,c,cid):
        row=c.execute("SELECT enabled,id FROM forge_accesses WHERE kind='oauth' AND client_id=?",(cid,)).fetchone()
        return bool(row and row[0] and not self.ha_disabled(row[1]))

    def risk(self,aid):
        from .risk_policy import GROUPS,MODES
        with self.db(False) as c:
            row=c.execute("SELECT enabled,read_only FROM forge_accesses WHERE id=?",(aid,)).fetchone()
            if not row or not row[0] or row[1] or self.ha_disabled(aid):return {g:"block" for g in GROUPS}
            values=dict(c.execute("SELECT group_name,mode FROM forge_access_risk WHERE access_id=?",(aid,)))
            if any(k not in GROUPS or v not in MODES for k,v in values.items()):raise ValueError("Invalid access risk policy")
            return values

    def set_risk(self,aid,group,mode):
        from .risk_policy import GROUPS,MODES
        if group not in GROUPS or mode not in {*MODES,"inherit"}:raise ValueError("Invalid access policy")
        with self.db() as c:
            if not c.execute("SELECT 1 FROM forge_accesses WHERE id=?",(aid,)).fetchone():raise ValueError("Unknown access")
            if mode=="inherit":c.execute("DELETE FROM forge_access_risk WHERE access_id=? AND group_name=?",(aid,group))
            else:c.execute("INSERT OR REPLACE INTO forge_access_risk VALUES (?,?,?)",(aid,group,mode))
        return {"id":aid,"group":group,"mode":mode}

    def risk_settings(self):
        with self.db(False) as c:
            result={}
            for aid,group,mode in c.execute("SELECT access_id,group_name,mode FROM forge_access_risk"):
                result.setdefault(aid,{})[group]=mode
            return result
    def identity_for_write(self,aid):
        # Access IDs come only from the authenticated native gateway.
        with self.db(False) as c:
            row=c.execute("SELECT label,enabled,read_only FROM forge_accesses WHERE id=?",(aid,)).fetchone()
            if not row or not row[1] or row[2] or self.ha_disabled(aid):
                raise PermissionError("Access not permitted to write")
            return self.label(row[0])

    def policy(self,cid):
        # Local and LAN identities are access IDs; OAuth identities retain
        # their actual registration ID for existing scoped profiles.
        with self.db(False) as c:
            row=c.execute("SELECT enabled,read_only,id FROM forge_accesses WHERE (kind='oauth' AND client_id=?) OR (kind!='oauth' AND id=?)",(cid,cid)).fetchone()
            if not row or not row[0] or self.ha_disabled(row[2]):raise ValueError("Access paused or revoked")
            return {"read_only":bool(row[1]),"id":row[2]}
