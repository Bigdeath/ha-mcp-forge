"""Access separation, legacy preservation, and exact credential rebinding."""
import sqlite3,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from api.access_store import AccessStore
from api.oauth_admin import _client_handle
with tempfile.TemporaryDirectory() as work:
    root=Path(work);db=root/"mcp_oauth.sqlite"
    with sqlite3.connect(db) as c:
        c.executescript("""
        CREATE TABLE clients(client_id TEXT PRIMARY KEY, redirects TEXT, created INTEGER);
        CREATE TABLE grants(secret_hash TEXT PRIMARY KEY,kind TEXT,client_id TEXT);
        CREATE TABLE logins(login_id TEXT PRIMARY KEY,client_id TEXT);
        CREATE TABLE login_attempts(login_id TEXT PRIMARY KEY);
        CREATE TABLE token_families(client_id TEXT);
        CREATE TABLE forge_client_profiles(client_id TEXT PRIMARY KEY,label TEXT,read_only INTEGER,entities TEXT);
        CREATE TABLE forge_oauth_networks(client_id TEXT PRIMARY KEY,networks TEXT);
        INSERT INTO clients VALUES ('old','https://chatgpt.com/connector_platform_oauth_redirect',1);
        INSERT INTO grants VALUES ('grant','access','old');
        INSERT INTO forge_client_profiles VALUES('old','Existing access',1,'["sensor.fixture"]');
        INSERT INTO clients VALUES ('unapproved','https://chatgpt.com/connector_platform_oauth_redirect',1);
        INSERT INTO clients VALUES ('claude','https://claude.ai/api/mcp/auth_callback',1);
        INSERT INTO clients VALUES ('new','https://chatgpt.com/connector_platform_oauth_redirect',1);
        """)
    manager=AccessStore(root,"a"*64,"b"*64)
    old=_client_handle("old")
    assert len(manager.inventory())==3
    defaults={a["kind"]:a.get("default_label") for a in manager.inventory()}
    assert defaults=={"oauth":None,"local":"local","lan":"lan"}
    assert {a["id"] for a in manager.inventory()}=={old,_client_handle("local-native"),_client_handle("local-lan")}
    assert manager.authenticate_key("local","Bearer "+"a"*64)==_client_handle("local-native")
    assert manager.authenticate_key("lan","Bearer "+"a"*64) is None
    aid=manager.create("Named Claude","oauth","claude")["id"]
    key=manager.reveal(aid)["secret"]
    for invalid in ("é"*64, "x"*64, "fixture' OR 'x'='x", "a"*63, "a"*65):
        assert not manager.authenticate_oauth(None,"claude",invalid)
    with manager.db() as c:
        assert manager.oauth_enabled(c,"old") and not manager.oauth_enabled(c,"unapproved")
        assert not manager.authenticate_oauth(c,"new",key)
        assert manager.authenticate_oauth(c,"claude",key)
        assert manager.oauth_enabled(c,"claude")
    assert manager.policy("claude")["read_only"]
    manager.change(aid,enabled=False,read_only=False)
    with manager.db() as c:
        assert not manager.oauth_enabled(c,"claude") and manager.oauth_enabled(c,"old")
        assert not manager.authenticate_oauth(c,"claude",key)
    manager.change(aid,enabled=True)
    assert not manager.policy("claude")["read_only"]
    local=manager.create("Named local","local","custom")["id"]
    local_key=manager.reveal(local)["secret"]
    assert manager.authenticate_key("local","Bearer "+local_key)==local
    assert manager.policy(local)["read_only"]
    # HA registry disable is an independent, effective gate for every access kind.
    legacy_lan=_client_handle("local-lan")
    manager.set_ha_gate({local,legacy_lan,old})
    assert manager.authenticate_key("local","Bearer "+local_key) is None
    assert manager.authenticate_key("lan","Bearer "+"b"*64) is None
    assert manager.authenticate_key("local","Bearer "+"a"*64)==_client_handle("local-native")
    disabled_oauth_password=manager.reveal(old)["secret"]
    with manager.db() as c:
        assert not manager.oauth_enabled(c,"old")
        assert not manager.authenticate_oauth(c,"old",disabled_oauth_password)
    rows={a["id"]:a for a in manager.inventory()}
    assert rows[local]["enabled"] and rows[local]["ha_disabled"] and not rows[local]["effective_enabled"]
    for identity in (local,"old"):
        try:manager.policy(identity)
        except ValueError:pass
        else:raise AssertionError("HA-disabled access authorized")
    assert all(mode=="block" for mode in manager.risk(local).values())
    manager.set_ha_gate(())
    assert manager.authenticate_key("local","Bearer "+local_key)==local
    manager.change(local,enabled=False);manager.set_ha_gate({local});manager.set_ha_gate(())
    assert manager.authenticate_key("local","Bearer "+local_key) is None
    manager.change(local,enabled=True)
    manager.set_ha_gate((),True)
    assert manager.authenticate_key("local","Bearer "+local_key) is None
    manager.set_ha_gate(())
    manager.reset(local,"rotate")
    assert manager.authenticate_key("local","Bearer "+local_key) is None
    assert manager.authenticate_key("local","Bearer "+"a"*64)
    manager.reset(old,"rotate")
    secret=manager.reveal(old)["secret"]
    with manager.db() as c:
        assert not c.execute("SELECT 1 FROM grants WHERE client_id='old'").fetchone()
        assert manager.authenticate_oauth(c,"new",secret)
        assert c.execute("SELECT read_only,entities FROM forge_client_profiles WHERE client_id='new'").fetchone()==(1,'["sensor.fixture"]')
        assert not manager.oauth_enabled(c,"old") and manager.oauth_enabled(c,"new")
        assert not manager.authenticate_oauth(c,"unapproved",secret)
    manager.reset(old,"remove")
    with manager.db() as c:assert not manager.oauth_enabled(c,"new")
    assert AccessStore(root,"c"*64,"d"*64).authenticate_key("local","Bearer "+"a"*64)
    assert not any("secret" in a for a in manager.inventory())
print("PASS: verified migration, client/password separation, paused grants, local keys, exact profile preservation after credential rotation and restart")

# A per-access rule can restrict but never weaken the shared policy. An
# administrator's local decision still sees the request's original access.
from api.risk_policy import RiskPolicy,ACCESS_ID
with tempfile.TemporaryDirectory() as work:
    root=Path(work)/"backups";manager=AccessStore(root,"a"*64,"b"*64)
    aid=manager.create("Restricted","local","custom")["id"]
    manager.change(aid,read_only=False)
    policy=RiskPolicy(root);policy.access_policy=manager.risk
    policy.set_mode("restart","allow") if hasattr(policy,"set_mode") else None
    with policy.connect() as c:
        rules=policy.modes(c);rules["restart"]="allow";policy._store_modes(c,rules)
    manager.set_risk(aid,"restart","confirm")
    token=ACCESS_ID.set(aid);changes=[{"group":"restart","kind":"ha_restart","targets":[]}]
    try:
        # Use a normal classified request; exact content remains bound.
        plan=policy.check("fixture","actor","access-restart","integration",{},changes)
        assert plan["state"]=="pending",plan
    finally:ACCESS_ID.reset(token)
    policy.decide(plan["id"],True)
    manager.set_risk(aid,"restart","block")
    token=ACCESS_ID.set(aid)
    try:assert not policy.claim("fixture","actor","access-restart","integration",{},changes)
    finally:ACCESS_ID.reset(token)
    manager.set_risk(aid,"restart","allow")
    with policy.connect() as c:
        rules=policy.modes(c);rules["restart"]="block";policy._store_modes(c,rules)
    token=ACCESS_ID.set(aid)
    try:assert policy.policy_modes()["restart"]=="block"
    finally:ACCESS_ID.reset(token)
print("PASS: per-access critical restrictions, precise local administrator decision, live policy recheck, no relaxation of shared deny")

# Fresh native installations require explicit access creation; old credentials are
# still migrated by default and a reload never re-seeds the new installation.
with tempfile.TemporaryDirectory() as work:
    fresh=AccessStore(work,"a"*64,"b"*64,False)
    assert not fresh.inventory()
    assert fresh.authenticate_key("local","Bearer "+"a"*64) is None
    assert fresh.authenticate_key("lan","Bearer "+"b"*64) is None
    aid=fresh.create("Local","local","custom")["id"]
    assert not fresh.inventory()[0].get("default_label"),"A user-defined name must not be translated"
    assert fresh.authenticate_key("local","Bearer "+fresh.reveal(aid)["secret"])==aid
    assert len(AccessStore(work,"a"*64,"b"*64).inventory())==1
print("PASS: manual access creation on fresh installs, original user labels, no reseeding")
