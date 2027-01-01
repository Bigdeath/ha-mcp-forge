"""Single-owner OAuth 2.1 / PKCE bridge for the private Home Assistant MCP service.

Only supported exact OAuth redirect patterns and explicitly configured callbacks may register.
Tokens and authorization codes are opaque, stored hashed, and scoped to /mcp.
SQLite sits under the existing persistent BACKUP_ROOT; no second container.
"""
from __future__ import annotations

if __package__:
    from .settings import settings as instance_settings
else:
    from settings import settings as instance_settings


import base64
import hashlib
import ipaddress
import html
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse, urlencode, parse_qsl

from anyio import CapacityLimiter, to_thread
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

if __package__:
    from .oauth_admin import revoke_all_oauth, _password_for_connection
else:
    from oauth_admin import revoke_all_oauth, _password_for_connection

SCOPES = frozenset({"ha:read", "ha:write"})
PKCE_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
CODE_TTL = 120
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400
LOGIN_TTL = 300
INACTIVE_CLIENT_TTL = 90 * 86400
MAX_OAUTH_BODY = 8192
OAUTH_DB_WORKERS = 4
MAX_CLIENTS = 1000
MAX_LOGINS = 256
MAX_CLIENT_LOGINS = 8
MAX_LOGIN_ATTEMPTS = 5
MAX_GLOBAL_FAILURES = 60
MAX_LIVE_FAMILY_RECORDS = 4096
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{64}$")


async def read_limited_body(request: Request, limit: int) -> bytes:
    """Count actual streamed bytes, not just an untrusted Content-Length."""
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,12}", length):
            raise HTTPException(400, "Invalid Content-Length")
        if int(length) > limit:
            raise HTTPException(413, "Request too large")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, "Request too large")
        data.extend(chunk)
    return bytes(data)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate request parameter")
        result[key] = value
    return result


def strict_json(raw):
    def reject_constant(value):
        raise ValueError("Invalid JSON constant")
    result = json.loads(raw, object_pairs_hook=_unique_pairs,
                        parse_constant=reject_constant)
    # Reject non-finite numbers (including exponent overflow) and lone
    # Unicode surrogates before they reach hashing or response serialization.
    json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return result


def _oauth_parameters(raw: bytes):
    """Reject ambiguous encoding and duplicate parameters before authentication."""
    if len(raw) > MAX_OAUTH_BODY or re.search(rb"%(?![0-9a-fA-F]{2})", raw):
        raise ValueError("Invalid OAuth parameter encoding")
    return _unique_pairs(parse_qsl(raw.decode("utf-8"), keep_blank_values=True,
                                   strict_parsing=True, max_num_fields=24, errors="strict"))


async def oauth_form(request):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Expected URL-encoded form")
    raw = await read_limited_body(request, MAX_OAUTH_BODY)
    try:
        return _oauth_parameters(raw)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Invalid form") from exc



def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _rand() -> str:
    return secrets.token_urlsafe(48)


def _redirect_allowed(uri: str) -> bool:
    try:
        if len(uri) > 512 or any(ord(ch) < 33 or ord(ch) > 126 for ch in uri):
            return False
        p = urlparse(uri)
    except ValueError:
        return False
    if p.scheme != "https" or p.netloc != "chatgpt.com" or p.query or p.fragment or p.username or p.password:
        return False
    return p.path == "/connector_platform_oauth_redirect" or bool(
        re.fullmatch(r"/connector/oauth/[A-Za-z0-9_-]{1,128}", p.path)
    )


def _forge_callback(uri: str) -> str:
    if not uri:
        return ""
    if not re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?/api/ha_mcp_forge/oauth/callback", uri) or len(uri) > 512:
        raise RuntimeError("Invalid MCP_FORGE_CALLBACK_URI")
    p = urlparse(uri)
    if p.port is not None and not 1 <= p.port <= 65535:
        raise RuntimeError("Invalid MCP_FORGE_CALLBACK_URI port")
    return uri


def _brand_data(name, mime):
    """Load only committed static branding; never fetch URLs or user files."""
    try:
        data = (Path(__file__).parent / name).read_bytes()
        if len(data) > 512 * 1024:
            return ""
        return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    except OSError:
        return ""


_LOGIN_ICON = _brand_data("forge-icon.png", "image/png")
_LOGIN_MASCOT = _brand_data("forge-mascot.webp", "image/webp")


_LOGIN_STYLE = """
:root{color-scheme:light dark;--bg:#edf3f7;--card:#fff;--text:#14222c;--muted:#526773;--line:#d8e2e8;--accent:#007b9e;--accent-contrast:#fff;--pill:#e7f5fa;--error:#a52020}
@media(prefers-color-scheme:dark){:root{--bg:#101820;--card:#1b2731;--text:#eef5f8;--muted:#afc2ce;--line:#354754;--accent:#32a9c8;--accent-contrast:#0c202a;--pill:#183b49;--error:#ff9898}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;background:radial-gradient(ellipse at top,var(--pill),transparent 65%),var(--bg);color:var(--text);font:16px/1.5 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}main{width:min(100%,910px)}.login-layout{display:grid;grid-template-columns:minmax(0,480px) minmax(0,1fr);align-items:stretch;gap:14px}.login-art{align-self:center;overflow:hidden}.login-art img{width:100%;height:auto;display:block;aspect-ratio:1;object-fit:contain}.brand-icon{width:44px;height:44px;object-fit:contain;border-radius:10px;display:block}.login-layout.no-art{grid-template-columns:minmax(0,480px);justify-content:center}@media(max-width:740px){main{max-width:480px}.login-layout{display:block}.login-art{display:none}}.card{padding:30px;background:var(--card);border:1px solid var(--line);border-radius:20px;box-shadow:0 12px 40px #0001}.brand{display:flex;align-items:center;gap:12px;font-size:17px;font-weight:650;letter-spacing:.01em}.mark{width:38px;height:38px;border-radius:12px;background:var(--accent);display:grid;place-items:center;color:var(--accent-contrast);font-weight:750;letter-spacing:-.08em}.eyebrow{font-size:12px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);margin:26px 0 4px}h1{font-size:26px;line-height:1.2;margin:0 0 10px;overflow-wrap:anywhere}p{margin:8px 0 16px}.muted{color:var(--muted);font-size:14px}.identity{display:grid;gap:9px;padding:14px;margin:18px 0;background:var(--bg);border-radius:12px}.identity div{display:grid;grid-template-columns:104px minmax(0,1fr);gap:8px;font-size:14px}.identity dt{color:var(--muted)}.identity dd{margin:0;font-weight:600;overflow-wrap:anywhere}.scopes{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 20px}.pill{display:inline-flex;background:var(--pill);color:var(--text);border-radius:20px;padding:5px 10px;font-size:13px;font-weight:600}label{display:block;font-weight:600;font-size:14px}input[type=password]{display:block;width:100%;margin-top:7px;padding:13px 14px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--text);font:inherit}input:focus-visible,button:focus-visible{outline:2px solid var(--accent);outline-offset:3px}button{width:100%;margin-top:18px;border:0;border-radius:10px;background:var(--accent);color:var(--accent-contrast);font:inherit;font-weight:650;padding:13px 14px;cursor:pointer}button:hover{filter:brightness(.94)}.foot{font-size:12px;color:var(--muted);text-align:center;margin:14px 0 0}.notice{border-left:3px solid var(--error);background:var(--bg);border-radius:8px;color:var(--error);padding:10px 12px;margin:14px 0;font-size:14px}@media(max-width:480px){body{padding:12px;place-items:start center}.card{padding:22px;border-radius:16px}h1{font-size:23px}.identity div{grid-template-columns:85px minmax(0,1fr)}}
"""
_LOGIN_STYLE_HASH=base64.b64encode(hashlib.sha256(_LOGIN_STYLE.encode("utf-8")).digest()).decode("ascii")


def _login_language(header: str):
    # Honor the browser preference without taking language from OAuth query/state.
    candidates=[]
    for index, value in enumerate(header[:512].split(",")):
        lang,*params=value.strip().lower().split(";")
        quality=1.0
        for param in params:
            if param.strip().startswith("q="):
                try:quality=float(param.strip()[2:])
                except ValueError:quality=0
        if lang.split("-")[0] in {"de","en"} and 0<quality<=1:candidates.append((quality,-index,lang.split("-")[0]))
    return max(candidates)[2] if candidates else "en"


def _oauth_login_html(*,language,login_id,redirect,authorize_path,form_origin,server_id,requested,failed=False,strict_password=False):
    de=language=="de"
    tr=(lambda a,b:a if de else b)
    esc=lambda v:html.escape(str(v),quote=True)
    client=urlparse(redirect).hostname or tr("KI-Client","AI client")
    write=bool({"ha:write","forge:native-write"}&set(requested))
    scope_badges=f"<span class='pill'>{tr('Lesen','Read')}</span>"+(f"<span class='pill'>{tr('Schreiben','Write')}</span>" if write else "")
    explanation=tr("Der Client darf Daten lesen und Änderungen anfragen. Deine konfigurierten Berechtigungen bleiben wirksam.","The client may read data and request changes. Your configured permissions remain in effect.") if write else tr("Der Client darf Daten lesen, aber keine Änderungen über diese Freigabe ausführen.","The client may read data but cannot make changes using this grant.")
    warning=f"<p class='notice' role='alert'>{tr('Das OAuth-Anmeldepasswort wurde nicht akzeptiert. Prüfe es und versuche es erneut.','The OAuth login password was not accepted. Check it and try again.')}</p>" if failed else ""
    mark = f"<img class='brand-icon' src='{_LOGIN_ICON}' width='44' height='44' alt=''>" if _LOGIN_ICON else "<span class='mark' aria-hidden='true'>F</span>"
    artwork = f"<aside class='login-art' aria-hidden='true'><img src='{_LOGIN_MASCOT}' width='1024' height='1024' alt=''></aside>" if _LOGIN_MASCOT else ""
    layout = "login-layout" if artwork else "login-layout no-art"
    password_attrs = " minlength='64' maxlength='64' pattern='[0-9a-f]{64}'" if strict_password else ""

    body=(f"<!doctype html><html lang='{language}'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
          f"<title>HA MCP Forge · {tr('Anmelden','Sign in')}</title><style>{_LOGIN_STYLE}</style></head><body><main><div class='{layout}'><section class='card'>"
          f"<div class='brand'>{mark}HA MCP Forge</div>"
          f"<p class='eyebrow'>{tr('Verbindungsanfrage','Connection request')}</p><h1>{tr('Zugriff auf Home Assistant erlauben','Allow access to Home Assistant')}</h1>"
          f"<p class='muted'>{explanation}</p><dl class='identity'><div><dt>{tr('Client','Client')}</dt><dd>{esc(client)}</dd></div><div><dt>{tr('Server','Server')}</dt><dd>{esc(server_id)}</dd></div></dl>"
          f"<div class='scopes'>{scope_badges}</div>{warning}<form action='{esc(authorize_path)}' method='post'>"
          f"<input type='hidden' name='login_id' value='{esc(login_id)}'><label for='forge-password'>{tr('OAuth-Anmeldepasswort','OAuth login password')}</label>"
          f"<input id='forge-password' type='password' name='password' autocomplete='off' required autofocus{password_attrs}>"
          f"<p class='muted'>{tr('Du findest das OAuth-Anmeldepasswort in HA MCP Forge → Einrichtung → Zugänge. Verwende nicht dein Home-Assistant-Passwort.','Find the OAuth login password in HA MCP Forge → Setup → Access. Do not enter your Home Assistant password.')}</p>"
          f"<button type='submit'>{tr('Zugriff erlauben','Allow access')}</button></form></section>{artwork}</div>"
          f"<p class='foot'>{tr('Schließe dieses Fenster, wenn du die Verbindung nicht selbst gestartet hast.','Close this window if you did not initiate the connection.')}</p></main></body></html>")
    return HTMLResponse(body,status_code=403 if failed else 200,headers={"Cache-Control":"no-store","Content-Language":language,"Vary":"Accept-Language",
        "Content-Security-Policy":f"default-src 'none'; style-src 'sha256-{_LOGIN_STYLE_HASH}'; img-src data:; form-action 'self' {form_origin}; base-uri 'none'; frame-ancestors 'none'",
        "X-Frame-Options":"DENY","Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff"})


def register_oauth(app, api_key: str, original_authorize, backup_root: Path, *, public_prefix=""):
    """Returns a separate /mcp authorization dependency; REST retains original bearer auth."""
    if public_prefix not in ("","/api/ha_mcp_forge"):
        raise ValueError("Invalid public prefix")
    origin = instance_settings.get("MCP_PUBLIC_ORIGIN", "").rstrip("/")
    secret = instance_settings.get("MCP_OAUTH_LOGIN_SECRET", "")
    native_access = instance_settings.get("MCP_FORGE_NATIVE_KEY", "")
    if public_prefix and (native_access or instance_settings.get("MCP_FORGE_CALLBACK_URI")):
        raise ValueError("Native host must not inherit Docker client credentials")
    if public_prefix and not origin:
        async def unavailable():
            raise HTTPException(503,"External OAuth is disabled")
        return unavailable
    if not origin and not secret and not native_access:
        return original_authorize
    parsed = urlparse(origin)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or parsed.username or parsed.password
            or parsed.netloc != parsed.hostname and not (
                parsed.port and parsed.netloc == f"{parsed.hostname}:{parsed.port}")):
        raise RuntimeError("MCP_PUBLIC_ORIGIN must be a canonical HTTPS origin")
    if len(secret) < 32 or secrets.compare_digest(secret.encode(), api_key.encode()):
        raise RuntimeError("MCP_OAUTH_LOGIN_SECRET must be an independent secret >=32 chars")

    if __package__:
        from .forge_writes import valid_key, read_policy
    else:
        from forge_writes import valid_key, read_policy
    native_policy = backup_root.parent / "forge-writes.json"
    # Persist a marker instead of ha:write so a downgrade to a backend
    # without native proof verification cannot treat this grant as a write grant.
    native_marker = "ha:read forge:native-write"
    forge_callback = _forge_callback(instance_settings.get("MCP_FORGE_CALLBACK_URI", ""))
    if native_access and (not forge_callback or not valid_key(native_access)
                          or native_access in (api_key, secret)):
        raise RuntimeError("Invalid native Forge channel configuration")

    def native_channel(request, suffix):
        # A separate exact route and key, independent of OAuth and write proofs.
        # Never treat a supplied header as evidence that the peer is local.
        native = request.url.path == "/forge-native" + suffix
        keys = request.headers.getlist("x-forge-native-key")
        if native:
            if (not native_access or len(keys) != 1 or not valid_key(keys[0])
                    or not secrets.compare_digest(keys[0], native_access)):
                raise HTTPException(403, "Native Forge channel unavailable")
        elif keys:
            raise HTTPException(403, "Native key not accepted on public route")
        return native

    if __package__:
        from .oauth_admin import valid_additional_redirect,additional_redirect_allowed,network_provider,custom_network_allowed,NETWORK_TABLE
    else:
        from oauth_admin import valid_additional_redirect,additional_redirect_allowed,network_provider,custom_network_allowed,NETWORK_TABLE

    def redirect_syntax(uri):
        return (public_prefix and uri=="https://claude.ai/api/mcp/auth_callback") or _redirect_allowed(uri) or bool(forge_callback and uri==forge_callback) or valid_additional_redirect(uri)

    def allowed_redirect(uri,c):
        return (public_prefix and uri=="https://claude.ai/api/mcp/auth_callback") or _redirect_allowed(uri) or bool(forge_callback and uri==forge_callback) or additional_redirect_allowed(c,uri)
    def redirect_origin(uri):
        parsed=urlparse(uri)
        return parsed.scheme+"://"+parsed.netloc

    issuer=origin+public_prefix
    resource=issuer+"/mcp"
    protected_path="/.well-known/oauth-protected-resource"+(public_prefix+"/mcp" if public_prefix else "")
    issuer_path="/.well-known/oauth-authorization-server"+public_prefix
    metadata_url=origin+protected_path
    authorize_path=public_prefix+"/oauth/authorize"
    database = backup_root / "mcp_oauth.sqlite"
    database.parent.mkdir(parents=True, exist_ok=True)
    if database.is_symlink():
        raise RuntimeError("OAuth database may not be a symlink")
    database.touch(mode=0o600, exist_ok=True)
    if database.stat().st_mode & 0o7777 != 0o600:
        os.chmod(database, 0o600)

    @contextmanager
    def db():
        con = sqlite3.connect(str(database), timeout=10, isolation_level=None)
        try:
            con.execute("PRAGMA busy_timeout=10000")
            yield con
        finally:
            con.close()

    with db() as c:
        c.executescript("""
            CREATE TABLE IF NOT EXISTS forge_oauth_redirects (uri TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS clients (
              client_id TEXT PRIMARY KEY, redirects TEXT NOT NULL, created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS logins (
              login_id TEXT PRIMARY KEY, nonce_hash TEXT NOT NULL, client_id TEXT NOT NULL,
              redirect_uri TEXT NOT NULL, challenge TEXT NOT NULL, scope TEXT NOT NULL,
              state TEXT NOT NULL, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS grants (
              secret_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL,
              redirect_uri TEXT NOT NULL, verifier_hash TEXT NOT NULL, scope TEXT NOT NULL,
              resource TEXT NOT NULL, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS failures (timestamp INTEGER NOT NULL);
        """)
        # Keep original table column counts: a rollback to v4.1.1 still uses
        # positional INSERT statements. New metadata lives in side tables.
        c.executescript("""
            CREATE TABLE IF NOT EXISTS forge_native_keys (
              client_id TEXT PRIMARY KEY, signing_key TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS forge_channel_clients (
              client_id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS login_attempts (
              login_id TEXT PRIMARY KEY, attempts INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS token_families (
              secret_hash TEXT PRIMARY KEY, family TEXT NOT NULL,
              client_id TEXT NOT NULL, resource TEXT NOT NULL,
              expires INTEGER NOT NULL, spent INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS token_families_family ON token_families(family);
            CREATE INDEX IF NOT EXISTS grants_client ON grants(client_id);
            CREATE INDEX IF NOT EXISTS logins_client ON logins(client_id);
        """)

    if public_prefix:
        with db() as c:c.execute(NETWORK_TABLE)

    def network_check(c,redirects,client_id,value):
        if not public_prefix:return True
        policy=getattr(app.state,"client_networks",None)
        provider=network_provider(redirects)
        if provider in ("chatgpt","claude"):return policy is not None and policy.allowed(provider,value)
        return provider=="custom" and custom_network_allowed(c,client_id,value)

    def trim(c):
        now = int(time.time())
        c.execute("DELETE FROM logins WHERE expires < ?", (now,))
        c.execute("DELETE FROM grants WHERE expires < ?", (now,))
        c.execute("DELETE FROM failures WHERE timestamp < ?", (now - 600,))
        c.execute("DELETE FROM login_attempts WHERE login_id NOT IN (SELECT login_id FROM logins)")
        c.execute("DELETE FROM token_families WHERE expires<=? OR (spent=0 AND secret_hash NOT IN (SELECT secret_hash FROM grants))", (now,))
        # Never expire a registration with a live grant or pending login.
        c.execute("DELETE FROM clients WHERE created < ? AND NOT EXISTS "
                  "(SELECT 1 FROM grants WHERE grants.client_id=clients.client_id) "
                  "AND NOT EXISTS (SELECT 1 FROM logins WHERE logins.client_id=clients.client_id)",
                  (now - INACTIVE_CLIENT_TTL,))
        if public_prefix:c.execute("DELETE FROM forge_oauth_networks WHERE client_id NOT IN (SELECT client_id FROM clients)")
        c.execute("DELETE FROM forge_native_keys WHERE client_id NOT IN (SELECT client_id FROM clients)")
        c.execute("DELETE FROM forge_channel_clients WHERE client_id NOT IN (SELECT client_id FROM clients)")

    def error(code, desc=None, status=400):
        result = {"error": code}
        if desc:
            result["error_description"] = desc
        return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})

    # SQLite can wait for a busy database for up to ten seconds. Keep those
    # waits off the event loop and use a separate bounded worker budget, so
    # OAuth traffic cannot monopolize the normal REST worker pool.
    db_limiter = CapacityLimiter(OAUTH_DB_WORKERS)

    async def db_call(operation, *args):
        return await to_thread.run_sync(operation, *args, limiter=db_limiter)

    async def oauth_db_call(operation, *args):
        try:
            return await db_call(operation, *args)
        except sqlite3.Error:
            # Do not expose paths, statements, tokens or passwords.
            return error("temporarily_unavailable", "OAuth storage unavailable", 503)

    router = APIRouter(include_in_schema=False)

    @router.get(protected_path)
    async def protected_metadata():
        return {"resource": resource, "authorization_servers": [issuer],
                "scopes_supported": sorted(SCOPES)}

    if not public_prefix:router.add_api_route("/.well-known/oauth-protected-resource/mcp",protected_metadata,methods=["GET"])
    @router.get(issuer_path)
    async def issuer_metadata():
        return {
            "issuer": issuer,
            "authorization_endpoint": issuer + "/oauth/authorize",
            "token_endpoint": issuer + "/oauth/token",
            "registration_endpoint": issuer + "/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": sorted(SCOPES),
            "authorization_response_iss_parameter_supported": False,
        }

    @router.post(public_prefix+"/oauth/register")
    async def register_client(request: Request):
        native = native_channel(request, "/oauth/register")
        try:
            data = strict_json(await read_limited_body(request, MAX_OAUTH_BODY))
        except HTTPException as exc:
            return error("invalid_client_metadata", status=exc.status_code)
        except (ValueError, RecursionError):
            return error("invalid_client_metadata")
        if not isinstance(data, dict):
            return error("invalid_client_metadata")
        redirects = data.get("redirect_uris")
        grant_types = data.get("grant_types", ["authorization_code"])
        response_types = data.get("response_types", ["code"])
        if response_types != ["code"]:
            return error("invalid_client_metadata")
        if (not isinstance(grant_types, list) or not all(isinstance(x, str) for x in grant_types)
                or not set(grant_types) <= {"authorization_code", "refresh_token"}):
            return error("invalid_client_metadata")
        if (not isinstance(redirects, list) or not (1 <= len(redirects) <= 5)
                or not all(isinstance(u, str) and redirect_syntax(u) for u in redirects)
                or (forge_callback and forge_callback in redirects and redirects != [forge_callback])
                or data.get("token_endpoint_auth_method", "none") != "none"
                or "authorization_code" not in grant_types):
            return error("invalid_client_metadata")
        # A local channel must never mint credentials for a public client.
        if (native or native_access) and native != bool(forge_callback and redirects == [forge_callback]):
            return error("invalid_client_metadata")
        key = data.get("forge_write_key")
        if "forge_write_key" in data and (not forge_callback or redirects != [forge_callback]
                                         or not valid_key(key) or key == native_access or not read_policy(native_policy)["tools"]):
            return error("invalid_client_metadata")
        return await oauth_db_call(register_validated_client, redirects, key, native, request.headers.get("x-forge-verified-peer",""))

    def register_validated_client(redirects, key, native, address):
        client_id = _rand()
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            trim(c)
            if not all(allowed_redirect(uri,c) for uri in redirects):
                c.execute("ROLLBACK");return error("invalid_client_metadata")
            if public_prefix:
                provider=network_provider(redirects)
                if provider is None:
                    c.execute("ROLLBACK");return error("invalid_client_metadata")
                if provider!="custom" and not network_check(c,redirects,client_id,address):
                    c.execute("ROLLBACK");return error("access_denied","Client network not allowed or unavailable",403)
                if provider=="custom":
                    try:
                        addr=ipaddress.ip_address(address)
                        if addr.is_unspecified or addr.is_multicast or getattr(addr,"scope_id",None):raise ValueError()
                        network=str(ipaddress.ip_network(addr))
                    except ValueError:
                        c.execute("ROLLBACK");return error("access_denied","Client network unavailable",403)
                    c.execute("INSERT INTO forge_oauth_networks VALUES (?,?)",(client_id,json.dumps([network])))
            # Serialize quota checks with inserts.
            recent = c.execute("SELECT COUNT(*) FROM clients WHERE created > ?",
                               (int(time.time()) - 3600,)).fetchone()[0]
            if recent >= 50 or c.execute("SELECT COUNT(*) FROM clients").fetchone()[0] >= MAX_CLIENTS:
                c.execute("ROLLBACK")
                return error("temporarily_unavailable", "Registration limit exceeded", 429)
            c.execute("INSERT INTO clients VALUES (?,?,?)",
                      (client_id, "\n".join(redirects), int(time.time())))
            if key is not None:
                c.execute("INSERT INTO forge_native_keys VALUES (?,?)", (client_id, key))
            if native:
                c.execute("INSERT INTO forge_channel_clients VALUES (?)", (client_id,))
            c.execute("COMMIT")
        return JSONResponse({"client_id": client_id, "client_id_issued_at": int(time.time()),
                             "redirect_uris": redirects, "token_endpoint_auth_method": "none",
                             "grant_types": ["authorization_code", "refresh_token"],
                             "response_types": ["code"]}, status_code=201,
                            headers={"Cache-Control": "no-store"})

    @router.get(public_prefix+"/oauth/authorize")
    async def authorize_page(request: Request):
        if len(request.scope.get("query_string", b"")) > MAX_OAUTH_BODY:
            return error("invalid_request", status=413)
        try:
            q = _oauth_parameters(request.scope.get("query_string", b""))
        except (ValueError, UnicodeError):
            return error("invalid_request")
        client_id, redirect = q.get("client_id", ""), q.get("redirect_uri", "")
        challenge, method = q.get("code_challenge", ""), q.get("code_challenge_method", "")
        scope = q.get("scope", "ha:read ha:write")
        requested = set(scope.split())
        state = q.get("state", "")
        if not TOKEN_RE.fullmatch(client_id):
            return error("invalid_client")
        if (q.get("response_type") != "code" or not PKCE_RE.fullmatch(challenge)
                or method != "S256" or not requested or not requested <= SCOPES
                or not state or len(state) > 2048 or any(ord(ch)<32 or ord(ch)==127 for ch in state)
                or q.get("resource", resource) != resource):
            return error("invalid_request")
        return await oauth_db_call(create_login, client_id, redirect, challenge, requested, state,_login_language(request.headers.get("accept-language","")))

    def native_key(c, client_id):
        row = c.execute("SELECT signing_key FROM forge_native_keys WHERE client_id=?", (client_id,)).fetchone()
        return row[0] if row and valid_key(row[0]) else None

    def native_scope_allowed(c, client_id, requested):
        return requested == {"ha:read"} or (
            requested == SCOPES and native_key(c, client_id) is not None
            and bool(read_policy(native_policy)["tools"]))

    def create_login(client_id, redirect, challenge, requested, state,language):
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            trim(c)
            client = c.execute("SELECT redirects FROM clients WHERE client_id=?", (client_id,)).fetchone()
            if not client or redirect not in client[0].split("\n") or not allowed_redirect(redirect,c):
                c.execute("COMMIT")
                return error("invalid_client")
            if redirect == forge_callback and not native_scope_allowed(c, client_id, requested):
                c.execute("COMMIT")
                return error("invalid_scope")
            if (c.execute("SELECT COUNT(*) FROM logins").fetchone()[0] >= MAX_LOGINS
                    or c.execute("SELECT COUNT(*) FROM logins WHERE client_id=?", (client_id,)).fetchone()[0] >= MAX_CLIENT_LOGINS):
                c.execute("COMMIT")
                return error("temporarily_unavailable", "Login capacity exceeded", 429)
            login_id, nonce = _rand(), _rand()
            c.execute("INSERT INTO logins (login_id,nonce_hash,client_id,redirect_uri,challenge,scope,state,expires) VALUES (?,?,?,?,?,?,?,?)",
                      (login_id, _hash(nonce), client_id, redirect, challenge,
                       native_marker if redirect == forge_callback and requested == SCOPES else " ".join(sorted(requested)),
                       state, int(time.time()) + LOGIN_TTL))
            c.execute("COMMIT")
        form_origin = redirect_origin(redirect)
        response=_oauth_login_html(language=language,login_id=login_id,redirect=redirect,authorize_path=authorize_path,form_origin=form_origin,
            server_id=instance_settings.get("MCP_SERVER_ID","Home Assistant"),requested=requested,
            strict_password=getattr(app.state,"native_access_store",None) is not None)
        response.set_cookie("mcp_login_nonce", nonce, max_age=LOGIN_TTL, httponly=True,
                            secure=True, samesite="lax", path=authorize_path)
        return response

    @router.post(public_prefix+"/oauth/authorize")
    async def authorize_submit(request: Request):
        # Do not log request form; token and password are sensitive.
        try:
            form = await oauth_form(request)
        except HTTPException as exc:
            return error("invalid_request", status=exc.status_code)
        login_id, password = str(form.get("login_id", "")), str(form.get("password", ""))
        cookie = request.cookies.get("mcp_login_nonce", "")
        if not TOKEN_RE.fullmatch(login_id) or not TOKEN_RE.fullmatch(cookie):
            return error("access_denied",status=403)
        return await oauth_db_call(submit_login, login_id, password, cookie,_login_language(request.headers.get("accept-language","")))

    def submit_login(login_id, password, cookie,language):
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            trim(c)
            failures = c.execute("SELECT COUNT(*) FROM failures WHERE timestamp > ?",
                                 (int(time.time()) - 600,)).fetchone()[0]
            row = c.execute("SELECT nonce_hash,client_id,redirect_uri,challenge,scope,state,COALESCE((SELECT attempts FROM login_attempts WHERE login_attempts.login_id=logins.login_id),0) FROM logins "
                            "WHERE login_id=? AND expires>=?", (login_id, int(time.time()))).fetchone()
            # Bogus requests without a valid browser nonce cannot lock the owner out.
            if not row or not allowed_redirect(row[2],c) or not cookie or not secrets.compare_digest(_hash(cookie), row[0]):
                c.execute("COMMIT")
                return error("access_denied", status=403)
            if row[6] >= MAX_LOGIN_ATTEMPTS or failures >= MAX_GLOBAL_FAILURES:
                c.execute("COMMIT")
                return error("temporarily_unavailable", "Login attempt limit exceeded", 429)
            managed=getattr(app.state,"native_access_store",None)
            accepted=managed.authenticate_oauth(c,row[1],password) if managed else secrets.compare_digest(password.encode(), _password_for_connection(c,secret).encode())
            if not accepted:
                c.execute("INSERT INTO login_attempts VALUES (?,1) ON CONFLICT(login_id) DO UPDATE SET attempts=attempts+1", (login_id,))
                c.execute("INSERT INTO failures VALUES (?)", (int(time.time()),))
                c.execute("COMMIT")
                form_origin=redirect_origin(row[2])
                return _oauth_login_html(language=language,login_id=login_id,redirect=row[2],authorize_path=authorize_path,form_origin=form_origin,
                    server_id=instance_settings.get("MCP_SERVER_ID","Home Assistant"),requested=row[4].split(),failed=True,
                    strict_password=managed is not None)
            c.execute("DELETE FROM logins WHERE login_id=?", (login_id,))
            c.execute("DELETE FROM login_attempts WHERE login_id=?", (login_id,))
            code = _rand()
            c.execute("INSERT INTO grants (secret_hash,kind,client_id,redirect_uri,verifier_hash,scope,resource,expires) VALUES (?,?,?,?,?,?,?,?)",
                      (_hash(code), "code", row[1], row[2], row[3], row[4], resource,
                       int(time.time()) + CODE_TTL))
            c.execute("COMMIT")
        url = row[2] + ("&" if "?" in row[2] else "?") + urlencode({"code": code, "state": row[5]})
        response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
        response.delete_cookie("mcp_login_nonce", path=authorize_path)
        return response

    def revoke_family(c, family, client_id):
        c.execute("DELETE FROM grants WHERE client_id=? AND resource=? AND secret_hash IN "
                  "(SELECT secret_hash FROM token_families WHERE family=? AND client_id=? AND resource=?)",
                  (client_id, resource, family, client_id, resource))
        c.execute("DELETE FROM token_families WHERE family=? AND client_id=? AND resource=?", (family, client_id, resource))

    def grant_tokens(c, client_id, scope, family):
        access, refresh = _rand(), _rand()
        now = int(time.time())
        access_ttl = ACCESS_TTL
        refresh_expires = now + REFRESH_TTL
        sql = "INSERT INTO grants VALUES (?,?,?,?,?,?,?,?)"
        c.execute(sql, (_hash(access), "access", client_id, "", "", scope, resource, now + access_ttl))
        c.execute(sql, (_hash(refresh), "refresh", client_id, "", "", scope, resource, refresh_expires))
        for value, expires in ((access, now + access_ttl), (refresh, refresh_expires)):
            c.execute("INSERT INTO token_families VALUES (?,?,?,?,?,0)",
                      (_hash(value), family, client_id, resource, expires))
        return {"access_token": access, "token_type": "Bearer", "expires_in": access_ttl,
                "refresh_token": refresh, "scope": scope}

    @router.post(public_prefix+"/oauth/token")
    async def token(request: Request):
        native = native_channel(request, "/oauth/token")
        try:
            form = await oauth_form(request)
        except HTTPException as exc:
            return error("invalid_request", status=exc.status_code)
        grant_type, client_id = str(form.get("grant_type", "")), str(form.get("client_id", ""))
        if form.get("client_secret") or not TOKEN_RE.fullmatch(client_id) or form.get("resource", resource) != resource:
            return error("invalid_client", status=401)
        if grant_type == "authorization_code":
            if not TOKEN_RE.fullmatch(form.get("code","")) or not PKCE_RE.fullmatch(form.get("code_verifier","")):
                return error("invalid_grant")
        elif grant_type == "refresh_token":
            if not TOKEN_RE.fullmatch(form.get("refresh_token","")):
                return error("invalid_grant")
        else:
            return error("unsupported_grant_type")
        return await oauth_db_call(exchange_token, form, grant_type, client_id, native, request.headers.get("x-forge-verified-peer",""))

    def exchange_token(form, grant_type, client_id, native, address):
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            trim(c)
            client = c.execute("SELECT redirects FROM clients WHERE client_id=?", (client_id,)).fetchone()
            if not client or not all(allowed_redirect(u,c) for u in client[0].split("\n")):
                c.execute("ROLLBACK")
                return error("invalid_client", status=401)
            managed=getattr(app.state,"native_access_store",None)
            if managed and not managed.oauth_enabled(c,client_id):
                c.execute("ROLLBACK");return error("access_denied",status=403)
            if not network_check(c,client[0].splitlines(),client_id,address):
                c.execute("ROLLBACK");return error("access_denied","Client network not allowed or unavailable",403)
            dedicated = c.execute("SELECT 1 FROM forge_channel_clients WHERE client_id=?", (client_id,)).fetchone() is not None
            if native != dedicated or ((native or native_access) and native != bool(forge_callback and client[0] == forge_callback)):
                c.execute("ROLLBACK")
                return error("invalid_client", status=401)
            if grant_type == "authorization_code":
                code = str(form.get("code", ""))
                verifier = str(form.get("code_verifier", ""))
                redirect = str(form.get("redirect_uri", ""))
                item = c.execute("SELECT redirect_uri, verifier_hash, scope FROM grants "
                                 "WHERE secret_hash=? AND kind='code' AND client_id=? AND resource=? AND expires>=?",
                                 (_hash(code), client_id, resource, int(time.time()))).fetchone()
                if (not item or not PKCE_RE.fullmatch(verifier) or redirect != item[0] or redirect not in client[0].split("\n")
                        or not secrets.compare_digest(
                            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
                            item[1])):
                    c.execute("ROLLBACK")
                    return error("invalid_grant")
                c.execute("DELETE FROM grants WHERE secret_hash=?", (_hash(code),))
                scope = item[2]
                family = _rand()
            elif grant_type == "refresh_token":
                refresh = str(form.get("refresh_token", ""))
                now = int(time.time())
                digest = _hash(refresh)
                meta = c.execute("SELECT family,expires,spent FROM token_families WHERE secret_hash=? AND client_id=? AND resource=? AND expires>?",
                                 (digest, client_id, resource, now)).fetchone()
                if meta and meta[2]:
                    # Replay of a rotated token invalidates that authorization family.
                    revoke_family(c, meta[0], client_id)
                    c.execute("COMMIT")
                    return error("invalid_grant")
                item = c.execute("SELECT scope,expires FROM grants WHERE secret_hash=? AND kind='refresh' AND client_id=? AND resource=? AND expires>?",
                                 (digest, client_id, resource, now)).fetchone()
                if not item:
                    c.execute("ROLLBACK")
                    return error("invalid_grant")
                scope = item[0]
                if meta:
                    family = meta[0]
                else:
                    # Upgrade a v4.1.1 refresh token on first use. Old access
                    # grants are not reliably attributable to a family.
                    family = _rand()
                    c.execute("DELETE FROM grants WHERE client_id=? AND resource=? AND kind='access' AND secret_hash NOT IN (SELECT secret_hash FROM token_families)", (client_id, resource))
                if c.execute("SELECT COUNT(*) FROM token_families WHERE family=?", (family,)).fetchone()[0] >= MAX_LIVE_FAMILY_RECORDS - 2:
                    # Bound live replay records without terminating a healthy session.
                    # A rate-limited caller retains its current refresh token.
                    c.execute("COMMIT")
                    return error("temporarily_unavailable", "Refresh rate exceeded", 429)
                c.execute("DELETE FROM grants WHERE secret_hash=?", (digest,))
                c.execute("INSERT OR REPLACE INTO token_families VALUES (?,?,?,?,?,1)", (digest, family, client_id, resource, item[1]))
            else:
                c.execute("ROLLBACK")
                return error("unsupported_grant_type")
            if client[0] == forge_callback and scope not in ("ha:read", native_marker):
                c.execute("ROLLBACK")
                return error("invalid_scope")
            if scope == native_marker and (client[0] != forge_callback or not native_key(c, client_id)):
                c.execute("ROLLBACK")
                return error("invalid_scope")
            result = grant_tokens(c, client_id, scope, family)
            if scope == native_marker:
                result["scope"] = "ha:read ha:write"
            c.execute("COMMIT")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    if native_access:
        router.add_api_route("/forge-native/oauth/register", register_client, methods=["POST"])
        router.add_api_route("/forge-native/oauth/token", token, methods=["POST"])
    app.include_router(router)

    def access_scope(candidate, dedicated_channel,address):
        with db() as c:
            row = c.execute("SELECT grants.scope, grants.client_id, clients.redirects FROM grants "
                            "JOIN clients ON clients.client_id=grants.client_id WHERE secret_hash=? AND kind='access' "
                            "AND resource=? AND expires>=?",
                            (_hash(candidate), resource, int(time.time()))).fetchone()
            if not row or not all(allowed_redirect(uri,c) for uri in row[2].split("\n")):
                return None
            managed=getattr(app.state,"native_access_store",None)
            if managed and not managed.oauth_enabled(c,row[1]):return None
            if not network_check(c,row[2].splitlines(),row[1],address):return None
            native = bool(forge_callback and row[2] == forge_callback)
            dedicated = c.execute("SELECT 1 FROM forge_channel_clients WHERE client_id=?", (row[1],)).fetchone() is not None
            if dedicated_channel != dedicated or ((dedicated_channel or native_access) and dedicated_channel != native):
                return None
            key = native_key(c, row[1]) if native else None
            if native:
                # The actual OAuth permissions are separate from the durable
                # marker; every native write still requires proof and policy.
                scopes = SCOPES if row[0] == native_marker and key else frozenset({"ha:read"})
            else:
                scopes = frozenset(row[0].split()) & SCOPES
            # A native critical plan may span refresh rotation of the same
            # OAuth family, but must never cross independent authorizations.
            family = None
            if "ha:write" in scopes:
                family_row = c.execute(
                    "SELECT family FROM token_families WHERE secret_hash=? AND client_id=? AND resource=? AND spent=0 AND expires>=?",
                    (_hash(candidate), row[1], resource, int(time.time()))).fetchone()
                if family_row:
                    family = family_row[0]
            handle=c.execute("SELECT id FROM forge_accesses WHERE client_id=?",(row[1],)).fetchone() if managed else None
            return scopes, native, row[1], key, family,handle[0] if handle else None

    async def authorize_mcp(request: Request):
        native = native_channel(request, "/mcp")
        headers = request.headers.getlist("authorization")
        header = headers[0] if len(headers)==1 else ""
        prefix = "Bearer "
        valid = header[:len(prefix)].lower() == prefix.lower()
        candidate = header[len(prefix):] if valid else ""
        if TOKEN_RE.fullmatch(candidate):
            try:
                scope = await db_call(access_scope, candidate, native, request.headers.get("x-forge-verified-peer",""))
            except sqlite3.Error:
                raise HTTPException(503, detail="OAuth storage unavailable") from None
            if scope is not None:
                request.state.mcp_scopes, request.state.forge_native, request.state.forge_client_id, request.state.forge_key, request.state.forge_family, request.state.forge_access_handle = scope
                return
        raise HTTPException(401, detail="Unauthorized",
                            headers={"WWW-Authenticate": f'Bearer resource_metadata="{metadata_url}"'})

    return authorize_mcp
