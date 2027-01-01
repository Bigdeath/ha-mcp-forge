"""Local-only OAuth administration, no web dependencies."""
from pathlib import Path
import sqlite3


def revoke_all_oauth(backup_root: Path, *, clear_password_override=False) -> int:
    """Local administrative operation only. No HTTP endpoint exposes it."""
    database = backup_root / "mcp_oauth.sqlite"
    if database.is_symlink() or not database.is_file():
        raise RuntimeError("OAuth database missing or unsafe")
    from contextlib import closing
    with closing(sqlite3.connect(str(database), timeout=10, isolation_level=None)) as c:
        c.execute("BEGIN IMMEDIATE")
        tables = {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        count = c.execute("DELETE FROM grants").rowcount if "grants" in tables else 0
        if "logins" in tables:c.execute("DELETE FROM logins")
        # Also works on the previous release's schema.
        if "token_families" in tables:
            c.execute("DELETE FROM token_families")
        if "login_attempts" in tables:
            c.execute("DELETE FROM login_attempts")
        if clear_password_override and "forge_oauth_password" in tables:
            c.execute("DELETE FROM forge_oauth_password")
        c.execute("COMMIT")
    return count


def _client_handle(client_id):
    import hashlib
    return hashlib.sha256(client_id.encode()).hexdigest()[:20]


def _database(root):
    path=root/"mcp_oauth.sqlite"
    if path.is_symlink() or not path.is_file():raise RuntimeError("OAuth database unavailable")
    return path



def network_provider(redirects):
    """Classify exact registered callbacks, never client-supplied names."""
    import re
    def classify(uri):
        if uri=="https://chatgpt.com/connector_platform_oauth_redirect" or re.fullmatch(r"https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]{1,128}",uri):return "chatgpt"
        if uri=="https://claude.ai/api/mcp/auth_callback":return "claude"
        return "custom"
    kinds={classify(uri) for uri in redirects}
    return next(iter(kinds)) if len(kinds)==1 else None


NETWORK_TABLE="""CREATE TABLE IF NOT EXISTS forge_oauth_networks (
    client_id TEXT PRIMARY KEY, networks TEXT NOT NULL)"""


def validate_networks(values):
    import ipaddress
    if not isinstance(values,list) or not 1<=len(values)<=32 or any(not isinstance(v,str) or len(v)>64 for v in values):raise ValueError("Invalid source networks")
    nets=[ipaddress.ip_network(v,strict=True) for v in values]
    if any(n.prefixlen<(8 if n.version==4 else 16) or n.is_multicast or n.is_unspecified for n in nets):raise ValueError("Unsafe source network")
    return sorted(set(str(n) for n in nets))


def custom_network_allowed(c,client_id,value):
    import ipaddress,json
    try:
        addr=ipaddress.ip_address(value);addr=getattr(addr,"ipv4_mapped",None) or addr
        row=c.execute("SELECT networks FROM forge_oauth_networks WHERE client_id=?",(client_id,)).fetchone()
        if not row:return False
        return any(addr.version==n.version and addr in n for n in map(ipaddress.ip_network,validate_networks(json.loads(row[0]))))
    except (ValueError,TypeError):return False


def set_oauth_client_networks(root,handle,networks):
    from contextlib import closing
    import json,re
    if not isinstance(handle,str) or not re.fullmatch("[a-f0-9]{20}",handle):raise ValueError("Unknown client")
    networks=validate_networks(networks)
    with closing(sqlite3.connect(_database(root),timeout=10,isolation_level=None)) as c:
        c.execute("BEGIN IMMEDIATE")
        clients=[row for row in c.execute("SELECT client_id,redirects FROM clients") if _client_handle(row[0])==handle]
        if len(clients)!=1 or network_provider(clients[0][1].splitlines())!="custom":raise ValueError("Only custom client networks can be edited")
        c.execute(NETWORK_TABLE)
        c.execute("INSERT OR REPLACE INTO forge_oauth_networks VALUES (?,?)",(clients[0][0],json.dumps(networks)))
        c.commit()
    return {"client":handle,"networks":networks}


PROFILE_TABLE="""CREATE TABLE IF NOT EXISTS forge_client_profiles (
    client_id TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '', read_only INTEGER NOT NULL DEFAULT 0 CHECK(read_only IN (0,1)), entities TEXT NOT NULL DEFAULT '[]')"""


def _profile_entities(values):
    import re
    if not isinstance(values,list) or len(values)>128 or any(not isinstance(x,str) or len(x)>140 or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",x) for x in values) or len(set(values))!=len(values):raise ValueError("Invalid exact entity scope")
    return sorted(values)


def oauth_client_policy(backup_root,client_id):
    """Live policy only for authenticated OAuth registrations, never bearer secrets."""
    from contextlib import closing
    import json
    if not isinstance(client_id,str) or not client_id or client_id=="local-native":return {"read_only":False,"entities":[]}
    with closing(sqlite3.connect(_database(backup_root).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as c:
        try:row=c.execute("SELECT read_only,entities FROM forge_client_profiles WHERE client_id=?",(client_id,)).fetchone()
        except sqlite3.OperationalError as exc:
            if str(exc)=="no such table: forge_client_profiles":return {"read_only":False,"entities":[]}
            if str(exc)!="no such column: entities":raise
            # Previous Forge profile schema: preserve the old read-only flag.
            row=c.execute("SELECT read_only,'[]' FROM forge_client_profiles WHERE client_id=?",(client_id,)).fetchone()
        if not row:return {"read_only":False,"entities":[]}
        entities=_profile_entities(json.loads(row[1]))
        return {"read_only":bool(row[0]) or bool(entities),"entities":entities}


def oauth_client_read_only(backup_root,client_id):return oauth_client_policy(backup_root,client_id)["read_only"]


def set_oauth_client_profile(backup_root,handle,label,read_only,entities=None):
    from contextlib import closing
    import re,json
    if not isinstance(handle,str) or not re.fullmatch("[a-f0-9]{20}",handle) or not isinstance(label,str) or len(label)>80 or any(ord(ch)<32 or ord(ch)==127 for ch in label) or type(read_only) is not bool:raise ValueError("Invalid client profile")
    label=label.strip()
    with closing(sqlite3.connect(_database(backup_root),timeout=10,isolation_level=None)) as c:
        c.execute("BEGIN IMMEDIATE")
        clients=[row[0] for row in c.execute("SELECT client_id FROM clients") if _client_handle(row[0])==handle]
        if len(clients)!=1:raise ValueError("Unknown client")
        c.execute(PROFILE_TABLE)
        cols={r[1] for r in c.execute("PRAGMA table_info(forge_client_profiles)")}
        if "entities" not in cols:c.execute("ALTER TABLE forge_client_profiles ADD COLUMN entities TEXT NOT NULL DEFAULT '[]'")
        # Older admin UI cannot silently clear an existing scope.
        if entities is None:
            row=c.execute("SELECT entities FROM forge_client_profiles WHERE client_id=?",(clients[0],)).fetchone()
            entities=json.loads(row[0]) if row else []
        entities=_profile_entities(entities)
        if entities and not read_only:raise ValueError("An exact entity scope is read-only")
        c.execute("INSERT INTO forge_client_profiles(client_id,label,read_only,entities) VALUES (?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET label=excluded.label,read_only=excluded.read_only,entities=excluded.entities",(clients[0],label,int(read_only),json.dumps(entities)))
        # Managed access names are canonical. Keep independent access-level
        # rights unchanged: a profile change must not silently weaken them.
        if label and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_accesses'").fetchone():
            c.execute("UPDATE forge_accesses SET label=? WHERE client_id=?",(label,clients[0]))
        c.commit()
    return {"client":handle,"label":label,"read_only":read_only,"entities":entities}


def oauth_client_inventory(backup_root):
    from contextlib import closing
    from urllib.parse import urlsplit
    import time,json
    with closing(sqlite3.connect(_database(backup_root).resolve().as_uri()+"?mode=ro",uri=True,timeout=10)) as c:
        now=int(time.time())
        rows=c.execute("""SELECT c.client_id,c.redirects,c.created,
           SUM(CASE WHEN g.kind='access' AND g.expires>? THEN 1 ELSE 0 END),
           SUM(CASE WHEN g.kind='refresh' AND g.expires>? THEN 1 ELSE 0 END),
           SUM(CASE WHEN g.kind NOT IN ('access','refresh') AND g.expires>? THEN 1 ELSE 0 END) +
           (SELECT COUNT(*) FROM logins l WHERE l.client_id=c.client_id AND l.expires>?)
           FROM clients c LEFT JOIN grants g ON c.client_id=g.client_id
           GROUP BY c.client_id ORDER BY c.created DESC LIMIT 1000""",(now,now,now,now)).fetchall()
        families={}
        known={col[1] for col in c.execute("PRAGMA table_info(token_families)")}
        if {"secret_hash","client_id","family","expires","spent","resource"}<=known:
            for cid,count,unassigned in c.execute("""SELECT g.client_id,COUNT(DISTINCT f.family),SUM(CASE WHEN f.family IS NULL THEN 1 ELSE 0 END)
                FROM grants g LEFT JOIN token_families f ON g.secret_hash=f.secret_hash AND g.client_id=f.client_id AND g.resource=f.resource AND f.expires>? AND f.spent=0
                WHERE g.kind IN ('access','refresh') AND g.expires>? GROUP BY g.client_id""",(now,now)):
                families[cid]=(count,unassigned)
        roles={}
        tables={x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "forge_native_keys" in tables:roles.update({cid:"ha_forge" for (cid,) in c.execute("SELECT client_id FROM forge_native_keys")})
        if "forge_channel_clients" in tables:roles.update({cid:"ha_forge_native" for (cid,) in c.execute("SELECT client_id FROM forge_channel_clients")})
        networks={}
        if "forge_oauth_networks" in tables:networks={cid:validate_networks(json.loads(v)) for cid,v in c.execute("SELECT client_id,networks FROM forge_oauth_networks")}
        profiles={}
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_client_profiles'").fetchone():
            cols={r[1] for r in c.execute("PRAGMA table_info(forge_client_profiles)")}
            profiles={row[0]:(row[1],bool(row[2]),_profile_entities(json.loads(row[3]))) for row in c.execute("SELECT client_id,label,read_only,"+("entities" if "entities" in cols else "'[]'")+" FROM forge_client_profiles")}
    return [{"client":_client_handle(cid),"provider":urlsplit(redirects.splitlines()[0]).hostname or "unknown",
             "network_provider":network_provider(redirects.splitlines()),"networks":networks.get(cid,[]),"registered_at":created,"access_grants":a,"refresh_grants":r,"pending_grants":p,"client_kind":roles.get(cid,"oauth_client"),"session_count":families.get(cid,(0,a+r))[0],"unassigned_tokens":families.get(cid,(0,a+r))[1],"label":profiles.get(cid,("",False,[]))[0],"read_only":profiles.get(cid,("",False,[]))[1],"entities":profiles.get(cid,("",False,[]))[2]} for cid,redirects,created,a,r,p in rows]


def revoke_oauth_client(backup_root,handle):
    from contextlib import closing
    import re
    if not isinstance(handle,str) or not re.fullmatch("[a-f0-9]{20}",handle):raise ValueError("Invalid client")
    with closing(sqlite3.connect(_database(backup_root),timeout=10,isolation_level=None)) as c:
        c.execute("BEGIN IMMEDIATE")
        clients=[r[0] for r in c.execute("SELECT client_id FROM clients") if _client_handle(r[0])==handle]
        if len(clients)!=1:raise ValueError("Unknown OAuth client")
        client=clients[0]
        count=c.execute("DELETE FROM grants WHERE client_id=?",(client,)).rowcount
        c.execute("DELETE FROM login_attempts WHERE login_id IN (SELECT login_id FROM logins WHERE client_id=?)",(client,))
        c.execute("DELETE FROM logins WHERE client_id=?",(client,))
        c.execute("DELETE FROM token_families WHERE client_id=?",(client,))
        c.commit()
    return {"client":handle,"revoked_grants":count}


def remove_inactive_oauth_client(backup_root,handle):
    """Remove an explicitly selected registration only with no live grants or logins."""
    from contextlib import closing
    import re,time
    if not isinstance(handle,str) or not re.fullmatch("[a-f0-9]{20}",handle):raise ValueError("Invalid client")
    with closing(sqlite3.connect(_database(backup_root),timeout=10,isolation_level=None)) as c:
        c.execute("BEGIN IMMEDIATE")
        clients=[r[0] for r in c.execute("SELECT client_id FROM clients") if _client_handle(r[0])==handle]
        if len(clients)!=1:raise ValueError("Unknown OAuth client")
        client=clients[0];now=int(time.time())
        if any(c.execute(f"SELECT 1 FROM {table} WHERE client_id=? AND expires>? LIMIT 1",(client,now)).fetchone() for table in ("grants","logins")):
            raise ValueError("Client still has active or pending access")
        c.execute("DELETE FROM login_attempts WHERE login_id IN (SELECT login_id FROM logins WHERE client_id=?)",(client,))
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_client_profiles'").fetchone():c.execute("DELETE FROM forge_client_profiles WHERE client_id=?",(client,))
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_oauth_networks'").fetchone():c.execute("DELETE FROM forge_oauth_networks WHERE client_id=?",(client,))
        for table in ("grants","logins","token_families","forge_native_keys","forge_channel_clients","clients"):
            c.execute(f"DELETE FROM {table} WHERE client_id=?",(client,))
        c.commit()
    return {"client":handle,"removed":True}


def _password_for_connection(c,baseline):
    import hashlib,secrets
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_oauth_password'").fetchone():
        row=c.execute("SELECT baseline_hash,password FROM forge_oauth_password WHERE singleton=1").fetchone()
        if row and secrets.compare_digest(row[0],hashlib.sha256(baseline.encode()).hexdigest()):
            if not isinstance(row[1],str) or len(row[1])<32:raise RuntimeError("Invalid OAuth password")
            return row[1]
    return baseline


def effective_oauth_password(root,baseline):
    from contextlib import closing
    with closing(sqlite3.connect(_database(root).resolve().as_uri()+"?mode=ro",uri=True,timeout=10)) as c:
        return _password_for_connection(c,baseline)


def rotate_oauth_password(root,baseline,password):
    import hashlib
    from contextlib import closing
    if len(password)<32 or password==baseline:raise ValueError("Invalid OAuth password")
    with closing(sqlite3.connect(_database(root),timeout=10,isolation_level=None)) as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("CREATE TABLE IF NOT EXISTS forge_oauth_password(singleton INTEGER PRIMARY KEY CHECK(singleton=1), baseline_hash TEXT NOT NULL,password TEXT NOT NULL)")
        c.execute("INSERT OR REPLACE INTO forge_oauth_password VALUES (1,?,?)",(hashlib.sha256(baseline.encode()).hexdigest(),password))
        for table in ("grants","login_attempts","logins","token_families","failures"):c.execute("DELETE FROM "+table)
        c.commit()


def valid_additional_redirect(uri):
    """Exact HTTPS callback or fixed loopback HTTP port; no wildcard or credentials."""
    import re
    from urllib.parse import urlsplit
    if not isinstance(uri,str) or not 1<=len(uri)<=512 or any(ord(c)<33 or ord(c)>126 for c in uri) or any(c in uri for c in ("*","\\","<",">","'","\"",";")):
        return False
    try:
        p=urlsplit(uri);port=p.port
        if not p.hostname or p.username or p.password or p.query or p.fragment or not p.path.startswith("/") or p.path.startswith("//"):
            return False
        host=p.hostname
        authority=f"[{host}]" if ":" in host else host
        if port is not None:authority+=f":{port}"
        if p.netloc!=authority:return False
        if p.scheme=="https":
            return bool(re.fullmatch(r"[a-z0-9][a-z0-9.-]*",host) or host=="::1") and (port is None or 1<=port<=65535)
        return p.scheme=="http" and host in {"127.0.0.1","localhost","::1"} and port is not None and 1024<=port<=65535
    except ValueError:return False


def additional_redirect_allowed(connection,uri):
    if not valid_additional_redirect(uri):return False
    return connection.execute("SELECT 1 FROM forge_oauth_redirects WHERE uri=?",(uri,)).fetchone() is not None


def oauth_redirect_inventory(root):
    from contextlib import closing
    with closing(sqlite3.connect(_database(root).resolve().as_uri()+"?mode=ro",uri=True,timeout=10)) as c:
        return {"redirects":[x[0] for x in c.execute("SELECT uri FROM forge_oauth_redirects ORDER BY uri")]}


def oauth_redirect_change(root,uri,add):
    """Local HA admin only. Removed callbacks revoke their affected grants."""
    from contextlib import closing
    if not valid_additional_redirect(uri) or type(add) is not bool:raise ValueError("Invalid callback URI")
    from urllib.parse import urlsplit
    import re
    parsed=urlsplit(uri)
    if parsed.scheme=="https" and parsed.netloc=="chatgpt.com" and (parsed.path=="/connector_platform_oauth_redirect" or re.fullmatch(r"/connector/oauth/[A-Za-z0-9_-]{1,128}",parsed.path)):
        raise ValueError("Built-in redirect is already supported")
    with closing(sqlite3.connect(_database(root),timeout=10,isolation_level=None)) as c:
        c.execute("BEGIN IMMEDIATE")
        affected=0
        if add:
            if c.execute("SELECT count(*) FROM forge_oauth_redirects").fetchone()[0]>=32 and not additional_redirect_allowed(c,uri):
                raise ValueError("Callback limit exceeded")
            c.execute("INSERT OR IGNORE INTO forge_oauth_redirects VALUES (?)",(uri,))
        else:
            if c.execute("DELETE FROM forge_oauth_redirects WHERE uri=?",(uri,)).rowcount!=1:
                raise ValueError("Additional redirect not found")
            for client,redirects in c.execute("SELECT client_id,redirects FROM clients").fetchall():
                if uri not in redirects.splitlines():continue
                affected+=c.execute("DELETE FROM grants WHERE client_id=?",(client,)).rowcount
                c.execute("DELETE FROM login_attempts WHERE login_id IN (SELECT login_id FROM logins WHERE client_id=?)",(client,))
                c.execute("DELETE FROM logins WHERE client_id=?",(client,))
                c.execute("DELETE FROM token_families WHERE client_id=?",(client,))
        result=[x[0] for x in c.execute("SELECT uri FROM forge_oauth_redirects ORDER BY uri")]
        c.commit()
    return {"redirects":result,"revoked_grants":affected}
