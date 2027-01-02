
if __package__:
    from .settings import settings as instance_settings
else:
    from settings import settings as instance_settings

import ast
import copy
import difflib
import hashlib
import json
import os
import queue
import re
import unicodedata
import secrets
import shutil
import threading
import tempfile
import stat
import sqlite3
from collections import Counter, OrderedDict
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import concurrent.futures
from contextlib import contextmanager
import uuid
import httpx
import websocket
import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator
if __package__:
    from .mcp_bridge import BATCH_READ_TYPES
else:
    from mcp_bridge import BATCH_READ_TYPES
if __package__:
    from .mcp_write_guard import AUDIT_JOURNAL_ID
else:
    from mcp_write_guard import AUDIT_JOURNAL_ID
if __package__:
    from .registry_diagnostics import inspect_registry
else:
    from registry_diagnostics import inspect_registry
if __package__:
    from .response_paging import (MAX_RESPONSE_BYTES, DEFAULT_RESPONSE_BYTES, DEFAULT_ITEM_BYTES, DEFAULT_LIST_LIMIT, ENVELOPE_RESERVE, READ_SNAPSHOTS,
                                 compact_json, json_bytes, text_wire_bytes, page_rest_read)
else:
    from response_paging import (MAX_RESPONSE_BYTES, DEFAULT_RESPONSE_BYTES, DEFAULT_ITEM_BYTES, DEFAULT_LIST_LIMIT, ENVELOPE_RESERVE, READ_SNAPSHOTS,
                                 compact_json, json_bytes, text_wire_bytes, page_rest_read)

CONFIG_ROOT = Path(instance_settings["CONFIG_ROOT"]).resolve()
BACKUP_ROOT = Path(instance_settings["BACKUP_ROOT"]).resolve()
HA_URL = instance_settings["HA_URL"].rstrip("/")
HA_TOKEN = instance_settings["HA_TOKEN"]
API_KEY = instance_settings["API_KEY"]

MAX_FILE_SIZE = 4 * 1024 * 1024
# Internal recorder work windows, not limits on the requested dataset.
HISTORY_WINDOW_DAYS = 7
HISTORY_WINDOW_ENTITIES = 20

MIGRATION_ROOT = BACKUP_ROOT / "migration_plans"
MIGRATION_LOCK = threading.Lock()
YAML_WRITE_LOCK = threading.RLock()
YAML_WRITABLE_FILES = frozenset({"automations.yaml", "scripts.yaml", "scenes.yaml", "templates.yaml"})

BLOCKED_PARTS = {".storage", "ssh", ".git"}
BLOCKED_FILES = {"secrets.yaml"}

BLOCKED_SERVICE_DOMAINS = {"shell_command", "python_script", "rest_command", "command_line", "pyscript", "hassio", "supervisor", "hacs", "marketplace", "ha_mcp_forge"}
BLOCKED_SERVICE_PAIRS = {
    ("homeassistant", "stop"),
    ("homeassistant", "restart"),
    ("homeassistant", "restart_safe_mode"),
    ("update", "install"),
    ("recorder", "disable"),  # use exact recorder pause plan
    ("zha", "permit"),  # use bounded, approval-aware radio_network plan
    ("homeassistant", "turn_on"),
    ("homeassistant", "turn_off"),
    ("homeassistant", "toggle"),
    ("homeassistant", "reload_all"),
    ("automation", "trigger"),
    ("hass_web_proxy", "create_proxied_url"),
    ("hass_web_proxy", "delete_proxied_url"),
}

BLOCKED_SERVICE_NAMES = {
    "delete",
    "remove",
    "uninstall",
    "purge",
    "destroy",
}

AUDIT_ROOT = BACKUP_ROOT / "audit"
AUDIT_FILE = AUDIT_ROOT / "audit.jsonl"
AUDIT_ACTOR = instance_settings.get("AUDIT_ACTOR", "HA MCP Forge")
AUDIT_LOCK = threading.Lock()
SENSITIVE_KEYWORDS = {
    "token",
    "password",
    "secret",
    "api_key",
    "apikey",
    "authorization",
    "access_token",
    "refresh_token",
    "native_access_key",
    "forge_native_key",
    "forge-native-key",
}


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = instance_settings.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer")
    if value < minimum:
        raise RuntimeError(f"{name} must be >= {minimum}")
    return value


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = instance_settings.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be numeric")
    if value < minimum:
        raise RuntimeError(f"{name} must be >= {minimum}")
    return value



# Backup retention: dense recent history plus progressively thinned long-term
# snapshots. The oldest and newest rollback snapshot per target are always kept.
BACKUP_MAX_BYTES = int(_env_float("BACKUP_MAX_GB", 10.0, 0.1) * 1024**3)
BACKUP_KEEP_ALL_DAYS = _env_int("BACKUP_KEEP_ALL_DAYS", 30, 1)
BACKUP_KEEP_DAILY_DAYS = _env_int("BACKUP_KEEP_DAILY_DAYS", 180, BACKUP_KEEP_ALL_DAYS)
BACKUP_KEEP_WEEKLY_DAYS = _env_int("BACKUP_KEEP_WEEKLY_DAYS", 730, BACKUP_KEEP_DAILY_DAYS)
AUDIT_RETENTION_DAYS = _env_int("AUDIT_RETENTION_DAYS", 3650, 1)
MIGRATION_PLAN_RETENTION_DAYS = _env_int("MIGRATION_PLAN_RETENTION_DAYS", 30, 1)
RETENTION_INTERVAL_MINUTES = _env_int("RETENTION_INTERVAL_MINUTES", 60, 1)
RETENTION_PROTECT_HOURS = _env_int("RETENTION_PROTECT_HOURS", 24, 1)
RETENTION_STATUS_FILE = BACKUP_ROOT / "retention_status.json"
RETENTION_LOCK = threading.Lock()
_RETENTION_LAST_RUN = 0.0

APP_VERSION = instance_settings.get("HA_GPT_RELEASE", "development").strip() or "development"
API_CONTRACT_VERSION = "4.0.0"

# Turbo runtime. Reads should reuse authenticated transports and cached
# discovery data instead of reconnecting/rescanning Home Assistant for every
# GPT sub-request. All values remain overrideable without changing the GPT
# contract.
HA_HTTP_POOL_CONNECTIONS = min(max(_env_int("HA_HTTP_POOL_CONNECTIONS", 20, 1), 1), 100)
HA_HTTP_POOL_KEEPALIVE = min(max(_env_int("HA_HTTP_POOL_KEEPALIVE", 10, 1), 1), HA_HTTP_POOL_CONNECTIONS)
HA_WS_POOL_SIZE = min(max(_env_int("HA_WS_POOL_SIZE", 4, 1), 1), 8)
# Runtime HA metadata must not survive a request. Old TTL settings must not
# silently re-enable stale inventory on upgraded installations. Source-derived
# schemas are a separate cache, validated against the actual files on each use.
INTEGRATIONS_CACHE_TTL = 0.0
INTEGRATION_RUNTIME_EVIDENCE_TTL = 5.0
CONFIG_INDEX_CACHE_TTL = 0.0
CONFIG_ENTRY_CACHE_TTL = 0.0
INTEGRATION_READ_TIMEOUT = min(max(_env_float("INTEGRATION_READ_TIMEOUT", 20.0, 2.0), 2.0), 120.0)
BATCH_UPSTREAM_TIMEOUT = min(max(_env_float("BATCH_UPSTREAM_TIMEOUT", 20.0, 2.0), 2.0), 60.0)
# Cross-request registry memoization is disabled; batch-local deduplication remains.
ENTITY_REGISTRY_CACHE_TTL = 0.0

API_TITLE = instance_settings.get("API_TITLE", "Home Assistant MCP API").strip() or "Home Assistant MCP API"
app = FastAPI(title=API_TITLE, version=APP_VERSION, docs_url=None, redoc_url=None, openapi_url=None)



class RestBodyLimit:
    """Bound the actual REST stream before FastAPI parses it, including chunked bodies."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        method = scope.get("method")
        internal = scope.get("ha_gpt_internal_mcp", False)
        if (not internal and method == "GET" and
                (path.startswith(("/ha/", "/config/", "/audit/")) or path in {"/audit", "/health/deep"})):
            return await page_rest_read(self.app, scope, receive, send, b"", API_KEY)
        if not path.startswith(("/ha/", "/config/")) or method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return await self.app(scope, receive, send)
        from fastapi.responses import JSONResponse
        if __package__:
            from .mcp_bridge import MAX_REQUEST_BYTES
        else:
            from mcp_bridge import MAX_REQUEST_BYTES
        lengths = [v for k, v in scope.get("headers", []) if k.lower() == b"content-length"]
        if lengths and (len(lengths) != 1 or not re.fullmatch(rb"[0-9]{1,12}", lengths[0])):
            return await JSONResponse({"detail": "Invalid Content-Length"}, 400)(scope, receive, send)
        if lengths and int(lengths[0]) > MAX_REQUEST_BYTES:
            return await JSONResponse({"detail": "Request too large"}, 413)(scope, receive, send)
        data = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            if len(data) + len(msg.get("body", b"")) > MAX_REQUEST_BYTES:
                return await JSONResponse({"detail": "Request too large"}, 413)(scope, receive, send)
            data.extend(msg.get("body", b""))
            if not msg.get("more_body", False):
                break
        replayed = False
        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(data), "more_body": False}
            return await receive()
        if not internal and method == "POST":
            # Only known read operations get REST continuations. Never replay a
            # mutation when the caller supplies a response cursor.
            if __package__:
                from .mcp_bridge import READ_ONLY_OPERATIONS, validate_readonly_operation
            else:
                from mcp_bridge import READ_ONLY_OPERATIONS, validate_readonly_operation
            readable = path in {"/ha/zigbee2mqtt/logs", "/ha/template"}
            if not readable:
                try:
                    body = json.loads(data)
                    readable = isinstance(body, dict) and any(
                        MCP_ACTIONS.get(action) == path and validate_readonly_operation(tool, body)
                        for tool, (action, _) in READ_ONLY_OPERATIONS.items())
                except (ValueError, UnicodeDecodeError):
                    readable = False
            if readable:
                return await page_rest_read(self.app, scope, replay, send, bytes(data), API_KEY)
            if any(k.lower() == b"x-ha-gpt-response-cursor" for k, _ in scope.get("headers", [])):
                return await JSONResponse({"detail": "Response cursor is not valid for this operation; no write dispatched"}, 422)(scope, replay, send)
        return await self.app(scope, replay, send)


app.add_middleware(RestBodyLimit)


@app.middleware("http")
async def request_timing(request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
        return response
    finally:
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        # All HTTP responses include duration in headers, independently of schema.
        if "response" in locals():
            response.headers["X-HA-GPT-Duration-Ms"] = str(elapsed)
        if elapsed >= 500:
            print(f"HA-GPT slow_request method={request.method} path={request.url.path} "
                  f"duration_ms={elapsed}", flush=True)

security = HTTPBearer(auto_error=False)


def authorize(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not secrets.compare_digest(credentials.credentials.encode(), API_KEY.encode())
    ):
        raise HTTPException(status_code=401, detail="Unauthorized")


def safe_path(relative_path: str) -> Path:
    if not relative_path:
        raise HTTPException(400, "Path missing")

    candidate = CONFIG_ROOT / relative_path
    try:
        lexical = candidate.relative_to(CONFIG_ROOT)
        try:
            path = candidate.resolve(strict=True)
        except FileNotFoundError:
            # Missing files are handled by the individual read/write handler.
            path = candidate.resolve()
        relative = path.relative_to(CONFIG_ROOT)
    except (ValueError, OSError, RuntimeError):
        raise HTTPException(403, "Path outside HA config or invalid")

    # Check aliases as well as their resolved targets. A protected name must
    # never become accessible by symlinking it to an otherwise allowed name.
    if any(part in BLOCKED_PARTS for item in (lexical, relative) for part in item.parts):
        raise HTTPException(403, "Blocked path")

    if any(item.name in BLOCKED_FILES for item in (lexical, relative)):
        raise HTTPException(403, "Blocked file")

    if path.suffix.lower() not in {".yaml", ".yml"}:
        raise HTTPException(403, "Only YAML files are allowed")

    return path


def _ha_token():
    if __package__:
        from .risk_policy import HA_ACTOR_TOKEN
    else:
        from risk_policy import HA_ACTOR_TOKEN
    return HA_ACTOR_TOKEN.get() or HA_TOKEN


def ha_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_ha_token()}",
        "Content-Type": "application/json",
    }


class _BatchSharedCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.values: dict[str, concurrent.futures.Future] = {}
        self.hits = 0
        self.misses = 0
        self.ws_commands = 0
        self.http_requests = 0


_BATCH_LOCAL = threading.local()
# One admission budget across all simultaneous batches. Acquire before starting
# a worker window, so queued requests cannot create unbounded thread pools.
_BATCH_WORKER_LIMIT = 12
_BATCH_WORKER_CONDITION = threading.Condition()
_BATCH_WORKERS_ACTIVE = 0


@contextmanager
def _batch_worker_window(requested: int):
    global _BATCH_WORKERS_ACTIVE
    with _BATCH_WORKER_CONDITION:
        if not _BATCH_WORKER_CONDITION.wait_for(
            lambda: _BATCH_WORKERS_ACTIVE < _BATCH_WORKER_LIMIT,
            timeout=BATCH_UPSTREAM_TIMEOUT,
        ):
            raise HTTPException(503, "Batch workers busy; retry this read")
        granted = min(requested, _BATCH_WORKER_LIMIT - _BATCH_WORKERS_ACTIVE)
        _BATCH_WORKERS_ACTIVE += granted
    try:
        yield granted
    finally:
        with _BATCH_WORKER_CONDITION:
            _BATCH_WORKERS_ACTIVE -= granted
            _BATCH_WORKER_CONDITION.notify_all()


@contextmanager
def _batch_extra_worker():
    """Optional nested read work uses spare admission, never waits for it."""
    global _BATCH_WORKERS_ACTIVE
    acquired = False
    if getattr(_BATCH_LOCAL, "shared", None) is not None:
        with _BATCH_WORKER_CONDITION:
            if _BATCH_WORKERS_ACTIVE < _BATCH_WORKER_LIMIT:
                _BATCH_WORKERS_ACTIVE += 1
                acquired = True
    try:
        yield acquired
    finally:
        if acquired:
            with _BATCH_WORKER_CONDITION:
                _BATCH_WORKERS_ACTIVE -= 1
                _BATCH_WORKER_CONDITION.notify_all()


def _stable_cache_key(prefix: str, value: Any) -> str:
    try:
        body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except Exception:
        body = repr(value)
    return prefix + ":" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _batch_cached(key: str, loader):
    shared: _BatchSharedCache | None = getattr(_BATCH_LOCAL, "shared", None)
    if shared is None:
        return loader()

    owner = False
    with shared.lock:
        future = shared.values.get(key)
        if future is None:
            shared.misses += 1
            if len(shared.values) < 64:
                future = concurrent.futures.Future()
                shared.values[key] = future
                owner = True
        else:
            shared.hits += 1

    if future is None:
        return loader()
    if owner:
        try:
            result = loader()
        except BaseException as exc:
            future.set_exception(exc)
            raise
        else:
            future.set_result(result)
            return result
    return future.result(timeout=120)


_HA_HTTP_CLIENT = httpx.Client(
    trust_env=False,
    headers=ha_headers(),
    timeout=httpx.Timeout(60.0),
    limits=httpx.Limits(
        max_connections=HA_HTTP_POOL_CONNECTIONS,
        max_keepalive_connections=HA_HTTP_POOL_KEEPALIVE,
        keepalive_expiry=30.0,
    ),
)


def _ha_http_response(
    method: str,
    endpoint: str,
    *,
    data: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float = 60,
) -> httpx.Response:
    shared = getattr(_BATCH_LOCAL, "shared", None)
    if shared is not None:
        timeout = min(float(timeout), BATCH_UPSTREAM_TIMEOUT)
        with shared.lock:
            shared.http_requests += 1
    try:
        return _HA_HTTP_CLIENT.request(
            method,
            HA_URL + endpoint,
            json=data,
            params=params,
            headers=ha_headers(),
            timeout=timeout,
        )
    except httpx.RequestError as exc:
        raise HTTPException(502, f"Home Assistant unreachable: {exc}")


def _raise_ha_http_error(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    upstream_status = response.status_code
    raise HTTPException(
        upstream_status if 400 <= upstream_status < 500 else 502,
        {
            "message": "Home Assistant HTTP request failed",
            "upstream_status": upstream_status,
            "upstream_error": response.text[:600],
        },
    )


def ha_request(
    method: str,
    endpoint: str,
    data: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float = 60,
):
    def load():
        response = _ha_http_response(
            method,
            endpoint,
            data=data,
            params=params,
            timeout=timeout,
        )
        _raise_ha_http_error(response)

        if not response.content:
            return {}
        try:
            return response.json()
        except Exception:
            return response.text

    if method.upper() == "GET" and data is None:
        key = _stable_cache_key("ha-http-get", {"endpoint": endpoint, "params": params})
        return _batch_cached(key, load)
    return load()


def ha_request_text(method: str, endpoint: str, timeout: float = 60) -> str:
    def load():
        response = _ha_http_response(method, endpoint, timeout=timeout)
        _raise_ha_http_error(response)
        return response.text

    if method.upper() == "GET":
        return _batch_cached(_stable_cache_key("ha-http-text", endpoint), load)
    return load()


def _ha_ws_url() -> str:
    # Supervisor proxies the Core REST and WebSocket paths differently.
    if HA_URL == "http://supervisor/core":
        return "ws://supervisor/core/websocket"
    if HA_URL.startswith("https://"):
        return "wss://" + HA_URL[len("https://") :] + "/api/websocket"
    if HA_URL.startswith("http://"):
        return "ws://" + HA_URL[len("http://") :] + "/api/websocket"
    raise HTTPException(500, "Unsupported HA_URL scheme")


class _HAWebSocketSlot:
    """One authenticated, reusable HA WebSocket connection.

    A slot executes one one-shot command at a time.  The surrounding pool
    provides concurrency while avoiding a reconnect/auth handshake per command.
    Streaming/subscription commands are intentionally never routed here.
    """

    def __init__(self, index: int):
        self.index = index
        self.ws = None
        self.next_id = 1
        self.auth_identity = None
        self.connect_count = 0
        self.last_used = time.monotonic()

    def close(self) -> None:
        ws = self.ws
        self.ws = None
        self.auth_identity = None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def _connect(self, timeout: float) -> None:
        self.close()
        ws = websocket.create_connection(_ha_ws_url(), timeout=timeout, http_no_proxy=["*"])
        hello = json.loads(ws.recv())
        if hello.get("type") != "auth_required":
            try:
                ws.close()
            finally:
                raise RuntimeError(f"Unexpected WebSocket greeting: {hello}")
        token = _ha_token()
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        auth = json.loads(ws.recv())
        if auth.get("type") != "auth_ok":
            try:
                ws.close()
            finally:
                raise RuntimeError(f"Home Assistant WebSocket authentication failed: {auth}")
        self.ws = ws
        self.auth_identity = hashlib.sha256(token.encode()).digest()
        self.connect_count += 1
        self.last_used = time.monotonic()

    def command(self, command: dict[str, Any], timeout: float) -> Any:
        last_exc: Exception | None = None
        for attempt in range(2):
            send_attempted = False
            try:
                # Retire idle sockets before sending an operation, never after
                # a potentially committed write. Avoid stale HA TCP sessions.
                if self.ws is not None and (time.monotonic() - self.last_used > 60 or self.auth_identity != hashlib.sha256(_ha_token().encode()).digest()):
                    self.close()
                if self.ws is None:
                    self._connect(timeout)
                assert self.ws is not None
                self.ws.settimeout(timeout)
                message = dict(command)
                # Caller-supplied IDs are ignored so pooled connections never
                # collide across sequential commands.
                message.pop("id", None)
                message_id = self.next_id
                self.next_id += 1
                if self.next_id > 2_000_000_000:
                    self.next_id = 1
                message["id"] = message_id
                encoded = json.dumps(message, ensure_ascii=False)
                # A failed send may already have transmitted the command.
                send_attempted = True
                self.ws.send(encoded)

                deadline = time.monotonic() + timeout
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Home Assistant WebSocket command timed out")
                    self.ws.settimeout(remaining)
                    raw = self.ws.recv()
                    response = json.loads(raw)
                    if response.get("id") != message_id:
                        # No subscriptions are created through this helper, but
                        # ignore unrelated control/event frames defensively.
                        continue
                    if response.get("type") != "result":
                        continue
                    self.last_used = time.monotonic()
                    if not response.get("success", False):
                        error = response.get("error", {})
                        code = error.get("code") if isinstance(error, dict) else None
                        status = {"not_found": 404, "config_not_found": 404,
                                  "unknown_command": 501}.get(code, 502)
                        raise HTTPException(
                            status,
                            {
                                "message": "Home Assistant WebSocket command failed",
                                "error": error,
                                "command": command.get("type"),
                            },
                        )
                    return response.get("result")
            except HTTPException:
                # HA returned a valid negative result; reconnecting would not
                # change it.
                raise
            except Exception as exc:
                last_exc = exc
                self.close()
                # Only reviewed, explicit read operations can safely be retried
                # after transmission. Unknown/custom commands are not assumed
                # read-only just because their name contains a read hint.
                if send_attempted and not _ha_ws_retryable_read(command):
                    raise HTTPException(502, {
                        "code": "upstream_outcome_unknown",
                        "message": "WebSocket reply unavailable; command was not repeated. Verify state before retrying.",
                        "command": command.get("type"),
                    }) from exc
                if attempt == 0:
                    continue
        raise RuntimeError(str(last_exc or "Home Assistant WebSocket command failed"))


_HA_WS_POOL: queue.Queue[_HAWebSocketSlot] = queue.Queue(maxsize=HA_WS_POOL_SIZE)
for _slot_index in range(HA_WS_POOL_SIZE):
    _HA_WS_POOL.put(_HAWebSocketSlot(_slot_index))
_HA_WS_METRICS_LOCK = threading.Lock()
_HA_WS_METRICS = {
    "commands": 0,
    "failures": 0,
    "pool_wait_ms": 0.0,
}


def _ha_ws_pool_metrics() -> dict[str, Any]:
    with _HA_WS_METRICS_LOCK:
        result = dict(_HA_WS_METRICS)
    result["pool_size"] = HA_WS_POOL_SIZE
    result["available_slots"] = _HA_WS_POOL.qsize()
    return result


def _warm_ha_ws_pool(timeout: float = 3.0) -> dict[str, int]:
    """Best-effort pre-authentication so the first user batch pays no WS handshake."""
    slots: list[_HAWebSocketSlot] = []
    while True:
        try:
            slots.append(_HA_WS_POOL.get_nowait())
        except queue.Empty:
            break
    warmed = 0
    failed = 0

    def connect(slot: _HAWebSocketSlot) -> bool:
        try:
            slot._connect(timeout)
            return True
        except Exception:
            slot.close()
            return False

    try:
        if slots:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(slots)) as pool:
                for ok in pool.map(connect, slots):
                    if ok:
                        warmed += 1
                    else:
                        failed += 1
    finally:
        for slot in slots:
            _HA_WS_POOL.put(slot)
    return {"warmed": warmed, "failed": failed}


_HA_WS_BATCH_CACHE_TYPES = {
    "config/area_registry/list",
    "config/device_registry/list",
    "config/entity_registry/list",
    "config/label_registry/list",
    "config/floor_registry/list",
    "config/category_registry/list",
    "config_entries/get",
    "repairs/list_issues",
    "trace/list",
    "trace/get",
    "config/entity_registry/get",
    "lovelace/config",
    "lovelace/dashboards/list",
    "lovelace/resources/list",
    "energy/get_prefs",
}


# Separate from the cache: retrying and memoizing are different decisions.
_HA_WS_RETRY_READ_TYPES = frozenset(_HA_WS_BATCH_CACHE_TYPES | {
    "config/entity_registry/get", "lovelace/config", "lovelace/dashboards/list",
    "lovelace/resources/list", "energy/get_prefs", "energy/info", "energy/validate",
    "system_log/list", "repairs/get_issue_data", "hacs/repositories/list",
    "hacs/repository/info",
})


def _ha_ws_retryable_read(command):
    return command.get("type") in _HA_WS_RETRY_READ_TYPES or (
        command.get("type") == "call_service" and command.get("domain") == "todo"
        and command.get("service") == "get_items" and command.get("return_response") is True
    )


def _ha_ws_command_uncached(command: dict[str, Any], timeout: float = 60):
    timeout = max(1.0, min(float(timeout), 120.0))
    wait_started = time.perf_counter()
    try:
        slot = _HA_WS_POOL.get(timeout=timeout)
    except queue.Empty:
        raise HTTPException(504, "Home Assistant WebSocket pool is busy")
    wait_ms = (time.perf_counter() - wait_started) * 1000
    with _HA_WS_METRICS_LOCK:
        _HA_WS_METRICS["pool_wait_ms"] += wait_ms
        _HA_WS_METRICS["commands"] += 1
    shared = getattr(_BATCH_LOCAL, "shared", None)
    if shared is not None:
        with shared.lock:
            shared.ws_commands += 1
    try:
        result = slot.command(command, timeout)
        command_type = str(command.get("type") or "")
        if (command_type.startswith("config/entity_registry/") and command_type != "config/entity_registry/get" and command_type != "config/entity_registry/list") or (
            command_type.rsplit("/", 1)[-1] in {"create", "update", "delete", "remove", "rename"}
        ):
            invalidate = globals().get("_invalidate_entity_registry_list_cache")
            if invalidate is not None:
                invalidate()
        return result
    except HTTPException:
        with _HA_WS_METRICS_LOCK:
            _HA_WS_METRICS["failures"] += 1
        raise
    except Exception as exc:
        with _HA_WS_METRICS_LOCK:
            _HA_WS_METRICS["failures"] += 1
        raise HTTPException(502, f"Home Assistant WebSocket error: {exc}")
    finally:
        # Never retain an authenticated client-write socket for other requests.
        if _ha_token() != HA_TOKEN:
            slot.close()
        _HA_WS_POOL.put(slot)


def _ha_stream_slot(timeout):
    slot=_HAWebSocketSlot(-1)
    try:slot._connect(timeout);return slot
    except Exception:slot.close();raise

def _ha_nvm(entry,action,data=None):
    if __package__:
        from .ha_stream import nvm
    else:
        from ha_stream import nvm
    return nvm(_ha_stream_slot,entry,action,data)

def ha_ws_command(command: dict[str, Any], timeout: float = 60):
    if getattr(_BATCH_LOCAL, "shared", None) is not None:
        timeout = min(float(timeout), BATCH_UPSTREAM_TIMEOUT)
    command_type = str(command.get("type") or "")
    if command_type in _HA_WS_BATCH_CACHE_TYPES:
        key = _stable_cache_key("ha-ws-read", command)
        return _batch_cached(key, lambda: _ha_ws_command_uncached(command, timeout))
    return _ha_ws_command_uncached(command, timeout)


_CUSTOM_WS_DOMAIN_RE = re.compile(r"^[a-z0-9_]+$")
_CUSTOM_WS_MAX_PAYLOAD_BYTES = 4 * 1024 * 1024
_CUSTOM_WS_WRITE_HINTS = {
    "action", "add", "bind", "call", "command", "create", "delete", "execute",
    "ignore", "install", "move", "patch", "reload", "remove", "rename", "restart",
    "save", "send", "set", "submit", "trigger", "unbind", "uninstall", "update", "write",
}
_CUSTOM_WS_READ_HINTS = {
    "details", "diagnostics", "fetch", "get", "info", "instances", "list", "query",
    "read", "schema", "search", "status",
}

# Generic integration routing. Every installed custom integration is treated
# the same way. A legacy HA-GPT bridge left behind by a 3.0.x installation is
# hidden because v3.1 no longer uses it as a runtime dependency.
_INTERNAL_INTEGRATION_DOMAINS = {"ha_gpt_bridge", "ha_gpt_runtime", "ha_mcp_forge"}


_INTEGRATIONS_CACHE_LOCK = threading.RLock()
_INTEGRATIONS_DISCOVERY_CACHE: dict[str, tuple[tuple, dict[str, Any]]] = {}
# Bounded striped single-flight locks: unrelated domains need not wait for a
# slow scanner; simultaneous reads of a domain share only validated source data.
_INTEGRATION_SOURCE_LOCKS = tuple(threading.Lock() for _ in range(32))
_INTEGRATION_WARMUP_STOP = threading.Event()
_INTEGRATION_WARMUP_THREAD: threading.Thread | None = None
_CONFIG_INDEX_CACHE_LOCK = threading.RLock()
_CONFIG_INDEX_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_CONFIG_ENTRY_CACHE_LOCK = threading.RLock()
_CONFIG_ENTRY_CACHE: tuple[float, list[dict[str, Any]]] | None = None


def _ast_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _ast_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _ast_static(node: ast.AST | None, symbols: dict[str, Any]) -> Any:
    """Evaluate a deliberately small, side-effect-free subset of Python AST.

    Custom integrations often build WebSocket type constants from DOMAIN/prefix
    constants instead of assigning one literal string.  Discovery must resolve
    those constants without importing or executing untrusted integration code.
    """
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return symbols.get(node.id)
    if isinstance(node, ast.Attribute):
        return symbols.get(_ast_name(node))
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for item in node.values:
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                parts.append(item.value)
                continue
            if isinstance(item, ast.FormattedValue):
                value = _ast_static(item.value, symbols)
                if value is None or isinstance(value, (dict, list, tuple, set)):
                    return None
                parts.append(str(value))
                continue
            return None
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _ast_static(node.left, symbols)
        right = _ast_static(node.right, symbols)
        if left is None or right is None:
            return None
        if isinstance(left, str) and isinstance(right, str):
            return left + right
        if isinstance(left, list) and isinstance(right, list):
            return left + right
        if isinstance(left, tuple) and isinstance(right, tuple):
            return left + right
        return None
    if isinstance(node, ast.Subscript):
        value = _ast_static(node.value, symbols)
        key = _ast_static(node.slice, symbols)
        if value is None or key is None:
            return None
        try:
            if isinstance(value, (dict, list, tuple, str)):
                return value[key]
        except (KeyError, IndexError, TypeError):
            return None
        return None
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        values = [_ast_static(item, symbols) for item in node.elts]
        if any(value is None for value in values):
            return None
        if isinstance(node, ast.Tuple):
            return tuple(values)
        if isinstance(node, ast.Set):
            try:
                return set(values)
            except TypeError:
                return None
        return values
    if isinstance(node, ast.Dict):
        result: dict[Any, Any] = {}
        for key, value in zip(node.keys, node.values):
            k = _ast_static(key, symbols)
            v = _ast_static(value, symbols)
            if k is None or v is None:
                return None
            result[k] = v
        return result
    if isinstance(node, ast.Call):
        # Common constant-only patterns; never execute arbitrary callables.
        name = _ast_name(node.func)
        if name in {"str", "list", "tuple", "set", "frozenset"} and len(node.args) == 1 and not node.keywords:
            value = _ast_static(node.args[0], symbols)
            if value is None:
                return None
            try:
                if name == "str":
                    return str(value)
                if name == "list":
                    return list(value)
                if name == "tuple":
                    return tuple(value)
                if name == "set":
                    return set(value)
                return frozenset(value)
            except (TypeError, ValueError):
                return None
        if isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            template = _ast_static(node.func.value, symbols)
            if not isinstance(template, str):
                return None
            args = [_ast_static(arg, symbols) for arg in node.args]
            kwargs = {kw.arg: _ast_static(kw.value, symbols) for kw in node.keywords if kw.arg}
            if any(value is None for value in args) or any(value is None for value in kwargs.values()):
                return None
            try:
                return template.format(*args, **kwargs)
            except (IndexError, KeyError, ValueError):
                return None
    return None


def _custom_ws_component_root(domain: str) -> Path:
    domain = (domain or "").strip()
    if not _CUSTOM_WS_DOMAIN_RE.fullmatch(domain):
        raise HTTPException(400, "integration_domain must contain only lowercase letters, numbers and underscores")
    root = (CONFIG_ROOT / "custom_components" / domain).resolve()
    custom_root = (CONFIG_ROOT / "custom_components").resolve()
    try:
        custom_root.relative_to(CONFIG_ROOT)
        root.relative_to(custom_root)
    except ValueError:
        raise HTTPException(403, "Integration path outside custom_components")
    if root != custom_root / domain or (root / "manifest.json").is_symlink():
        raise HTTPException(403, "Aliased integration path is not supported")
    if not root.is_dir() or not (root / "manifest.json").is_file():
        raise HTTPException(404, f"Custom integration not found: {domain}")
    return root


# Exact access policies for ambiguous command names.
# Never grant read scope based on arbitrary plural nouns.
_CUSTOM_WS_ACCESS_POLICIES = {
    ("switch_manager/configs", "websocket_configs"): "read",
    ("switch_manager/blueprints", "websocket_blueprints"): "read",
}

def _custom_ws_access(ws_type: str, function_name: str) -> str:
    tokens = set(filter(None, re.split(r"[^a-z0-9]+", f"{ws_type} {function_name}".casefold())))
    write_hints = _CUSTOM_WS_WRITE_HINTS | {
        "duplicate", "toggle", "enable", "disable"
    }
    if tokens & write_hints:
        return "write"
    policy = _CUSTOM_WS_ACCESS_POLICIES.get((ws_type, function_name))
    if policy is not None:
        return policy
    if tokens & _CUSTOM_WS_READ_HINTS:
        return "read"
    return "unknown"


def _custom_ws_source_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py")
                  if path.is_file() and path.resolve().is_relative_to(root))


def _custom_ws_fingerprint(root: Path) -> tuple:
    # stat follows allowed in-component links; lstat also detects retargeting.
    # ctime/inode detect replacements and edits that preserve mtime and size.
    def stamp(info) -> tuple:
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns)
    def file_stamp(path):
        local = path.lstat()
        # For ordinary files lstat and stat describe the same inode. Symlinks
        # retain both stamps so target edits and retargeting are detected.
        target = path.stat() if stat.S_ISLNK(local.st_mode) else local
        return (str(path.relative_to(root)), stamp(local), stamp(target))
    files = [root / "manifest.json", *_custom_ws_source_files(root)]
    return (stamp(root.lstat()), tuple(file_stamp(path) for path in files))


def _custom_ws_discover(domain: str) -> dict[str, Any]:
    root = _custom_ws_component_root(domain)
    files = _custom_ws_source_files(root)
    parsed: list[tuple[Path, str, ast.AST]] = []
    symbols: dict[str, Any] = {}
    sources: list[tuple[Path, str]] = []
    has_registration_marker = False
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        sources.append((path, text))
        # Every registration recognized by the existing AST scanner contains
        # this identifier. Python normalizes non-ASCII identifiers with NFKC.
        # Skip parsing integrations without registrations, not individual files:
        # constants and schemas may be defined in entirely different modules.
        if not has_registration_marker:
            has_registration_marker = ("async_register_command" in text or
                (not text.isascii() and "async_register_command" in unicodedata.normalize("NFKC", text)))
    if has_registration_marker:
        for path, text in sources:
            try:
                tree = ast.parse(text, filename=str(path))
            except SyntaxError:
                continue
            parsed.append((path, text, tree))
    del sources

    # Resolve package-level constants such as WS_DETAILS / ACTIONS.  Use a
    # fixpoint because integrations commonly compose them in several steps,
    # e.g. DOMAIN -> WS_PREFIX -> f"{WS_PREFIX}/details".  Only module-level
    # assignments are considered; no integration code is imported/executed.
    assignments: list[tuple[str, ast.AST]] = []
    for _path, _text, tree in parsed:
        for node in getattr(tree, "body", []):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        assignments.append((target.id, node.value))
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                assignments.append((node.target.id, node.value))

    for _ in range(max(1, len(assignments) + 1)):
        # Different modules often reuse constants such as DEFAULT_NAME. An
        # intermediate overwrite is not evidence that the final symbol table
        # changed. Comparing full passes avoids O(n²) rescans in this case
        # while preserving evaluation order and cross-file resolution.
        previous = symbols.copy()
        for name, value_node in assignments:
            value = _ast_static(value_node, symbols)
            if value is not None and (name not in symbols or symbols[name] != value):
                symbols[name] = value
        if symbols == previous:
            break

    registered: set[str] = set()
    explicit_schemas: dict[tuple[Path, str], ast.AST] = {}
    named_schemas: dict[Path, dict[str, ast.AST]] = {}
    for path, _text, tree in parsed:
        names = {}
        for statement in tree.body:
            if isinstance(statement, ast.Assign):
                for target in statement.targets:
                    if isinstance(target, ast.Name):
                        names[target.id] = statement.value
            elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and statement.value is not None:
                names[statement.target.id] = statement.value
        named_schemas[path] = names
    def resolve_schema(path, schema):
        seen = set()
        while schema is not None and id(schema) not in seen:
            seen.add(id(schema))
            if isinstance(schema, ast.Name):
                schema = named_schemas[path].get(schema.id)
            elif isinstance(schema, ast.Call) and _ast_name(schema.func).split(".")[-1] == "Schema" and schema.args:
                schema = schema.args[0]
            else:
                return schema
        return None
    for _path, _text, tree in parsed:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not _ast_name(node.func).endswith("async_register_command") or len(node.args) < 2:
                continue
            callback = node.args[1]
            callback_name = callback.id if isinstance(callback, ast.Name) else callback.attr if isinstance(callback, ast.Attribute) else None
            if callback_name is not None:
                registered.add(callback_name)
                if len(node.args) == 3 and isinstance(callback, ast.Name):
                    explicit_schemas[(_path, callback_name)] = node.args[2]

    commands: list[dict[str, Any]] = []
    for path, text, tree in parsed:
        source_lines = text.split("\n")
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            schema_node = None
            admin_required = False
            for decorator in node.decorator_list:
                name = _ast_name(decorator.func if isinstance(decorator, ast.Call) else decorator)
                if name.endswith("websocket_command") and isinstance(decorator, ast.Call) and decorator.args:
                    schema_node = decorator.args[0]
                if name.endswith("require_admin"):
                    admin_required = True
            explicit = schema_node is None
            if explicit:
                schema_node = explicit_schemas.get((path, node.name))
            if schema_node is None or node.name not in registered:
                continue
            indirect = explicit or not isinstance(schema_node, ast.Dict)
            schema_node = resolve_schema(path, schema_node)

            ws_type = None
            required_fields: list[str] = []
            optional_fields: list[str] = []
            field_rules: dict[str, Any] = {}
            if isinstance(schema_node, ast.Dict):
                for key_node, value_node in zip(schema_node.keys, schema_node.values):
                    field_name = None
                    required = None
                    if isinstance(key_node, ast.Call):
                        key_name = _ast_name(key_node.func)
                        if key_name.endswith("Required") and key_node.args:
                            field_name = _ast_static(key_node.args[0], symbols)
                            required = True
                        elif key_name.endswith("Optional") and key_node.args:
                            field_name = _ast_static(key_node.args[0], symbols)
                            required = False
                    else:
                        field_name = _ast_static(key_node, symbols)
                    if not isinstance(field_name, str):
                        continue
                    if field_name == "type":
                        candidate = _ast_static(value_node, symbols)
                        if isinstance(candidate, str):
                            ws_type = candidate
                        continue
                    if required is True:
                        required_fields.append(field_name)
                    elif required is False:
                        optional_fields.append(field_name)
                    validator_name = _ast_name(value_node.func) if isinstance(value_node, ast.Call) else _ast_name(value_node)
                    # Describe straightforward source validators without
                    # importing integration code. Complex schemas remain HA's responsibility.
                    hints = {"str": "string", "int": "integer", "float": "number", "bool": "boolean",
                             "dict": "object", "list": "array", "string": "string", "boolean": "boolean"}
                    if validator_name in hints:
                        field_rules[field_name] = {"type_hint": hints[validator_name]}
                    elif isinstance(value_node, ast.List):
                        field_rules[field_name] = {"type_hint": "array"}
                    elif isinstance(value_node, ast.Dict):
                        field_rules[field_name] = {"type_hint": "object"}
                    if validator_name.endswith("In") and isinstance(value_node, ast.Call) and value_node.args:
                        allowed = _ast_static(value_node.args[0], symbols)
                        if isinstance(allowed, (list, tuple, set)):
                            field_rules[field_name] = {"allowed_values": list(allowed)}

            if not ws_type:
                continue
            # The streaming guard needs a conservative search over the
            # function's source. Split once per file, not once per handler.
            # Whole boundary lines can only make the guard more restrictive.
            segment_lower = "\n".join(source_lines[node.lineno - 1:node.end_lineno]).casefold()
            streaming = (
                "send_event" in segment_lower
                or "subscriptions" in segment_lower
                or "subscribe" in node.name.casefold()
                or "subscribe" in ws_type.casefold()
            )
            # Discover additional declaration styles without silently granting
            # read or write permission based on a guessed schema.
            if indirect and not ws_type.startswith(domain + "/"):
                continue
            access = _custom_ws_access(ws_type, node.name)
            commands.append({
                "requires_local_read_approval": indirect,
                "type": ws_type,
                "verification": "source_only_not_runtime_registered",
                "function": node.name,
                "source": str(path.relative_to(CONFIG_ROOT)),
                "admin_required": admin_required,
                "streaming": streaming,
                "access": access,
                "required_fields": sorted(set(required_fields)),
                "optional_fields": sorted(set(optional_fields)),
                "field_rules": field_rules,
            })

    unique: dict[str, dict[str, Any]] = {}
    for command in commands:
        unique.setdefault(command["type"], command)
    items = [unique[key] for key in sorted(unique)]
    return {
        "integration_domain": domain,
        "installed": True,
        "commands": items,
        "count": len(items),
        "verification": "source_only_not_runtime_registered",
        "warning": "Commands are parsed from source. HA may not have registered them; unknown_command means the integration/handler is unavailable.",
    }


_INTEGRATION_RUNTIME_STATUS: dict[tuple[str, str], tuple[float, str]] = {}


def _record_integration_runtime(domain: str, command: str, status: str) -> None:
    now = time.monotonic()
    with _INTEGRATIONS_CACHE_LOCK:
        for key, (stamp, _) in list(_INTEGRATION_RUNTIME_STATUS.items()):
            if now - stamp >= INTEGRATION_RUNTIME_EVIDENCE_TTL:
                del _INTEGRATION_RUNTIME_STATUS[key]
        key = (domain, command)
        if key not in _INTEGRATION_RUNTIME_STATUS and len(_INTEGRATION_RUNTIME_STATUS) >= 4096:
            oldest = min(_INTEGRATION_RUNTIME_STATUS, key=lambda k: _INTEGRATION_RUNTIME_STATUS[k][0])
            del _INTEGRATION_RUNTIME_STATUS[oldest]
        _INTEGRATION_RUNTIME_STATUS[key] = (now, status)


def _observed_integration_call(domain: str, outbound: dict[str, Any], *, timeout: float) -> Any:
    # Observe only actual, already-authorized dispatches. Never probe arbitrary
    # handlers: even an empty payload can invoke a write or subscription.
    command = outbound["type"]
    try:
        result = ha_ws_command(outbound, timeout=timeout)
    except HTTPException as exc:
        error = exc.detail.get("error") if isinstance(exc.detail, dict) else None
        if isinstance(error, dict) and error.get("code") == "unknown_command":
            _record_integration_runtime(domain, command, "not_registered")
        raise
    _record_integration_runtime(domain, command, "responded")
    return result


def _runtime_registry_snapshot(*, refresh: bool = False) -> dict[str, Any]:
    # Integrated HA uses its own event-loop metadata, never the old component.
    # A failed native snapshot must not silently fall back to a legacy handler.
    native = getattr(app.state, "runtime_inventory", None)
    if native is None and not (CONFIG_ROOT / "custom_components/ha_gpt_runtime/manifest.json").is_file():
        return {"complete": False, "commands": []}
    try:
        raw = native() if native is not None else ha_ws_command({"type": "ha_gpt_runtime/list"}, timeout=10)
        if not isinstance(raw, dict) or not isinstance(raw.get("commands"), list) or len(raw["commands"]) > 4096:
            raise ValueError("Invalid runtime registry")
        rows = []
        for item in raw["commands"]:
            if not isinstance(item, dict) or not isinstance(item.get("type"), str) or not re.fullmatch(r"[a-zA-Z0-9_/-]{1,200}", item["type"]):
                raise ValueError("Invalid runtime command")
            if item["type"].split("/", 1)[0] in _INTERNAL_INTEGRATION_DOMAINS:
                continue
            fields = {}
            for key in ("required_fields", "optional_fields"):
                value = item.get(key, [])
                if not isinstance(value, list) or not all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,80}", v) and v not in {"id", "type"} for v in value):
                    raise ValueError("Invalid runtime schema")
                fields[key] = sorted(set(value))
            rows.append({"type": item["type"], **fields, "schema_known": item.get("schema_known") is True})
        return {"complete": raw.get("complete") is True, "commands": rows}
    except Exception:
        return {"complete": False, "commands": []}


def _annotate_registry(result: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    domain = result.get("integration_domain", "")
    commands = result.setdefault("commands", [])
    existing = {c["type"]: c for c in commands}
    if snapshot["complete"]:
        registered = {row["type"] for row in snapshot["commands"]}
        for command in commands:
            if command["type"] not in registered and not command.get("managed_workflow"):
                command["runtime_status"] = "not_registered"
                command["runtime_status_source"] = "live_registry"
    for row in snapshot["commands"]:
        name = row["type"]
        if name in existing:
            existing[name]["runtime_status"] = "registered"
            if existing[name].get("verification", "").endswith("_not_runtime_registered"):
                existing[name]["verification"] = existing[name]["verification"].removesuffix("_not_runtime_registered") + "_runtime_registered"
            existing[name]["runtime_status_source"] = "live_registry"
            existing[name]["runtime_schema"] = {k: v for k, v in row.items() if k != "type"}
        elif name.startswith(domain + "/"):
            # Registration alone cannot prove safety or grant any dispatch.
            commands.append({**row, "access": "unknown", "streaming": False,
                             "admin_required": None, "field_rules": {},
                             "requires_local_read_approval": True,
                             "runtime_status": "registered", "runtime_status_source": "live_registry", "verification": "runtime_registry"})
    result["count"] = len(commands)
    result["command_discovery_complete"] = snapshot["complete"]
    if snapshot["complete"] and result.get("verification") == "native_metadata_not_command_registry":
        # The registry is complete; its metadata still does not grant execution rights.
        result["verification"] = "live_runtime_registry"
        result.pop("warning", None)
    return result


def _integration_runtime_annotation(result: dict[str, Any]) -> dict[str, Any]:
    # Local grants are read on every discovery/execution; removal takes effect
    # immediately without a restart or cache expiry.
    domain = result.get("integration_domain", "")
    local = _local_integration_read_rules(domain)
    for name, fields in local.items():
        descriptor = _native_read_descriptor(name, fields)
        descriptor["verification"] = "locally_approved_not_runtime_registered"
        # Match execution precedence. Native fixed commands always win; a
        # local rule must not advertise a different schema than dispatch uses.
        if name in _NATIVE_INTEGRATION_READS.get(domain, {}):
            continue
        commands = result.setdefault("commands", [])
        existing = next((i for i, command in enumerate(commands) if command["type"] == name), None)
        if existing is None:
            commands.append(descriptor)
        else:
            commands[existing] = descriptor
    now = time.monotonic()
    with _INTEGRATIONS_CACHE_LOCK:
        for key, (stamp, _) in list(_INTEGRATION_RUNTIME_STATUS.items()):
            if now - stamp >= INTEGRATION_RUNTIME_EVIDENCE_TTL:
                del _INTEGRATION_RUNTIME_STATUS[key]
        for command in result.get("commands", []):
            command.pop("runtime_status", None)
            command.pop("runtime_status_source", None)
            state = _INTEGRATION_RUNTIME_STATUS.get((domain, command["type"]))
            if state:
                command["runtime_status"] = state[1]
                command["runtime_status_source"] = "recent_observation_not_live_registry"
    result["count"] = len(result.get("commands", []))
    return result


# Native, non-mutating commands not discoverable from custom_components source.
# HA validates payloads; do not treat a command name alone as proof of safety.
_NATIVE_INTEGRATION_READS = {
    # Official Home Assistant integration setup timings; no payload or mutation.
    "integration": {"integration/setup_info": ()},
    "hacs": {"hacs/repositories/list": (), "hacs/repository/info": ("repository_id",)},
    "marketplace": {"marketplace/repositories/list": (), "marketplace/repository/info": ("repository_id",)},
    "lovelace": {"lovelace/resources/list": ()},
    "recorder": {"recorder/list_statistic_ids": ("statistic_type",),
                 "recorder/get_statistics_metadata": ("statistic_ids",),
                 "recorder/statistics_during_period": ("statistic_ids", "start_time", "end_time", "period", "types", "units"),
                 "recorder/statistic_during_period": ("statistic_id", "start_time", "end_time", "types", "units"),
                 "recorder/validate_statistics": ()},
}


def _native_read_descriptor(command: str, fields: tuple[str, ...]) -> dict[str, Any]:
    return {"type": command, "access": "read", "streaming": False,
            "admin_required": True, "required_fields": [], "optional_fields": list(fields),
            "field_rules": {}, "verification": "native_api_not_runtime_registered"}


def _native_integration_inventory(*, refresh: bool = False) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Use HA's runtime metadata, not the presence of Python decorators.

    HA does not expose a complete registry of WS handlers over its public API.
    Config-entry inventory and loaded component inventory are separate evidence.
    An unavailable source is reported explicitly, never treated as proof of absence.
    """
    items: dict[str, dict[str, Any]] = {}
    errors = []
    def item(domain):
        if not isinstance(domain, str) or not _CUSTOM_WS_DOMAIN_RE.fullmatch(domain) or domain in _INTERNAL_INTEGRATION_DOMAINS:
            return None
        return items.setdefault(domain, {"domain": domain, "loaded_component": None, "config_entries": []})
    try:
        config = ha_request("GET", "/api/config", timeout=5)
        components = config.get("components") if isinstance(config, dict) else None
        if not isinstance(components, list):
            raise ValueError("Invalid native component inventory")
        for component in components:
            if isinstance(component, str):
                entry = item(component.split(".", 1)[0])
                if entry is not None:
                    entry["loaded_component"] = True
        for entry in items.values():
            entry["component_inventory_available"] = True
    except Exception:
        errors.append("components_unavailable")
    try:
        entries = ha_ws_command({"type": "config_entries/get"}, timeout=10)
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError("Invalid native config-entry inventory")
        for entry in entries:
            record = item(entry.get("domain"))
            if record is not None:
                record["config_entries"].append(_redact_sensitive(_safe_config_entry(entry)))
    except Exception:
        errors.append("config_entries_unavailable")
    for record in items.values():
        record["component_inventory_available"] = "components_unavailable" not in errors
        if record["component_inventory_available"] and record["loaded_component"] is None:
            record["loaded_component"] = False
    return items, errors


_PROTECTED_INTEGRATION_DISPATCH_DOMAINS = _INTERNAL_INTEGRATION_DOMAINS | {
    "auth", "websocket_api", "config", "homeassistant", "hacs", "marketplace",
    "hass_web_proxy", "hassio", "supervisor", "shell_command", "rest_command", "matter_hub", "external_services",
    "python_script", "pyscript", "command_line"}


def _local_integration_policy(domain: str) -> dict[str, Any]:
    """Private local configuration; no remote policy writes or arbitrary URLs."""
    path = BACKUP_ROOT.parent / "integration-reads.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            return {}
        if path.stat().st_size > 1024 * 1024:
            return {}
        rules = json.loads(path.read_text(encoding="utf-8"))
        rules = rules.get(domain, {}) if isinstance(rules, dict) else {}
        if not isinstance(rules, dict):
            return {}
    except (OSError, ValueError):
        return {}
    return rules


def _local_integration_read_rules(domain: str) -> dict[str, tuple[str, ...]]:
    if domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS:
        return {}
    rules = _local_integration_policy(domain).get("websocket", {})
    if not isinstance(rules, dict):
        return {}
    return {command: tuple(fields) for command, fields in rules.items()
            if isinstance(command, str) and command.startswith(domain + "/")
            and re.fullmatch(r"[a-zA-Z0-9_/-]{1,200}", command)
            and not set(command.casefold().split("/")) & {"auth", "token", "tokens", "credentials", "secret", "secrets", "proxy", "execute", "call", "subscribe"}
            and _custom_ws_access(command, "") != "write"
            and isinstance(fields, list) and all(isinstance(field, str) and field not in {"type", "id"} and re.fullmatch(r"[a-zA-Z0-9_]{1,80}", field) for field in fields)}


def _integration_discovery(domain: str, *, refresh: bool = False) -> tuple[dict[str, Any], bool]:
    domain = (domain or "").strip()
    if domain in _INTERNAL_INTEGRATION_DOMAINS:
        raise HTTPException(403, "Internal HA MCP Forge integration is not part of the public integrations API")

    if not _CUSTOM_WS_DOMAIN_RE.fullmatch(domain):
        raise HTTPException(400, "Invalid integration domain")
    lock = _INTEGRATION_SOURCE_LOCKS[hash(domain) % len(_INTEGRATION_SOURCE_LOCKS)]
    try:
        with lock:
            root = _custom_ws_component_root(domain)
            before = _custom_ws_fingerprint(root)
            with _INTEGRATIONS_CACHE_LOCK:
                cached = _INTEGRATIONS_DISCOVERY_CACHE.get(domain)
                if cached and cached[0] != before:
                    _INTEGRATIONS_DISCOVERY_CACHE.pop(domain, None)
                    for key in list(_INTEGRATION_RUNTIME_STATUS):
                        if key[0] == domain:
                            del _INTEGRATION_RUNTIME_STATUS[key]
                if not refresh and cached and cached[0] == before:
                    return _integration_runtime_annotation(copy.deepcopy(cached[1])), True
            result = _custom_ws_discover(domain)
            if before != _custom_ws_fingerprint(_custom_ws_component_root(domain)):
                raise HTTPException(503, "Integration source changed during discovery; retry")
            _extend_native_discovery(domain, result)
            with _INTEGRATIONS_CACHE_LOCK:
                if len(_INTEGRATIONS_DISCOVERY_CACHE) >= 256 and domain not in _INTEGRATIONS_DISCOVERY_CACHE:
                    _INTEGRATIONS_DISCOVERY_CACHE.pop(next(iter(_INTEGRATIONS_DISCOVERY_CACHE)))
                _INTEGRATIONS_DISCOVERY_CACHE[domain] = (before, copy.deepcopy(result))
            return _integration_runtime_annotation(result), False
    except OSError as exc:
        with _INTEGRATIONS_CACHE_LOCK:
            _INTEGRATIONS_DISCOVERY_CACHE.pop(domain, None)
        raise HTTPException(503, "Integration source metadata unavailable; retry") from exc
    except HTTPException as exc:
        with _INTEGRATIONS_CACHE_LOCK:
            previous_source = _INTEGRATIONS_DISCOVERY_CACHE.pop(domain, None)
            if previous_source or exc.status_code != 404:
                for key in list(_INTEGRATION_RUNTIME_STATUS):
                    if key[0] == domain:
                        del _INTEGRATION_RUNTIME_STATUS[key]
        if exc.status_code != 404:
            raise
        inventory, errors = _native_integration_inventory(refresh=refresh)
        record = inventory.get(domain)
        # Do not require a custom directory for native HA endpoints. HACS is
        # retained as a compatibility alias even after migration to Marketplace.
        if record is None and domain not in _NATIVE_INTEGRATION_READS:
            if errors:
                raise HTTPException(503, {"message": "Native integration inventory incomplete", "sources": errors}) from exc
            raise
        result = {"integration_domain": domain, "installed": True if record else None,
                  "commands": [], "verification": "native_metadata_not_command_registry",
                  "inventory": record, "inventory_errors": errors,
                  "warning": "Public HA API does not enumerate every registered handler."}
    _extend_native_discovery(domain, result)
    return _integration_runtime_annotation(result), False


def _extend_native_discovery(domain: str, result: dict[str, Any]) -> None:
    if domain in {"hacs", "marketplace"}:
        result["commands"] = []  # never expose repository administration here
    native = _NATIVE_INTEGRATION_READS.get(domain, {})
    existing = {c["type"] for c in result["commands"]}
    result["commands"].extend(_native_read_descriptor(c, fields) for c, fields in native.items() if c not in existing)
    if domain == "hacs":
        result["commands"].append({"type": "hacs/repository/resolve", "access": "read", "streaming": False,
            "admin_required": True, "required_fields": ["repository"],
            "optional_fields": [], "managed_workflow": True, "verification": "api_managed"})
    result["count"] = len(result["commands"])


def _integration_catalog(*, refresh: bool = False, full: bool = False, validate_source_counts: bool = True) -> tuple[list[dict[str, Any]], bool]:
    # Only compact read-only inventory is reusable inside a single batch.
    # Explicit refresh, full discovery and dispatch policy checks stay fresh.
    if not refresh and not full and getattr(_BATCH_LOCAL, "shared", None) is not None:
        key = "integrations:compact-catalog:" + str(bool(validate_source_counts))
        return _batch_cached(key, lambda: _integration_catalog_live(
            refresh=False, full=False, validate_source_counts=validate_source_counts))
    return _integration_catalog_live(refresh=refresh, full=full, validate_source_counts=validate_source_counts)


def _integration_catalog_live(*, refresh: bool = False, full: bool = False, validate_source_counts: bool = True) -> tuple[list[dict[str, Any]], bool]:
    # Query HA and enumerate manifests anew across requests. No TTL or event
    # subscription can hide external HA changes.
    cache_hit = False
    base = CONFIG_ROOT / "custom_components"
    compact = []
    if base.is_dir() and base.resolve() == base:
        for child in sorted(base.iterdir(), key=lambda item: item.name):
            if not child.is_dir() or child.resolve() != child or not _CUSTOM_WS_DOMAIN_RE.fullmatch(child.name):
                continue
            if child.name in _INTERNAL_INTEGRATION_DOMAINS:
                continue
            manifest_path = child / "manifest.json"
            if not manifest_path.is_file() or manifest_path.is_symlink():
                continue
            # Every installed manifest belongs in the inventory, even
            # when the integration has no statically recognizable WS API.
            item: dict[str, Any] = {"domain": child.name, "custom_installed": True}
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(manifest, dict):
                    if isinstance(manifest.get("name"), str):
                        item["name"] = manifest["name"]
                    if isinstance(manifest.get("version"), str):
                        item["version"] = manifest["version"]
            except Exception:
                pass
            item["command_count"] = None
            item["discovery_cached"] = False
            compact.append(item)
    native, errors = _native_integration_inventory(refresh=refresh)
    merged = {item["domain"]: item for item in compact}
    for domain, record in native.items():
        merged[domain] = {**merged.get(domain, {"command_count": None, "discovery_cached": False}), **record}
    for item in merged.values():
        item["inventory_errors"] = errors
        item.setdefault("loaded_component", None if "components_unavailable" in errors else False)
        item.setdefault("config_entries", [])
        item.setdefault("component_inventory_available", "components_unavailable" not in errors)
    compact = [merged[domain] for domain in sorted(merged)]
    # Report source-cache counts only after checking that its files still
    # match. A deleted/updated component is never represented as a fresh hit.
    custom_domains = {row["domain"] for row in compact if row.get("custom_installed")}
    with _INTEGRATIONS_CACHE_LOCK:
        for domain in list(_INTEGRATIONS_DISCOVERY_CACHE):
            if domain not in custom_domains:
                _INTEGRATIONS_DISCOVERY_CACHE.pop(domain, None)
        cached_sources = dict(_INTEGRATIONS_DISCOVERY_CACHE)
    for item in compact if validate_source_counts and not full else []:
        domain = item["domain"]
        cached = cached_sources.get(domain)
        if not item.get("custom_installed") or not cached:
            continue
        try:
            valid = cached[0] == _custom_ws_fingerprint(_custom_ws_component_root(domain))
        except (OSError, HTTPException):
            valid = False
        item["command_count"] = cached[1].get("count", 0) if valid else None
        item["discovery_cached"] = valid

    if not full:
        return compact, cache_hit

    detailed: list[dict[str, Any]] = []
    for base_item in compact:
        domain = base_item["domain"]
        try:
            if base_item.get("custom_installed"):
                discovery, _ = _integration_discovery(domain, refresh=refresh)
            else:
                discovery = _integration_runtime_annotation({"integration_domain": domain,
                    "commands": [_native_read_descriptor(c, fields) for c, fields in _NATIVE_INTEGRATION_READS.get(domain, {}).items()]})
        except HTTPException as exc:
            detailed.append({**base_item, "discovery_error": exc.status_code})
            continue
        detailed.append({
            **base_item,
            "command_count": discovery["count"],
            "discovery_cached": True,
            "read_count": sum(item["access"] == "read" and not item["streaming"] for item in discovery["commands"]),
            "write_or_unknown_count": sum(item["access"] != "read" and not item["streaming"] for item in discovery["commands"]),
            "streaming_count": sum(bool(item["streaming"]) for item in discovery["commands"]),
        })
    return detailed, cache_hit

def _catalog_matches(row, tokens):
    if not tokens:
        return True
    haystack = json.dumps(row, ensure_ascii=False).casefold()
    return all(token in haystack for token in tokens)


def _integration_function_catalog(*, domain: str | None = None, q: str | None = None,
                                  refresh: bool = False) -> dict[str, Any]:
    """Discover callable interfaces without invoking a service or WS handler.

    HA supplies runtime service descriptors, not a public enumeration of every
    WS/HTTP handler. Distinguish source evidence, local review and native
    registration. Metadata must never grant authorization.
    """
    if domain is not None and (not isinstance(domain, str) or not _CUSTOM_WS_DOMAIN_RE.fullmatch(domain)):
        raise HTTPException(422, "Invalid integration domain")
    if q is not None and not isinstance(q, str):
        raise HTTPException(422, "Function search query must be a string")
    if domain in _INTERNAL_INTEGRATION_DOMAINS:
        raise HTTPException(403, "Internal integration is protected")
    if domain in native_management.DOMAINS and domain not in {*native_management.CONFIG_DOMAINS,"assist_pipeline"}:
        rows=native_management.descriptors(domain)
        functions=[row for row in rows if _catalog_matches(row,[part.casefold() for part in (q or "").split() if part])]
        return {"mode":"functions","functions":functions,"total_count":len(functions),"metadata_grants_access":False}
    if domain in {"forge_journal","forge_workflows","forge_files","forge_config_history","forge_knowledge"}:
        rows=_journal_commands() if domain=="forge_journal" else _workflow_commands() if domain=="forge_workflows" else _asset_commands() if domain=="forge_files" else _config_history_commands() if domain=="forge_config_history" else _knowledge_commands()
        functions=[row for row in rows if _catalog_matches(row,[part.casefold() for part in (q or "").split() if part])]
        return {"mode":"functions","functions":functions,"total_count":len(functions),"metadata_grants_access":False}
    if domain == "external_services":
        if __package__:
            from .supervisor_apps import function_descriptor
        else:
            from supervisor_apps import function_descriptor
        functions = [row for row in [function_descriptor(), *_external_log_descriptors()]
                     if _catalog_matches(row, [part.casefold() for part in (q or "").split() if part])]
        return {"mode": "functions", "functions": functions, "total_count": len(functions), "metadata_grants_access": False}
    if domain == "matter_hub":
        if __package__:
            from .matter_hub import COMMANDS, OPTIONAL_FIELDS, descriptor
        else:
            from matter_hub import COMMANDS, OPTIONAL_FIELDS, descriptor
        external = descriptor()
        functions = [{"domain": domain, "name": name, "transport": "integration_read",
                      "evidence": "external_service_adapter", "access": "read",
                      "configured": external["configured"], "required_fields": list(fields), "optional_fields": list(OPTIONAL_FIELDS.get(name, ())),
                      "call": {"type": "integration", "domain": domain, "command": name}}
                     for name, fields in COMMANDS.items()]
        if q:
            functions = [row for row in functions if _catalog_matches(row, q.casefold().split())]
        return {"mode": "functions", "functions": functions, "total_count": len(functions),
                "metadata_grants_access": False, "external_service": external}
    started = time.perf_counter()
    catalog, inventory_cache_hit = _integration_catalog(refresh=refresh, validate_source_counts=False)
    performance = {"inventory_ms": round((time.perf_counter() - started) * 1000, 2),
                   "inventory_cache_hit": inventory_cache_hit,
                   "inventory_freshness": "live_per_request",
                   "source_cache_validation": "file_metadata_per_use",
                   "custom_discovery_hits": 0, "custom_discovery_misses": 0,
                   "custom_discovery_errors": 0, "custom_discovery_ms": 0.0}
    selected = {row["domain"]: row for row in catalog
                if domain is None or row["domain"] == domain}
    errors = sorted({error for row in catalog for error in row.get("inventory_errors", [])})
    if not catalog:
        _, inventory_errors = _native_integration_inventory(refresh=refresh)
        errors.extend(inventory_errors)
    if domain == "hacs" and "hacs" not in selected and any(row["domain"] == "marketplace" for row in catalog):
        selected["hacs"] = {"domain": "hacs", "custom_installed": False}
    functions = []
    # Native service metadata contains selectors and required fields. Do not
    # include arbitrary example/default values or integration code.
    services_started = time.perf_counter()
    try:
        groups = ha_request("GET", "/api/services", timeout=10)
        if not isinstance(groups, list):
            raise ValueError("Invalid native services list")
    except Exception:
        groups = []
        errors.append("services_unavailable")
    performance["services_ms"] = round((time.perf_counter() - services_started) * 1000, 2)
    for group in groups:
        if not isinstance(group, dict):
            continue
        owner = group.get("domain")
        if (not isinstance(owner, str) or not _CUSTOM_WS_DOMAIN_RE.fullmatch(owner)
                or owner in _INTERNAL_INTEGRATION_DOMAINS or (domain is not None and owner != domain)):
            continue
        services = group.get("services")
        if not isinstance(services, dict):
            continue
        for name, metadata in services.items():
            if not isinstance(name, str) or not _CUSTOM_WS_DOMAIN_RE.fullmatch(name) or not isinstance(metadata, dict):
                continue
            guarded_firmware = (owner, name) == ("update", "install")
            blocked = _dangerous_service(owner, name) and not guarded_firmware
            fields = metadata.get("fields")
            fields = fields if isinstance(fields, dict) else {}
            schema = {field: _integration_result_redact({key: value for key, value in desc.items()
                       if key in {"name", "description", "required", "selector", "advanced"}})
                       for field, desc in fields.items() if isinstance(field, str) and isinstance(desc, dict)}
            row = {"domain": owner, "name": owner + "." + name, "transport": "service",
                   "evidence": "runtime_service_registry", "access": "blocked" if blocked else "write_or_response",
                   "schema": {"fields": schema, "target": _integration_result_redact(metadata.get("target")),
                              "response": _integration_result_redact(metadata.get("response"))},
                   "description": _integration_result_redact(metadata.get("description", "")),
                   "required_fields": sorted(field for field, desc in fields.items()
                                             if isinstance(desc, dict) and desc.get("required") is True),
                   "authorization": "existing_service_policy_and_write_approval"}
            if guarded_firmware:
                row["authorization"] = "explicit_device_firmware_targets; runtime_registry_and_version_check"
            if not blocked:
                row["call"] = {"tool": "ha_service", "body": {"domain": owner, "service": name}}
            functions.append(row)
    runtime_started = time.perf_counter()
    runtime_snapshot = _runtime_registry_snapshot(refresh=refresh)
    performance["runtime_registry_ms"] = round((time.perf_counter() - runtime_started) * 1000, 2)
    # Global search does not re-fetch every native config-entry inventory.
    # Custom discovery is cached; each explicit refresh rescans it once.
    for owner, record in selected.items():
        try:
            if record.get("custom_installed"):
                discovery_started = time.perf_counter()
                try:
                    discovery, hit = _integration_discovery(owner, refresh=refresh)
                except HTTPException:
                    performance["custom_discovery_errors"] += 1
                    raise
                else:
                    performance["custom_discovery_hits" if hit else "custom_discovery_misses"] += 1
                finally:
                    performance["custom_discovery_ms"] += (time.perf_counter() - discovery_started) * 1000
            else:
                discovery = _integration_runtime_annotation({"integration_domain": owner,
                    "commands": [_native_read_descriptor(c, fields) for c, fields in _NATIVE_INTEGRATION_READS.get(owner, {}).items()]})
        except HTTPException as exc:
            errors.append(f"{owner}:discovery_failed:{exc.status_code}")
            discovery = {"commands": []}
        discovery = _annotate_registry(discovery, runtime_snapshot)
        generic = {"@details": ([], []), "@logs": ([], ["level", "include_messages"]), "@error_log": ([], ["level", "include_messages"])}
        if owner not in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS - {"hass_web_proxy", "hacs", "marketplace"}:
            generic["@configuration"] = ([], ["entry_id"])
        if owner not in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS:
            generic["@diagnostics"] = (["entry_id"], ["include_values"])
        if owner == "hass_web_proxy":
            generic["@http_access_log"] = ([], ["method", "status"])
        if owner == "recorder":
            generic["@statistics_diagnostics"] = ([], ["q", "mode"])
            generic["@statistics_migration_preview"] = (["source", "target", "start_time", "end_time"], [])
            generic["@statistics_native_prepend_plan"] = (["source", "target", "start_time", "end_time"], [])
            generic["@statistics_merge_plan"] = (["source", "target", "output", "start_time", "end_time"], [])
            generic["@statistics_export"] = (["statistic_id", "start_time", "end_time", "period"], [])
        for name, rule in _local_http_rules(owner).items():
            generic[name] = ([], rule["query_fields"])
        for name, (required, optional) in generic.items():
            functions.append({"domain": owner, "name": name, "transport": "integration_read",
                              "evidence": "api_managed" if not name.startswith("@http/") else "local_review",
                              "access": "read", "required_fields": required, "optional_fields": optional,
                              "call": {"type": "integration", "domain": owner, "command": name}})
        if owner in {"lovelace", "hacs", "marketplace"}:
            for critical_command in ("@critical_prepare", "@critical_execute"):
                functions.append({"domain": owner, "name": critical_command, "transport": "integration_action",
                    "evidence": "api_managed", "access": "confirmation_required", "authorization": "two_step_critical_plan",
                    "actions": ["create", "update", "delete", "delete_many"] if owner == "lovelace" else ["register", "install", "uninstall", "unregister"],
                    "call": {"tool": "ha_integration", "body": {"domain": owner, "command": critical_command,
                        "confirm_write": critical_command == "@critical_execute"}}})
        local_read_rules = None
        for command in discovery.get("commands", []):
            name = command["type"]
            prefix = name.split("/", 1)[0]
            # Mirror existing dispatch guards. Source-derived access is a
            # heuristic, not runtime proof or a new permission.
            protected = (owner in _INTERNAL_INTEGRATION_DOMAINS or prefix in _INTERNAL_INTEGRATION_DOMAINS
                or owner in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS - {"hacs", "marketplace"}
                or prefix in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS - {"hacs", "marketplace"}
                or (owner in {"hacs", "marketplace"} or prefix in {"hacs", "marketplace"})
                    and not (name in _NATIVE_INTEGRATION_READS.get(owner, {}) or (owner == "hacs" and name == "hacs/repository/resolve"))
                or any(name in entries and owner != native for native, entries in _NATIVE_INTEGRATION_READS.items()))
            needs_local = command.get("requires_local_read_approval", False)
            if needs_local and not protected and not command.get("streaming") and local_read_rules is None:
                local_read_rules = _local_integration_read_rules(owner)
            blocked = protected or bool(command.get("streaming")) or (needs_local and name not in (local_read_rules or {}))
            required_fields = command.get("required_fields", [])
            if name == "recorder/statistics_during_period" and owner == "recorder":
                required_fields = ["statistic_ids", "start_time", "period"]
            elif name == "recorder/statistic_during_period" and owner == "recorder":
                required_fields = ["statistic_id"]
            row = {"domain": owner, "name": name, "transport": "websocket",
                   "evidence": command.get("verification", "source_only_not_runtime_registered"),
                   "access": "blocked" if blocked else command.get("access", "unknown"),
                   "required_fields": required_fields,
                   "optional_fields": [field for field in command.get("optional_fields", []) if field not in required_fields],
                   "field_rules": _integration_result_redact(command.get("field_rules", {})),
                   "runtime_status": command.get("runtime_status"),
                   "runtime_status_source": command.get("runtime_status_source"),
                   "authorization": "existing_integration_policy",
                   "read_classification": "source_name_heuristic" if command.get("verification", "").startswith("source_only_") else "native_or_local_policy"}
            if not blocked and row["access"] == "read":
                row["call"] = {"type": "integration", "domain": owner, "command": name}
            elif not blocked:
                row["call"] = {"tool": "ha_integration", "body": {"domain": owner, "command": name, "confirm_write": True}}
            functions.append(row)
    if domain in (None, "matter_hub"):
        if __package__:
            from .matter_hub import COMMANDS, OPTIONAL_FIELDS, descriptor
        else:
            from matter_hub import COMMANDS, OPTIONAL_FIELDS, descriptor
        external = descriptor()
        for name, fields in COMMANDS.items():
            functions.append({"domain": "matter_hub", "name": name, "transport": "integration_read",
                              "evidence": "external_service_adapter", "access": "read",
                              "configured": external["configured"], "required_fields": list(fields), "optional_fields": list(OPTIONAL_FIELDS.get(name, ())),
                              "call": {"type": "integration", "domain": "matter_hub", "command": name}})
    if domain is None:
        if __package__:
            from .supervisor_apps import function_descriptor
        else:
            from supervisor_apps import function_descriptor
        functions.append(function_descriptor())
        functions.extend(_journal_commands())
        functions.extend(_workflow_commands())
        functions.extend(_knowledge_commands())
        functions.extend(_asset_commands())
        functions.extend(_config_history_commands())
        for managed_domain in native_management.DOMAINS:functions.extend(native_management.descriptors(managed_domain))
    elif domain in native_management.DOMAINS:
        functions.extend(native_management.descriptors(domain))
    if domain in (None,"shelly"):
        functions.append({"domain":"shelly","name":"@rpc_read","transport":"integration_read","access":"read","required_fields":["device_id","command"],"optional_fields":["params"],"call":{"type":"integration","domain":"shelly","command":"@rpc_read"}})
    if q is not None:
        tokens = [part.casefold() for part in q.split() if part]
        functions = [row for row in functions if _catalog_matches(row, tokens)]
    functions.sort(key=lambda row: (row["domain"], row["transport"], row["name"]))
    performance["custom_discovery_ms"] = round(performance["custom_discovery_ms"], 2)
    performance["total_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return {"mode": "functions", "functions": functions, "total_count": len(functions),
            "performance": performance,
            "inventory_errors": sorted(set(errors)), "service_registry_available": "services_unavailable" not in errors,
            "websocket_discovery_complete": runtime_snapshot["complete"], "http_discovery_complete": False,
            "runtime_registry_unassigned": [r for r in runtime_snapshot["commands"] if r["type"].split("/", 1)[0] not in selected] if domain is None else [],
            "metadata_grants_access": False}


def _integration_details(domain: str, *, refresh: bool = False) -> dict[str, Any]:
    """One read-only view over the runtime registries and service catalog.

    List all entities including disabled ones; never initiate config flows to
    read fields. Partial data is labelled, not mistaken for an empty inventory.
    """
    discovery, _ = _integration_discovery(domain, refresh=refresh)
    discovery = _annotate_registry(discovery, _runtime_registry_snapshot(refresh=refresh))
    inventory, errors = _native_integration_inventory(refresh=refresh)
    record = inventory.get(domain, {"domain": domain, "config_entries": [], "loaded_component": None})
    entry_ids = {e["entry_id"] for e in record.get("config_entries", []) if e.get("entry_id")}
    entities, devices, services = None, None, None
    try:
        rows = _entity_registry_list_snapshot()
        if not isinstance(rows, list):
            raise ValueError("Invalid entity registry")
        entities = [_redact_sensitive({k: e[k] for k in ("entity_id", "platform", "device_id", "config_entry_id", "disabled_by", "hidden_by", "area_id", "name", "original_name") if k in e})
                    for e in rows if isinstance(e, dict) and (e.get("platform") == domain or e.get("config_entry_id") in entry_ids)]
    except Exception:
        errors.append("entity_registry_unavailable")
    try:
        rows = ha_ws_command({"type": "config/device_registry/list"}, timeout=15)
        if not isinstance(rows, list):
            raise ValueError("Invalid device registry")
        device_ids = {e.get("device_id") for e in entities or [] if e.get("device_id")}
        devices = [_redact_sensitive({k: d[k] for k in ("id", "name", "name_by_user", "manufacturer", "model", "area_id", "disabled_by") if k in d})
                   for d in rows if isinstance(d, dict) and (d.get("id") in device_ids or entry_ids.intersection(d.get("config_entries") or []))]
    except Exception:
        errors.append("device_registry_unavailable")
    try:
        groups = ha_request("GET", "/api/services", timeout=10)
        if not isinstance(groups, list):
            raise ValueError("Invalid services list")
        services = [_redact_sensitive(g) for g in groups if isinstance(g, dict) and g.get("domain") == domain]
    except Exception:
        errors.append("services_unavailable")
    return {"domain": domain, "inventory": record, "commands": discovery.get("commands", []),
            "entities": entities, "devices": devices, "services": services,
            "inventory_errors": errors, "complete": not errors,
            "command_discovery_complete": discovery["command_discovery_complete"]}


def _local_http_rules(domain: str) -> dict[str, dict[str, Any]]:
    if domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS:
        return {}
    raw = _local_integration_policy(domain).get("http", {})
    if not isinstance(raw, dict):
        return {}
    rules = {}
    for name, rule in raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_]{1,80}", name) or not isinstance(rule, dict):
            continue
        path = rule.get("path")
        fields = rule.get("query_fields", [])
        # Exactly a fixed, integration-owned path. No URL, redirect, path
        # variables, encoded delimiters, proxy targets or arbitrary headers.
        if not isinstance(path, str) or not re.fullmatch(r"/api/" + re.escape(domain) + r"(?:/[a-zA-Z0-9_-]+)+/?", path):
            continue
        if set(path.casefold().split("/")) & {"proxy", "token", "tokens", "auth", "credentials", "secret", "secrets", "download", "execute", "call", "redirect", "forward"}:
            continue
        if not isinstance(fields, list) or not all(isinstance(f, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,80}", f) and f.casefold() not in {"url", "uri", "host", "path", "target", "endpoint", "redirect", "proxy", "method"} for f in fields):
            continue
        rules["@http/" + name] = {"path": path, "query_fields": fields}
    return rules


def _integration_local_http(domain: str, command: str, payload: dict[str, Any], *, timeout: float) -> Any:
    rule = _local_http_rules(domain).get(command)
    if rule is None:
        raise HTTPException(403, "HTTP read has no locally approved exact route")
    if set(payload) - set(rule["query_fields"]) or any(type(value) not in (str, int, float, bool) for value in payload.values()):
        raise HTTPException(422, "HTTP read query fields not approved")
    if len(json.dumps(payload, ensure_ascii=False).encode()) > _CUSTOM_WS_MAX_PAYLOAD_BYTES:
        raise HTTPException(413, "Integration payload too large")
    # The existing HA client does not follow redirects by default. Check
    # explicitly; do not expose redirect URLs or raw HTML/response headers.
    response = _ha_http_response("GET", rule["path"], params=payload, timeout=timeout)
    if response.status_code != 200:
        raise HTTPException(502, {"message": "Approved integration HTTP read failed", "upstream_status": response.status_code})
    try:
        result = response.json()
    except ValueError:
        raise HTTPException(502, "Approved integration endpoint did not return JSON")
    return _integration_result_redact(result)


def _integration_config_fields(domain: str) -> list[str]:
    # These four documented Web Proxy options are metadata, not proxy access.
    # All other domains can opt in exact fields locally without a code patch.
    if domain == "hass_web_proxy":
        return ["dynamic_urls", "ssl_verification", "ssl_ciphers", "url_patterns"]
    if domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS:
        return []
    fields = _local_integration_policy(domain).get("config_fields", [])
    return [f for f in fields if isinstance(f, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,80}", f)
            and not any(word in f.casefold() for word in SENSITIVE_KEYWORDS | {"credential", "cookie", "private", "header", "key", "auth"})] if isinstance(fields, list) else []


def _safe_integration_config_value(value: Any) -> Any:
    # URL patterns can themselves contain credentials, query secrets or userinfo.
    # Suppress those strings entirely. Never return nested arbitrary objects from
    # storage: their field names and meaning are not part of the approval.
    if isinstance(value, str):
        if "@" in value or "?" in value or "#" in value or _SENSITIVE_TEXT_RE.search(value):
            return "***REDACTED***"
        return _redact_sensitive(value)
    if value is None or type(value) in (bool, int, float):
        return value
    if isinstance(value, list) and all(v is None or type(v) in (str, bool, int, float) for v in value):
        return [_safe_integration_config_value(v) for v in value]
    return "***WITHHELD_COMPLEX_VALUE***"


def _integration_result_redact(value: Any) -> Any:
    """Extra conservative redaction on newly exposed integration results."""
    if isinstance(value, dict):
        return {key: ("***REDACTED***" if any(word in str(key).casefold() for word in
                    SENSITIVE_KEYWORDS | {"credential", "cookie", "private_key", "privatekey", "auth_header", "client_secret", "access_key", "session_key"})
                    else _integration_result_redact(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [_integration_result_redact(item) for item in value]
    if isinstance(value, str):
        if re.search(r"(?i)\b(?:https?|rtsp|mqtt)://[^\s/]+@|\bBearer\s+\S+|-----BEGIN [^-]+PRIVATE KEY-----", value):
            return "***REDACTED***"
        if re.search(r"(?i)[?&](?:token|access_token|auth|password|api_key|key|signature|secret)=", value):
            return "***REDACTED***"
        return _redact_known_secrets(value)
    return value


def _integration_diagnostics(domain: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    if domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS:
        raise HTTPException(403, "Integration diagnostics are protected")
    if set(payload) - {"entry_id", "include_values"} or not isinstance(payload.get("entry_id"), str) or type(payload.get("include_values", False)) is not bool:
        raise HTTPException(422, "entry_id and optional include_values are required")
    entry_id = payload["entry_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", entry_id) or not any(e.get("entry_id") == entry_id for e in _config_entries_for_domain(domain)):
        raise HTTPException(404, "Config entry not found in integration")
    include_values = payload.get("include_values", False)
    if include_values and _local_integration_policy(domain).get("diagnostics") is not True:
        raise HTTPException(403, "Full diagnostics need local review; field inventory is available without approval")
    response = _ha_http_response("GET", "/api/diagnostics/config_entry/" + entry_id, timeout=timeout)
    if response.status_code != 200:
        raise HTTPException(404 if response.status_code == 404 else 502,
                            {"message": "Native diagnostics unavailable", "upstream_status": response.status_code})
    try:
        document = response.json()
    except ValueError:
        raise HTTPException(502, "Native diagnostics did not return JSON")
    if not isinstance(document, dict):
        raise HTTPException(502, "Unexpected native diagnostic document")
    if include_values:
        return {"entry_id": entry_id, "data": _integration_result_redact(document), "full_values": True,
                "note": "HA integration diagnostics and best-effort API redaction; local approval is required because integrations may include sensitive values."}
    # Only ordinary top-level field names; no arbitrary list/object keys or values.
    data = document.get("data")
    fields = [k for k in data if isinstance(k, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", k)
              and not any(word in k.casefold() for word in SENSITIVE_KEYWORDS)] if isinstance(data, dict) else []
    return {"entry_id": entry_id, "full_values": False, "data_fields": sorted(fields),
            "data_type": type(data).__name__, "diagnostics_available": True}


def _integration_configuration(domain: str, *, entry_id: str | None = None) -> dict[str, Any]:
    """Read exact HA config-entry metadata without launching an options flow.

    Never relay .storage documents. Only explicitly allowed scalar fields are
    returned; entry selection is constrained to its native registered domain.
    """
    if domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS - {"hass_web_proxy", "hacs", "marketplace"}:
        raise HTTPException(403, "Integration configuration is protected")
    entries = _config_entries_for_domain(domain)
    ids = {e.get("entry_id") for e in entries if isinstance(e.get("entry_id"), str)}
    if entry_id is not None and entry_id not in ids:
        raise HTTPException(404, "Config entry not found in integration")
    fields = _integration_config_fields(domain)
    path = CONFIG_ROOT / ".storage" / "core.config_entries"
    if path.resolve() != path or not path.is_file():
        raise HTTPException(404, "Config-entry storage unavailable")
    # Explicit memory budget, not a silently truncated result.
    with path.open("rb") as handle:
        raw = handle.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        raise HTTPException(413, "Config-entry storage exceeds safe read budget")
    try:
        stored = json.loads(raw)["data"]["entries"]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(502, "Unrecognized Home Assistant config-entry storage")
    if not isinstance(stored, list):
        raise HTTPException(502, "Unrecognized Home Assistant config-entry storage")
    results = []
    for row in stored:
        if not isinstance(row, dict) or row.get("domain") != domain or row.get("entry_id") not in ids or (entry_id is not None and row.get("entry_id") != entry_id):
            continue
        item = {"entry_id": row["entry_id"]}
        for section in ("data", "options"):
            values = row.get(section, {})
            if not isinstance(values, dict):
                values = {}
            item[section] = {field: _safe_integration_config_value(values[field]) for field in fields if field in values}
            item[section + "_fields"] = sorted(k for k in values if isinstance(k, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", k)
                and not any(word in k.casefold() for word in SENSITIVE_KEYWORDS | {"credential", "cookie", "private_key", "auth"}))
            item[section + "_withheld_count"] = len(values) - len(item[section])
        results.append(item)
    if entry_id is not None and not results:
        raise HTTPException(409, "Config entry changed during read")
    return {"domain": domain, "entries": results, "approved_fields": fields,
            "source": "local_config_entry_snapshot", "raw_storage_exposed": False,
            "complete": len(results) == (1 if entry_id else len(ids)),
            "runtime_dynamic_config_included": False}


def _integration_command_info(domain: str, command_type: str, *, refresh: bool = False) -> tuple[dict[str, Any], bool]:
    native_fields = _NATIVE_INTEGRATION_READS.get(domain, {}).get(command_type)
    if native_fields is not None:
        return _native_read_descriptor(command_type, native_fields), False
    local_fields = _local_integration_read_rules(domain).get(command_type)
    if local_fields is not None:
        descriptor = _native_read_descriptor(command_type, local_fields)
        descriptor["verification"] = "locally_approved_not_runtime_registered"
        return descriptor, False
    discovery, cache_hit = _integration_discovery(domain, refresh=refresh)
    command = next((item for item in discovery["commands"] if item["type"] == command_type), None)
    if command is None:
        raise HTTPException(404, {
            "message": "Integration command not found",
            "domain": domain,
            "command": command_type,
            "available_commands": [item["type"] for item in discovery["commands"]],
        })
    return command, cache_hit


def _integration_validate_payload(command: dict[str, Any], payload: Any) -> dict[str, Any]:
    payload = copy.deepcopy(payload or {})
    if not isinstance(payload, dict):
        raise HTTPException(400, "payload must be an object")
    if "type" in payload or "id" in payload:
        raise HTTPException(400, "payload must not contain reserved keys type/id")
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > _CUSTOM_WS_MAX_PAYLOAD_BYTES:
        raise HTTPException(413, "Integration payload is too large")

    if command.get("verification") in {"native_api_not_runtime_registered", "locally_approved_not_runtime_registered"}:
        if set(payload) - set(command["optional_fields"]):
            raise HTTPException(422, "Unsupported integration payload field")
    missing = [field for field in command["required_fields"] if field not in payload]
    if missing:
        raise HTTPException(400, {"message": "Required integration payload fields are missing", "fields": missing})

    for field, rule in (command.get("field_rules") or {}).items():
        if field not in payload or not isinstance(rule, dict):
            continue
        allowed = rule.get("allowed_values")
        if isinstance(allowed, list) and payload[field] not in allowed:
            raise HTTPException(400, {
                "message": "Integration payload field has an unsupported value",
                "field": field,
                "allowed_values": allowed,
            })
    return payload


# Installing third-party executable integration code is a local administrative action.
_HACS_REPO_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$")
_HACS_READ_COMMANDS = frozenset({"hacs/repositories/list", "hacs/repository/info"})


def _store_read(outbound: dict[str, Any], *, timeout: float) -> Any:
    try:
        return _observed_integration_call(outbound["type"].split("/", 1)[0], outbound, timeout=timeout)
    except HTTPException as exc:
        detail = exc.detail
        error = detail.get("error") if isinstance(detail, dict) else None
        if outbound["type"].startswith("hacs/") and isinstance(error, dict) and error.get("code") == "unknown_command":
            return _observed_integration_call("marketplace", {**outbound, "type": "marketplace/" + outbound["type"].split("/", 1)[1]}, timeout=timeout)
        raise


def _hacs_lookup(repository: str, *, timeout: float = 60.0) -> dict[str, Any] | None:
    items = _store_read({"type": "hacs/repositories/list"}, timeout=timeout)
    if not isinstance(items, list):
        raise HTTPException(502, "HACS repositories/list returned an unexpected response")
    matches = [entry for entry in items if isinstance(entry, dict) and
               str(entry.get("full_name", "")).casefold() == repository.casefold()]
    if len(matches) > 1:
        raise HTTPException(409, "HACS returned duplicate repository names")
    if not matches:
        return None
    item = matches[0]
    repo_id = str(item.get("id") or "")
    if not repo_id.isdecimal():
        raise HTTPException(502, "HACS repository entry is missing a numeric ID")
    return item


def _hacs_resolve(payload: dict[str, Any] | None, *, timeout: float) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(422, "payload must be an object")
    repository = str(payload.get("repository") or payload.get("full_name") or "").strip()
    if not _HACS_REPO_NAME_RE.fullmatch(repository) or len(repository) > 180:
        raise HTTPException(422, "repository must be a GitHub owner/name path")
    existing = _hacs_lookup(repository, timeout=max(5.0, min(120.0, float(timeout))))
    return {"status": "ok", "repository": repository, "found": existing is not None,
            "repository_id": str(existing["id"]) if existing else None,
            "installed": bool(existing.get("installed")) if existing else False}


def _statistics_diagnostics(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Correlate native statistics, registry, states and native validation.

    Missing entity evidence is not a deletion recommendation: an external
    statistic, disabled entity or temporarily unloaded integration can be valid.
    No statistics update, validation-issue update or database access occurs.
    """
    if set(payload) - {"q", "mode"} or not isinstance(payload.get("q", ""), str) or payload.get("mode", "all") not in ("all", "issues"):
        raise HTTPException(422, "Statistics diagnostics supports q and mode=all/issues")
    stats = ha_ws_command({"type": "recorder/list_statistic_ids"}, timeout=30)
    if not isinstance(stats, list) or any(not isinstance(row, dict) or not isinstance(row.get("statistic_id"), str) for row in stats):
        raise HTTPException(502, "Invalid native statistics inventory")
    if len({row["statistic_id"] for row in stats}) != len(stats):
        raise HTTPException(502, "Duplicate native statistic IDs")
    errors = []
    def index(reader, key, label):
        try:
            rows = reader()
            if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get(key), str) for row in rows):
                raise ValueError("Invalid native inventory")
            return {row[key]: row for row in rows}
        except Exception:
            errors.append(label + "_unavailable")
            return None
    registry = index(lambda: ha_ws_command({"type": "config/entity_registry/list"}, timeout=15), "entity_id", "registry")
    states = index(lambda: ha_request("GET", "/api/states", timeout=15), "entity_id", "states")
    try:
        validation = ha_ws_command({"type": "recorder/validate_statistics"}, timeout=30)
        if not isinstance(validation, dict):
            raise ValueError("Unexpected validation structure")
    except Exception:
        errors.append("native_validation_unavailable")
        validation = None
    findings = []
    counts = Counter()
    for meta in stats:
        ident = meta["statistic_id"]
        entity_like = bool(re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z0-9_]+", ident))
        reg = registry.get(ident) if registry is not None and entity_like else None
        state = states.get(ident) if states is not None and entity_like else None
        if not entity_like:
            relation = "non_entity_statistic"
        elif reg is not None and state is not None:
            relation = "registered_with_state"
        elif reg is not None:
            relation = "registered_without_state" if states is not None else "state_inventory_unavailable"
        elif state is not None:
            relation = "state_without_registry" if registry is not None else "registry_unavailable"
        elif registry is not None and states is not None:
            relation = "no_current_entity_evidence"
        else:
            relation = "entity_evidence_incomplete"
        native_issues = validation.get(ident, []) if validation is not None else None
        stored_unit = meta.get("unit_of_measurement")
        state_unit = (state.get("attributes") or {}).get("unit_of_measurement") if state and isinstance(state.get("attributes"), dict) else None
        observations = []
        if relation == "no_current_entity_evidence":
            observations.append("no_current_entity_evidence")
        if relation == "registered_without_state" and not reg.get("disabled_by"):
            observations.append("registered_entity_has_no_state")
        if native_issues:
            observations.append("native_validation_issue")
        if isinstance(stored_unit, str) and isinstance(state_unit, str) and stored_unit != state_unit:
            observations.append("unit_differs_review_conversion")
        counts[relation] += 1
        row = {"statistic_id": ident, "metadata": meta, "entity_relation": relation,
               "disabled_by": reg.get("disabled_by") if reg else None,
               "state_available": state is not None if states is not None and entity_like else None,
               "current_unit": state_unit, "native_issues": native_issues, "observations": observations}
        row = _integration_result_redact(row)
        if payload.get("mode", "all") == "issues" and not observations:
            continue
        if payload.get("q") and payload["q"].casefold() not in json.dumps(row, ensure_ascii=False).casefold():
            continue
        findings.append(row)
    findings.sort(key=lambda row: row["statistic_id"])
    return findings, {"inventory_count": len(stats), "matching_count": len(findings), "relation_counts": dict(counts),
                      "inventory_errors": errors, "complete": not errors, "read_only": True,
                      "note": "Observations are not proof of orphaning or incompatible units; no statistics changed."}


def _statistics_export(payload: dict[str, Any], *, inventory=None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Export bounded native statistic rows and metadata without mutating HA."""
    import math
    if set(payload) != {"statistic_id", "start_time", "end_time", "period"}:
        raise HTTPException(422, "statistic_id, start_time, end_time and period required")
    ident, period = payload["statistic_id"], payload["period"]
    if not isinstance(ident, str) or not re.fullmatch(r"[a-zA-Z0-9_]+[.:][a-zA-Z0-9_]+", ident) or period not in ("hour", "5minute"):
        raise HTTPException(422, "Invalid statistic ID or export period")
    step = timedelta(hours=1) if period == "hour" else timedelta(minutes=5)
    try:
        start, end = (datetime.fromisoformat(payload[k].replace("Z", "+00:00")) for k in ("start_time", "end_time"))
        if start.utcoffset() is None or end.utcoffset() is None:
            raise ValueError()
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if not timedelta(0) < end-start <= (timedelta(days=31) if period == "hour" else timedelta(days=7)):
            raise ValueError()
        if any(t.second or t.microsecond or t.minute % (60 if period == "hour" else 5) for t in (start, end)):
            raise ValueError()
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise HTTPException(422, "Use aligned timezone-aware timestamps; maximum 31 days hourly or 7 days five-minute")
    if inventory is None:
        inventory = ha_ws_command({"type": "recorder/list_statistic_ids"}, timeout=30)
    if not isinstance(inventory, list):
        raise HTTPException(502, "Invalid native statistic inventory")
    matches = [r for r in inventory if isinstance(r, dict) and r.get("statistic_id") == ident]
    if len(matches) != 1:
        raise HTTPException(409, "Statistic ID must uniquely exist")
    result = ha_ws_command({"type": "recorder/statistics_during_period", "statistic_ids": [ident],
        "start_time": start.isoformat(), "end_time": end.isoformat(), "period": period,
        "types": ["sum", "state", "mean", "min", "max", "last_reset"]}, timeout=60)
    if not isinstance(result, dict) or set(result) - {ident} or not isinstance(result.get(ident, []), list):
        raise HTTPException(502, "Invalid native statistic export")
    rows = {}
    for row in result.get(ident, []):
        try:
            value = row["start"]
            if isinstance(value, bool):
                raise ValueError()
            stamp = (datetime.fromtimestamp(value / 1000, timezone.utc) if isinstance(value, (int, float))
                     else datetime.fromisoformat(value.replace("Z", "+00:00")))
            if stamp.utcoffset() is None:
                raise ValueError()
            stamp = stamp.astimezone(timezone.utc)
            if not start <= stamp < end or (stamp-start) % step or stamp in rows:
                raise ValueError()
            values = {k: row[k] for k in ("sum", "state", "mean", "min", "max") if k in row}
            if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v)) for v in values.values()):
                raise ValueError()
            if row.get("last_reset") is not None:
                reset = row["last_reset"]
                if isinstance(reset, bool):
                    raise ValueError()
                reset = (datetime.fromtimestamp(reset / 1000, timezone.utc) if isinstance(reset, (int, float))
                         else datetime.fromisoformat(reset.replace("Z", "+00:00")))
                if reset.utcoffset() is None:
                    raise ValueError()
                values["last_reset"] = reset.astimezone(timezone.utc).isoformat()
            rows[stamp] = {"start": stamp.isoformat(), **values}
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError, OSError):
            raise HTTPException(502, "Invalid or duplicate native statistic export row")
    ordered = [rows[t] for t in sorted(rows)]
    metadata = _integration_result_redact(matches[0])
    report = {"statistic_id": ident, "period": period, "start_time": start.isoformat(), "end_time": end.isoformat(),
              "metadata": metadata, "row_count": len(ordered), "expected_slots": (end-start)//step,
              "missing_slots": (end-start)//step-len(ordered), "read_only": True,
              "full_history_verified": False, "raw_database_backup": False,
              "note": "Native returned values, not a restorable database backup; short-term data may have expired."}
    report["content_sha256"] = config_hash({"metadata": metadata, "rows": ordered})
    return ordered, report


def _statistics_migration_preview(payload: dict[str, Any]) -> dict[str, Any]:
    """Inspect an explicit hourly window without modifying recorder data."""
    required = {"source", "target", "start_time", "end_time"}
    if set(payload) != required or any(not isinstance(payload[k], str) or not payload[k] for k in required):
        raise HTTPException(422, "source, target, start_time and end_time required")
    source, target = payload["source"], payload["target"]
    if source == target:
        raise HTTPException(422, "Source and target must differ")
    try:
        start, end = (datetime.fromisoformat(payload[k].replace("Z", "+00:00")) for k in ("start_time", "end_time"))
        if start.utcoffset() is None or end.utcoffset() is None or not timedelta(0) < end-start <= timedelta(days=31):
            raise ValueError()
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if any(t.minute or t.second or t.microsecond for t in (start, end)):
            raise ValueError()
    except (ValueError, OverflowError):
        raise HTTPException(422, "Use hour-aligned timestamps with timezone and a positive window up to 31 days; repeat for longer history")
    inventory = ha_ws_command({"type": "recorder/list_statistic_ids"}, timeout=30)
    if not isinstance(inventory, list):
        raise HTTPException(502, "Invalid statistic inventory")
    meta = {}
    for ident in (source, target):
        matches = [r for r in inventory if isinstance(r, dict) and r.get("statistic_id") == ident]
        if len(matches) != 1:
            raise HTTPException(409, "Both statistic IDs must uniquely exist")
        meta[ident] = matches[0]
    result = ha_ws_command({"type": "recorder/statistics_during_period", "statistic_ids": [source, target],
        "start_time": start.isoformat(), "end_time": end.isoformat(), "period": "hour",
        "types": ["sum", "state", "mean", "min", "max"]}, timeout=60)
    if not isinstance(result, dict) or set(result) - {source, target}:
        raise HTTPException(502, "Invalid native statistics response")
    def indexed(ident):
        rows = result.get(ident, [])
        if not isinstance(rows, list):
            raise HTTPException(502, "Invalid native statistics rows")
        index = {}
        for row in rows:
            try:
                value = row["start"]
                if isinstance(value, bool):
                    raise ValueError()
                stamp = (datetime.fromtimestamp(value / 1000, timezone.utc) if isinstance(value, (int, float))
                         else datetime.fromisoformat(value.replace("Z", "+00:00")))
                if stamp.utcoffset() is None:
                    raise ValueError()
                stamp = stamp.astimezone(timezone.utc)
                if not start <= stamp < end or stamp.minute or stamp.second or stamp.microsecond or stamp in index:
                    raise ValueError()
                index[stamp] = row
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError, OSError):
                raise HTTPException(502, "Invalid, duplicate or out-of-window statistic timestamp")
        return index
    left, right = indexed(source), indexed(target)
    overlap = sorted(left.keys() & right.keys())
    fields = ("unit_of_measurement", "has_mean", "mean_type", "has_sum", "source")
    differences = [k for k in fields if meta[source].get(k) != meta[target].get(k)]
    def boundaries(rows):
        if not rows:
            return None
        return {key: {"start": stamp.isoformat(), **{f: rows[stamp].get(f) for f in ("sum", "state", "mean")}}
                for key, stamp in (("first", min(rows)), ("last", max(rows)))}
    return {"read_only": True, "merge_supported": False, "full_history_verified": False,
            "source": source, "target": target, "start_time": start.isoformat(), "end_time": end.isoformat(),
            "source_count": len(left), "target_count": len(right), "overlap_count": len(overlap),
            "overlap_hours": [t.isoformat() for t in overlap], "metadata_differences": differences,
            "metadata": {i: {k: meta[i].get(k) for k in fields} for i in (source, target)},
            "boundaries": {source: boundaries(left), target: boundaries(right)},
            "note": "Hourly window only; missing rows are not proof of absent short-term statistics. No merge or offset adjustment performed."}


def _statistics_merge_units(meta: dict[str, Any]) -> tuple[Any, Any]:
    """Current HA exposes display and stored units separately; accept legacy alias only if consistent."""
    if "statistics_unit_of_measurement" not in meta:
        raise HTTPException(409, "Native stored unit must be explicit")
    names = [k for k in ("display_unit_of_measurement", "unit_of_measurement") if k in meta]
    if not names or any(meta[k] != meta[names[0]] for k in names):
        raise HTTPException(409, "Native display unit missing or ambiguous")
    display, stored = meta[names[0]], meta["statistics_unit_of_measurement"]
    if any(v is not None and not isinstance(v, str) for v in (display, stored)) or display != stored:
        raise HTTPException(409, "Stored and returned units must match; no implicit conversion")
    return display, stored


def _statistics_merge_plan(payload: dict[str, Any]) -> dict[str, Any]:
    """Prepare a non-destructive hourly union; never infer a cumulative offset."""
    required = {"source", "target", "output", "start_time", "end_time"}
    if set(payload) != required or any(not isinstance(payload[k], str) for k in required):
        raise HTTPException(422, "source, target, output, start_time and end_time required")
    source, target, output = (payload[k] for k in ("source", "target", "output"))
    if source == target or not re.fullmatch(r"ha_gpt_merge:[a-z0-9_]{1,80}", output) or output in (source, target):
        raise HTTPException(422, "Distinct input IDs and a new ha_gpt_merge: statistic ID required")
    common = {k: payload[k] for k in ("start_time", "end_time")} | {"period": "hour"}
    left, a = _statistics_export({**common, "statistic_id": source})
    right, b = _statistics_export({**common, "statistic_id": target})
    if not left or not right:
        raise HTTPException(409, "Both input series must contain data in the requested window")
    if datetime.fromisoformat(a["end_time"]) > datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0):
        raise HTTPException(422, "Only completed historical hours may be merged")
    ma, mb = a["metadata"], b["metadata"]
    fields = ("unit_class", "mean_type", "has_sum")
    units = _statistics_merge_units(ma)
    if units != _statistics_merge_units(mb):
        raise HTTPException(409, "Native units must match explicitly")
    if any(k not in ma or k not in mb or ma[k] != mb[k] for k in fields):
        raise HTTPException(409, "Native units and statistic types must match explicitly")
    if type(ma["has_sum"]) is not bool or type(mb["has_sum"]) is not bool:
        raise HTTPException(409, "Stored and returned units must match; no implicit conversion")
    if ma["mean_type"] not in (0, 1, 2) or any(type(m["mean_type"]) is not int for m in (ma, mb)):
        raise HTTPException(409, "Unsupported native mean type")
    def clean(rows):
        result = {}
        for row in rows:
            record = {k: v for k, v in row.items() if v is not None}
            if not any(k in record for k in ("sum", "state", "mean", "min", "max")) or (ma["has_sum"] and "sum" not in record):
                raise HTTPException(409, "Missing numeric statistic values")
            result[row["start"]] = record
        return result
    first, second = clean(left), clean(right)
    overlap = first.keys() & second.keys()
    if any(first[t] != second[t] for t in overlap):
        raise HTTPException(409, "Conflicting overlapping hourly values")
    merged = first | second
    ordered = [merged[t] for t in sorted(merged)]
    if ma["has_sum"] and (not overlap or len(ordered) != a["expected_slots"]):
        raise HTTPException(409, "Cumulative merge requires matching overlap and no missing hours; no offset guessed")
    metadata = {"statistic_id": output, "source": "ha_gpt_merge", "name": output.split(":", 1)[1],
                "unit_of_measurement": units[1], "unit_class": ma["unit_class"],
                "mean_type": ma["mean_type"], "has_sum": ma["has_sum"]}
    plan = {"inputs": dict(payload), "metadata": metadata, "rows": ordered,
            "input_hashes": [a["content_sha256"], b["content_sha256"]], "overlap_count": len(overlap),
            "missing_slots": a["expected_slots"]-len(ordered), "originals_preserved": True,
            "full_history_verified": False}
    return {**plan, "plan_hash": config_hash(plan)}


def _statistics_merge_import(request: "PluginConfigRequest") -> dict[str, Any]:
    envelope = request.payload or {}
    expected = envelope.get("expected_hash")
    payload = envelope.get("merge")
    if (set(envelope) != {"merge", "expected_hash", "confirm_merge"} or envelope.get("confirm_merge") is not True
            or not isinstance(expected, str) or not isinstance(payload, dict)):
        raise HTTPException(422, "Explicit merge object, confirm_merge=true and expected_hash required")
    with _RECORDER_METADATA_LOCK:
        plan = _statistics_merge_plan(payload)
        if plan["plan_hash"] != expected:
            raise HTTPException(409, "Merge plan changed; preview again")
        output = payload["output"]
        def check_absent():
            rows = ha_ws_command({"type": "recorder/list_statistic_ids"}, timeout=30)
            if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
                raise HTTPException(502, "Invalid native statistic inventory")
            if any(r.get("statistic_id") == output for r in rows):
                raise HTTPException(409, "Output already exists; no overwrite allowed")
        check_absent()
        # Persist an independent destination claim before submitting the async
        # import. A lost response must not allow a second request to re-import
        # the same destination even before HA exposes its metadata.
        claim = BACKUP_ROOT / "recorder_merge_claims" / (config_hash(output) + ".json")
        if claim.exists() or claim.is_symlink():
            raise HTTPException(409, "Destination has a previous import intent; inspect it locally before retry")
        backup = _plugin_backup("recorder", output, plan)
        audit_event("recorder_merge_import", output, "intent", {"backup": backup, "plan_hash": expected}, durable=True)
        if _statistics_merge_plan(payload)["plan_hash"] != expected:
            raise HTTPException(409, "Source changed before import")
        check_absent()
        _private_json(claim, {"output": output, "plan_hash": expected, "backup": backup})
        try:
            ha_ws_command({"type": "recorder/import_statistics", "metadata": plan["metadata"], "stats": plan["rows"]}, timeout=60)
            verified = False
            for attempt in range(10):
                if attempt:
                    time.sleep(1)
                try:
                    rows, report = _statistics_export({"statistic_id": output, "period": "hour",
                        "start_time": payload["start_time"], "end_time": payload["end_time"]})
                except HTTPException as exc:
                    if exc.status_code == 409:
                        continue
                    raise
                actual = [{k: v for k, v in row.items() if v is not None} for row in rows]
                meta = report["metadata"]
                if (actual == plan["rows"]
                        and _statistics_merge_units(meta) == (plan["metadata"]["unit_of_measurement"],) * 2
                        and all(k in meta and type(meta[k]) is type(plan["metadata"][k])
                                and meta[k] == plan["metadata"][k]
                                for k in ("statistic_id", "source", "unit_class", "mean_type", "has_sum"))):
                    verified = True
                    break
            if not verified:
                raise HTTPException(502, "Imported statistic not fully verified")
            event = audit_event("recorder_merge_import", output, "success", {"backup": backup, "plan_hash": expected}, durable=True)
        except Exception as exc:
            audit_event("recorder_merge_import", output, "uncertain", {"backup": backup, "plan_hash": expected}, error=exc, durable=True)
            raise HTTPException(502, {"code": "upstream_outcome_unknown", "message": "Inspect output before retry; originals were not edited", "backup": backup}) from exc
        return {"status": "created", "verified": True, "statistic_id": output, "row_count": len(plan["rows"]),
                "backup": backup, "audit_event_id": event["event_id"], "originals_preserved": True}


def _native_prepend_window(payload):
    required = {"source", "target", "start_time", "end_time"}
    if (not isinstance(payload, dict) or set(payload) != required
            or any(not isinstance(payload[k], str) for k in required)
            or payload["source"] == payload["target"]
            or any(not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", payload[k])
                   for k in ("source", "target"))):
        raise HTTPException(422, "Two distinct native statistic IDs and explicit start/end required")
    try:
        start, end = (datetime.fromisoformat(payload[k].replace("Z", "+00:00"))
                      for k in ("start_time", "end_time"))
        if start.utcoffset() is None or end.utcoffset() is None:
            raise ValueError()
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if (not timedelta(0) < end-start <= timedelta(days=366)
                or any(t.minute or t.second or t.microsecond for t in (start, end))
                or end > datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)):
            raise ValueError()
    except (ValueError, OverflowError):
        raise HTTPException(422, "Use completed UTC-aligned hourly windows up to 366 days")
    return start, end


def _native_prepend_export(ident, start, end, inventory, period="hour"):
    """Read bounded chunks via the same validated native export; no fake gap filling."""
    step = timedelta(days=31 if period == "hour" else 7)
    rows, meta = [], None
    while start < end:
        stop = min(start + step, end)
        chunk, report = _statistics_export({"statistic_id": ident, "period": period,
            "start_time": start.isoformat(), "end_time": stop.isoformat()}, inventory=inventory)
        if meta is not None and report["metadata"] != meta:
            raise HTTPException(409, "Metadata changed during export")
        meta = report["metadata"]
        rows.extend({k: v for k, v in row.items() if v is not None} for row in chunk)
        start = stop
    return rows, meta


def _native_prepend_plan(payload):
    """Propose an append-only historical prefix into the current native target.
    The existing target wins every overlap. Never rewrite a live sum or invent a row.
    """
    import math
    start, end = _native_prepend_window(payload)
    source, target = payload["source"], payload["target"]
    inventory = ha_ws_command({"type": "recorder/list_statistic_ids"}, timeout=30)
    left, ma = _native_prepend_export(source, start, end, inventory)
    right, mb = _native_prepend_export(target, start, end, inventory)
    if not left or not right:
        raise HTTPException(409, "Both native series need data in the selected window")
    if ma.get("source") != "recorder" or mb.get("source") != "recorder":
        raise HTTPException(409, "Only native recorder statistics may be prepended")
    units = _statistics_merge_units(ma)
    if units != _statistics_merge_units(mb) or any(
            k not in ma or k not in mb or type(ma[k]) is not type(mb[k]) or ma[k] != mb[k]
            for k in ("mean_type", "has_sum", "unit_class")):
        raise HTTPException(409, "Native statistic types and units must match explicitly")
    if (type(ma["has_sum"]) is not bool or type(ma["mean_type"]) is not int
            or ma["mean_type"] not in (0, 1) or not (ma["has_sum"] or ma["mean_type"])):
        raise HTTPException(409, "Unsupported recorder statistic type")
    indexed = {row["start"]: row for row in left}
    target_index = {row["start"]: row for row in right}
    cutoff = right[0]["start"]
    cut_dt = datetime.fromisoformat(cutoff)
    prefix = [dict(row) for row in left if row["start"] < cutoff]
    if not prefix:
        raise HTTPException(409, "No missing historical prefix in requested window; no overwrite")
    if any(not any(k in r for k in ("sum", "state", "mean", "min", "max")) for r in prefix):
        raise HTTPException(409, "Historical prefix contains empty numeric rows")
    overlap = set(indexed) & set(target_index)
    offset = None
    negative_count = 0
    boundary_change = None
    zero_delta_gap = None
    if ma["has_sum"]:
        anchor = indexed.get(cutoff)
        if (anchor is None or "sum" not in anchor or "sum" not in right[0]
                or any("sum" not in row for row in prefix)):
            raise HTTPException(409, "Cumulative offset requires an exact overlapping boundary hour with sums")
        gap = cut_dt - (datetime.fromisoformat(prefix[-1]["start"]) + timedelta(hours=1))
        if gap != timedelta(0):
            # A missing period is not evidence of physical zero consumption.
            # Accept only an explicitly observed, exact zero *recorded* delta
            # in both cumulative sum and meter state with no reset change.
            # No interpolation, invented rows, guessed offset, or tolerance.
            before = prefix[-1]
            if (gap <= timedelta(0) or gap % timedelta(hours=1)
                    or ma["unit_class"] != "energy"
                    or before["sum"] != anchor["sum"]
                    or "state" not in before or "state" not in anchor
                    or before["state"] != anchor["state"]
                    or before.get("last_reset") != anchor.get("last_reset")):
                raise HTTPException(409, "Cumulative series has a gap before cutover without exact zero recorded energy/state delta; no offset guessed")
            zero_delta_gap = {
                "missing_hours": int(gap // timedelta(hours=1)),
                "source_last_before_gap": dict(before),
                "source_exact_cutover_anchor": dict(anchor),
                "recorded_sum_delta": 0, "recorded_state_delta": 0,
                "recorded_last_reset_match": True,
                "last_reset_evidence": "both_absent" if before.get("last_reset") is None else "equal_observed",
                "missing_hours_left_empty": True,
                "physical_consumption_verified": False,
            }
        sums = [r["sum"] for r in prefix] + [anchor["sum"]]
        # HA's cumulative sum should already account for meter resets. For
        # energy consumption, negative historical deltas require investigation.
        if mb["unit_class"] == "energy" and any(b < a - 1e-9 for a, b in zip(sums, sums[1:])):
            raise HTTPException(409, "Decreasing cumulative energy in source; review reset/direction before migration")
        offset = right[0]["sum"] - anchor["sum"]
        for row in prefix:
            row["sum"] += offset
            if not math.isfinite(row["sum"]):
                raise HTTPException(409, "Nonfinite adjusted sum")
            negative_count += int(row["sum"] < 0)
        boundary_change = right[0]["sum"] - prefix[-1]["sum"]
        if zero_delta_gap is not None and boundary_change != 0:
            raise HTTPException(409, "Adjusted cutover is not exactly zero across the gap; review numeric precision")
    elif any("mean" not in row for row in prefix):
        raise HTTPException(409, "Mean statistic requires historical mean values")
    # Range rollback would remove both 5min and hourly rows. Require that the
    # entire prefix was empty in both tables, including gaps in imported rows.
    short, short_meta = _native_prepend_export(target, start, cut_dt, inventory, "5minute")
    if short or short_meta != mb:
        raise HTTPException(409, "Target has five-minute data in prefix or metadata changed; no safe range rollback")
    metadata = {"statistic_id": target, "source": "recorder", "name": mb.get("name"),
                "unit_of_measurement": units[1], "unit_class": mb["unit_class"],
                "mean_type": mb["mean_type"], "has_sum": mb["has_sum"]}
    if ("name" not in mb or metadata["name"] == "***REDACTED***"
            or (metadata["name"] is not None and not isinstance(metadata["name"], str))):
        raise HTTPException(409, "Original statistic name must be explicit")
    summary = {"read_only": True, "source": source, "target": target,
               "start_time": start.isoformat(), "end_time": end.isoformat(), "cutover": cutoff,
               "hourly_rows_to_insert": len(prefix), "retained_target_hours": len(right),
               "overlap_hours": len(overlap),
               "different_overlap_hours": sum(indexed[t] != target_index[t] for t in overlap),
               "source_prefix_missing_hours": int((cut_dt-start)//timedelta(hours=1))-len(prefix),
               "first_incoming_row": prefix[0], "last_incoming_row": prefix[-1],
               "first_retained_target_row": right[0], "sum_offset_applied_to_history_only": offset,
               "boundary_change": boundary_change, "negative_cumulative_baseline_rows": negative_count,
               "target_prepend_prefix_empty_hourly_and_5minute": True,
               "source_preserved": True, "existing_target_rows_preserved": True,
               "full_history_verified": False, "short_term_and_raw_history_not_imported": True,
               "note": "Explicit historical window only. Original target wins all overlaps. No measured gaps filled. A negative cumulative baseline can be expected when target sums restart at zero; inspect deltas and Energy before accepting."}
    if zero_delta_gap is not None:
        # Attach the evidence to the exact approved plan hash. Contiguous
        # prefix plan hashes remain backwards compatible.
        summary["zero_delta_gap"] = zero_delta_gap
        summary["note"] += " The recorded counters on either side of the boundary gap agree exactly; those hours remain missing, not zero-filled."
    plan = {"inputs": {"source": source, "target": target, "start_time": start.isoformat(),
                       "end_time": end.isoformat()}, "summary": summary, "metadata": metadata,
            "source_hash": config_hash({"metadata": ma, "rows": left}),
            "target_meta": mb, "target_rows": right, "insert_rows": prefix}
    return plan, config_hash(plan)


def _native_prepend_preview(payload):
    plan, digest = _native_prepend_plan(payload)
    return {**plan["summary"], "plan_hash": digest}


def _native_prepend_require_version():
    # 2026.12.3 native recorder/clear_statistics accepts a bounded time range.
    # Older versions could not restore only inserted hours. Never fall back to
    # clearing the full statistic and never access the raw database.
    config = ha_request("GET", "/api/config")
    version = config.get("version") if isinstance(config, dict) else None
    match = re.fullmatch(r"(\d{4})\.(\d{1,2})\.(\d+)", str(version))
    if not match or tuple(map(int, match.groups())) < (2026, 12, 3):
        raise HTTPException(409, "Native bounded rollback requires verified HA Core 2026.12.3 or later")


def _native_prepend_claim(target):
    return BACKUP_ROOT / "recorder_native_prepend_claims" / (config_hash(target) + ".json")


def _native_prepend_read_claim(target):
    claim = _native_prepend_claim(target)
    if not claim.exists() and not claim.is_symlink():
        return None
    if claim.is_symlink() or not claim.is_file() or claim.stat().st_size > 16 * 1024 * 1024:
        raise HTTPException(409, "Native migration intent unreadable; inspect locally")
    try:
        data = json.loads(claim.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or data["plan"]["inputs"]["target"] != target
                or config_hash(data["plan"]) != data["plan_hash"]
                or data.get("status") not in {"intent", "confirmed", "uncertain", "rollback_intent", "rolled_back"}):
            raise ValueError()
        return data
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(409, "Native migration intent integrity check failed") from exc


def _native_prepend_current(plan):
    data = plan["inputs"]
    start, end = _native_prepend_window(data)
    cut = datetime.fromisoformat(plan["summary"]["cutover"])
    inventory = ha_ws_command({"type": "recorder/list_statistic_ids"}, timeout=30)
    rows, meta = _native_prepend_export(data["target"], start, end, inventory)
    short, short_meta = _native_prepend_export(data["target"], start, cut, inventory, "5minute")
    if meta != plan["target_meta"] or short_meta != meta or short:
        raise HTTPException(409, "Target metadata/five-minute data changed; no rollback or overwrite")
    return rows


def _validate_native_prepend_envelope(envelope):
    if (set(envelope) != {"migration", "expected_hash", "confirm_migration", "confirm_full_backup", "backup_reference"}
            or envelope["confirm_migration"] is not True or envelope["confirm_full_backup"] is not True
            or not isinstance(envelope["expected_hash"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", envelope["expected_hash"])
            or not isinstance(envelope["backup_reference"], str)
            or not 1 <= len(envelope["backup_reference"].strip()) <= 160
            or any(ord(c) < 32 for c in envelope["backup_reference"])):
        raise HTTPException(422, "Confirmed migration, plan hash and a verified full HA backup reference required")
    _native_prepend_window(envelope["migration"])
    return envelope


def _native_prepend_import(request):
    envelope = _validate_native_prepend_envelope(request.payload or {})
    payload = envelope["migration"]
    target = payload["target"]
    with _RECORDER_METADATA_LOCK:
        _native_prepend_require_version()
        existing = _native_prepend_read_claim(target)
        if existing and existing["status"] != "rolled_back":
            raise HTTPException(409, "Target already has a native migration intent; inspect or roll back before a new migration")
        plan, digest = _native_prepend_plan(payload)
        if digest != envelope["expected_hash"]:
            raise HTTPException(409, "Native migration plan changed; preview again")
        state = get_state(target)
        if not isinstance(state, dict) or state.get("entity_id") != target:
            raise HTTPException(409, "Target is not currently a native HA entity")
        backup = _plugin_backup("recorder", target, plan)
        audit_event("recorder_native_prepend", target, "intent", {"backup": backup, "plan_hash": digest,
            "confirmed_full_backup_reference": envelope["backup_reference"]}, durable=True)
        if _native_prepend_plan(payload)[1] != digest:
            raise HTTPException(409, "Statistics changed before import")
        claim = _native_prepend_claim(target)
        record = {"plan": plan, "plan_hash": digest, "backup": backup, "status": "intent"}
        _private_json(claim, record)
        try:
            ha_ws_command({"type": "recorder/import_statistics", "metadata": plan["metadata"],
                           "stats": plan["insert_rows"]}, timeout=60)
            wanted = plan["insert_rows"] + plan["target_rows"]
            for attempt in range(10):
                if attempt:
                    time.sleep(1)
                if _native_prepend_current(plan) == wanted:
                    break
            else:
                raise HTTPException(502, "Native import not fully verified")
            record["status"] = "confirmed"
            _private_json(claim, record)
            event = audit_event("recorder_native_prepend", target, "success",
                                {"backup": backup, "plan_hash": digest}, durable=True)
        except Exception as exc:
            audit_event("recorder_native_prepend", target, "uncertain",
                        {"backup": backup, "plan_hash": digest}, error=exc, durable=True)
            raise HTTPException(502, {"code": "upstream_outcome_unknown",
                "message": "Native prepend not verified; inspect locally, no automatic retry or rollback",
                "backup": backup, "plan_hash": digest}) from exc
        return {"status": "changed", "verified": True, "statistic_id": target, "plan_hash": digest,
                "inserted_hours": len(plan["insert_rows"]), "backup": backup, "source_preserved": True,
                "existing_target_rows_preserved": True, "audit_event_id": event["event_id"]}


def _validate_native_rollback_envelope(payload):
    if (set(payload) != {"target_statistic_id", "plan_hash", "confirm_rollback"} or payload["confirm_rollback"] is not True
            or not isinstance(payload["target_statistic_id"], str) or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", payload["target_statistic_id"])
            or not isinstance(payload["plan_hash"], str) or not re.fullmatch(r"[a-f0-9]{64}", payload["plan_hash"])):
        raise HTTPException(422, "Explicit confirmed rollback for stored target and plan hash required")
    return payload


def _native_prepend_rollback(request):
    payload = _validate_native_rollback_envelope(request.payload or {})
    target = payload["target_statistic_id"]
    with _RECORDER_METADATA_LOCK:
        _native_prepend_require_version()
        record = _native_prepend_read_claim(target)
        if not record or record["status"] != "confirmed" or record["plan_hash"] != payload["plan_hash"]:
            raise HTTPException(409, "Only a fully verified native import with matching persisted intent may be rolled back")
        plan = record["plan"]
        if _native_prepend_current(plan) != plan["insert_rows"] + plan["target_rows"]:
            raise HTTPException(409, "Target history changed since import; refuse range deletion")
        audit_event("recorder_native_prepend_rollback", target, "intent",
                    {"plan_hash": record["plan_hash"], "backup": record["backup"]}, durable=True)
        if _native_prepend_current(plan) != plan["insert_rows"] + plan["target_rows"]:
            raise HTTPException(409, "Target history changed before bounded rollback")
        claim = _native_prepend_claim(target)
        record["status"] = "rollback_intent"
        _private_json(claim, record)
        try:
            # This exact empty-before-import range was verified again above.
            # Both endpoints are hour aligned; never clear the entire ID.
            ha_ws_command({"type": "recorder/clear_statistics", "statistic_ids": [target],
                "start_time": plan["inputs"]["start_time"], "end_time": plan["summary"]["cutover"]}, timeout=60)
            if _native_prepend_current(plan) != plan["target_rows"]:
                raise HTTPException(502, "Native range rollback not fully verified")
            record["status"] = "rolled_back"
            _private_json(claim, record)
            event = audit_event("recorder_native_prepend_rollback", target, "success",
                                {"plan_hash": record["plan_hash"]}, durable=True)
        except Exception as exc:
            audit_event("recorder_native_prepend_rollback", target, "uncertain",
                        {"plan_hash": record["plan_hash"]}, error=exc, durable=True)
            raise HTTPException(502, {"code": "upstream_outcome_unknown",
                "message": "Bounded rollback not verified; inspect locally, no automatic retry",
                "plan_hash": record["plan_hash"]}) from exc
        return {"status": "rolled_back", "verified": True, "statistic_id": target,
                "existing_target_rows_preserved": True, "audit_event_id": event["event_id"]}


def _integration_log_message_permission(domain: str, payload: dict[str, Any]) -> bool:
    if not payload.get("include_messages", False):
        return False
    if domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS or _local_integration_policy(domain).get("log_messages") is not True:
        raise HTTPException(403, "Log messages require explicit local integration approval")
    return True


def _safe_integration_log_message(message: str) -> str:
    # Free text cannot be guaranteed secret-free. Withhold suspicious or
    # multiline messages entirely, even after explicit local approval.
    if (len(message) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in message)
            or _SENSITIVE_TEXT_RE.search(message)):
        return "***WITHHELD_LOG_MESSAGE***"
    return _integration_result_redact(message)


def _integration_logs(domain: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Native HA system-log attribution, not an HTTP access-log inventory."""
    level = payload.get("level")
    if set(payload) - {"level", "include_messages"} or type(payload.get("include_messages", False)) is not bool or (level is not None and (not isinstance(level, str) or level.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})):
        raise HTTPException(422, "Only a valid optional log level is supported")
    include_messages = _integration_log_message_permission(domain, payload)
    entries = ha_ws_command({"type": "system_log/list"}, timeout=15)
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise HTTPException(502, "Invalid native system log response")
    prefixes = ("homeassistant.components." + domain, "custom_components." + domain)
    rows = []
    for entry in entries:
        name = entry.get("name")
        if not isinstance(name, str) or not any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes):
            continue
        if level and str(entry.get("level", "")).upper() != level.upper():
            continue
        # Native log messages and exception traces may contain arbitrary user
        # payloads, URLs or secrets. Expose attribution and occurrence metadata
        # only; never use log messages as a source of integration ownership.
        row = _integration_result_redact({key: entry[key] for key in
                    ("name", "level", "timestamp", "first_occurred", "count") if key in entry})
        if include_messages:
            messages = entry.get("message", [])
            if isinstance(messages, str):
                messages = [messages]
            if isinstance(messages, list):
                row["messages"] = [_safe_integration_log_message(m) for m in messages if isinstance(m, str)]
        rows.append(row)
    return rows, {"source": "system_log/list", "attribution": "exact_logger_namespace",
                  "retained_entries": len(entries), "matched_entries": len(rows),
                  "messages_exposed": include_messages, "http_access_log_available": False,
                  "coverage_complete": False, "absence_proves_nonuse": False}


# HA's native error log is distinct from the retained system_log event list.
_INTEGRATION_LOG_HEADER = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?)\s+"
    r"(?P<level>DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+(?:\([^\r\n]*?\)\s+)?"
    r"\[(?P<logger>[a-zA-Z0-9_.]+)\]"
)


def _integration_error_log(domain: str, payload: dict[str, Any]):
    level = payload.get("level")
    if set(payload) - {"level", "include_messages"} or type(payload.get("include_messages", False)) is not bool or (level is not None and (not isinstance(level, str) or level.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})):
        raise HTTPException(422, "Only a valid optional log level is supported")
    include_messages = _integration_log_message_permission(domain, payload)
    raw = ha_request_text("GET", "/api/error_log", timeout=60)
    prefixes = ("homeassistant.components." + domain, "custom_components." + domain)
    rows = []
    parsed = 0
    for number, line in enumerate(raw.splitlines(), 1):
        match = _INTEGRATION_LOG_HEADER.match(line)
        if match is None:
            continue
        parsed += 1
        fields = match.groupdict()
        logger = fields["logger"]
        if not any(logger == prefix or logger.startswith(prefix + ".") for prefix in prefixes):
            continue
        if level and fields["level"] != level.upper():
            continue
        # Never return arbitrary message text, URLs, thread names or tracebacks.
        row = {**fields, "line": number}
        if include_messages:
            row["message"] = _safe_integration_log_message(line[match.end():].strip())
        rows.append(row)
    return rows, {"source": "/api/error_log", "parsed_headers": parsed,
                  "matched_entries": len(rows), "messages_exposed": include_messages,
                  "coverage_complete": False, "http_access_log_available": False,
                  "absence_proves_nonuse": False}


# Passive access evidence from the standard aiohttp access logger. Never
# return request URLs, client addresses, query strings or arbitrary log text.
_PROXY_ACCESS_LINE = re.compile(
    r'^\S+(?: - -)? \[[^\]\r\n]+\] "(?P<method>GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|CONNECT|TRACE) '
    r'/api/hass_web_proxy/v0/?(?:\?[^"\s]*)? HTTP/\d(?:\.\d)?" (?P<status>[1-5]\d{2})(?: |$)'
)


def _proxy_access_log(payload: dict[str, Any]):
    if set(payload) - {"status", "method"}:
        raise HTTPException(422, "Only method and status filters are supported")
    status, method = payload.get("status"), payload.get("method")
    if status is not None and (type(status) is not int or not 100 <= status <= 599):
        raise HTTPException(422, "Invalid HTTP status filter")
    if method is not None and (not isinstance(method, str) or method not in
            {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"}):
        raise HTTPException(422, "Invalid HTTP method filter")
    raw = ha_request_text("GET", "/api/error_log", timeout=60)
    rows = []
    access_headers = matched = 0
    for line in raw.splitlines():
        header = _INTEGRATION_LOG_HEADER.match(line)
        if not header or header.group("logger") != "aiohttp.access":
            continue
        access_headers += 1
        access = _PROXY_ACCESS_LINE.match(line[header.end():].strip())
        if not access:
            continue
        matched += 1
        code, verb = int(access.group("status")), access.group("method")
        if (status is not None and code != status) or (method is not None and verb != method):
            continue
        rows.append({"timestamp": header.group("timestamp"), "method": verb, "status": code})
    return rows, {"source": "/api/error_log", "logger": "aiohttp.access",
        "access_headers": access_headers, "matched_proxy_requests": matched,
        "returned_entries": len(rows), "coverage_complete": False,
        "access_logging_observed": access_headers > 0, "absence_proves_nonuse": False,
        "note": "Only retained standard-format access events; disabled logging, custom formats and rotation can hide requests."}


if __package__:
    from . import native_management
else:
    import native_management

def _native_management():
    return native_management.Manager(request=ha_request,ws=ha_ws_command,hash_data=config_hash,audit=audit_event,
        root=CONFIG_ROOT,backup=backup_file,check=check_config,protected=_yaml_protected_blocks,inventory=_yaml_path_inventory,
        scan=_scan_yaml_literal,redact=_redact_sensitive,backup_data=backup_json,dashboard_scan=_scan_all_dashboards)

def _config_history():
    if __package__:
        from .config_history import History
    else:
        from config_history import History
    return History(BACKUP_ROOT,_native_management())

def _dashboard_history_key(payload):
    path=payload.get("config_key")
    if path=="default":return path
    return _dashboard_manage_validate_path(path)

def _dashboard_history_backup(payload):
    if __package__:
        from .config_history import read_snapshot
    else:
        from config_history import read_snapshot
    path=_dashboard_history_key(payload)
    row=read_snapshot(BACKUP_ROOT/"dashboards"/path,payload.get("backup_id"),limit=2*1024*1024)
    if not isinstance(row,dict):raise HTTPException(503,"Invalid dashboard backup")
    metadata=row.get("metadata") if isinstance(row.get("metadata"),dict) and isinstance(row.get("config"),dict) else None
    config=row["config"] if metadata is not None else row
    if not isinstance(config.get("views"),list):raise HTTPException(503,"Invalid storage dashboard backup")
    if metadata is not None and metadata.get("url_path")!=path:raise HTTPException(409,"Dashboard backup target does not match")
    return config,metadata

def _dashboard_history_plan(payload):
    if set(payload)!={"config_domain","config_key","backup_id","expected_hash"}:raise HTTPException(422,"Exact dashboard backup and revision required")
    path=_dashboard_history_key(payload);desired,saved_meta=_dashboard_history_backup(payload)
    meta=_dashboard_find_meta(url_path=path) if path!="default" else None
    current=None
    if path=="default" or meta is not None:
        if meta is not None and meta.get("mode","storage")!="storage":raise HTTPException(409,"Only storage dashboards can be restored")
        try:current=_read_dashboard(path)
        except HTTPException as exc:
            if not _default_dashboard_absent(path,exc):raise
    elif saved_meta is None:raise HTTPException(409,"Deleted dashboard requires a backup including its original metadata")
    if current is None and path=="default":raise HTTPException(409,"Unconfigured default dashboard must be set up in HA")
    expected=config_hash(current) if current is not None else None
    if expected!=payload["expected_hash"]:raise HTTPException(409,"Dashboard changed since inspection")
    target_meta={k:(meta or saved_meta or {}).get(k) for k in ("title","icon","show_in_sidebar","require_admin")}
    if current is None and (not isinstance(target_meta["title"],str) or not target_meta["title"].strip() or type(target_meta["require_admin"]) is not bool):raise HTTPException(409,"Deleted dashboard metadata incomplete")
    preview={"config_domain":"dashboard","config_key":path,"backup_id":payload["backup_id"],"before_hash":expected,"restored_hash":config_hash(desired),
             "metadata":target_meta,"current_id":meta.get("id") if meta else None,"views":len(desired["views"]),"recreate":current is None}
    return preview|{"plan_hash":config_hash(preview)},desired,current

def _dashboard_history_execute(command,payload,confirm_write,require_read):
    path=_dashboard_history_key(payload)
    if command=="@config_history":
        if confirm_write or set(payload)-{"config_domain","config_key","offset","limit"}:raise HTTPException(422,"Dashboard history is read-only")
        if __package__:
            from .config_history import list_snapshots
        else:
            from config_history import list_snapshots
        return {"config_domain":"dashboard","config_key":path,**list_snapshots(BACKUP_ROOT/"dashboards"/path,payload.get("offset",0),payload.get("limit",20))}
    if command=="@config_backup":
        if confirm_write or set(payload)!={"config_domain","config_key","backup_id"}:raise HTTPException(422,"Exact backup read required")
        config,meta=_dashboard_history_backup(payload)
        return _redact_sensitive({"config":config,"metadata":meta,"hash":config_hash(config)})
    if command not in {"@config_restore_plan","@config_restore_apply"}:raise HTTPException(422,"Unsupported dashboard restore command")
    applying=command.endswith("_apply")
    if applying and (not confirm_write or require_read):raise HTTPException(403,"Confirmed dashboard restoration required")
    if not applying and confirm_write:raise HTTPException(422,"Read-only dashboard restore preview")
    with _DASHBOARD_MUTATION_LOCK:
        preview,desired,current=_dashboard_history_plan({k:v for k,v in payload.items() if not applying or k!="plan_hash"})
        if not applying:return _redact_sensitive(preview)
        if preview["plan_hash"]!=payload.get("plan_hash"):raise HTTPException(409,"Dashboard restore plan changed")
        saved=backup_json("dashboards",path,current) if current is not None else None
        intent=audit_event("dashboard_restore",path,"dispatching",{"plan":preview,"backup_created":bool(saved)},durable=True)
        try:
            if preview["recreate"]:
                meta=preview["metadata"]
                _dashboard_manage_restore(path,meta["title"],desired,meta)
                check=_dashboard_manage_meta(path)
                verified=all(check.get(k)==meta[k] for k in ("title","show_in_sidebar","require_admin")) and _read_dashboard(path)==desired
            else:
                _save_dashboard(path,desired)
                verified=_read_dashboard(path)==desired
            event=audit_event("dashboard_restore",path,"verified" if verified else "uncertain",{"dispatch_event_id":intent["event_id"],"verified":verified},durable=True)
            return {"status":"ok" if verified else "outcome_unknown","verified":verified,"audit_event_id":event["event_id"],"backup_created":bool(saved),"url_path":path}
        except Exception:
            audit_event("dashboard_restore",path,"uncertain",{"dispatch_event_id":intent["event_id"]},durable=True)
            raise HTTPException(502,"Dashboard restore requires verification; do not repeat automatically") from None

def _config_history_commands():
    specs={"@config_history":(["config_domain","config_key"],["offset","limit"]),
           "@config_backup":(["config_domain","config_key","backup_id"],[]),
           "@config_restore_plan":(["config_domain","config_key","backup_id","expected_hash"],[]),
           "@config_restore_apply":(["config_domain","config_key","backup_id","expected_hash","plan_hash"],[])}
    return [{"domain":"forge_config_history","name":command,"type":command,"access":"write" if command.endswith("_apply") else "read",
             "transport":"integration_action" if command.endswith("_apply") else "integration_read",
             "required_fields":required,"optional_fields":optional,"managed_workflow":True,
             "call":{"tool":"ha_integration","body":{"domain":"forge_config_history","command":command,"confirm_write":True}} if command.endswith("_apply") else {"type":"integration","domain":"forge_config_history","command":command}}
             for command,(required,optional) in specs.items()]

def _assets():
    if __package__:
        from .asset_files import Assets
    else:
        from asset_files import Assets
    return Assets(CONFIG_ROOT,BACKUP_ROOT,audit_event,_safe_audit_diff)

def _asset_commands():
    specs={"@asset_list":(["path"],["q","offset","limit"]),
           "@asset_get":(["path"],["content","line_start","line_count"]),
           "@asset_backups":([],["path","offset","limit"]),
           "@asset_plan":(["action","path"],["expected_hash","content","data_base64","backup_id"]),
           "@asset_apply":(["action","path","plan_hash"],["expected_hash","content","data_base64","backup_id"])}
    return [{"domain":"forge_files","name":command,"type":command,"access":"write" if command=="@asset_apply" else "read",
             "transport":"integration_action" if command=="@asset_apply" else "integration_read",
             "required_fields":required,"optional_fields":optional,"managed_workflow":True,
             "call":{"tool":"ha_integration","body":{"domain":"forge_files","command":command,"confirm_write":True}} if command=="@asset_apply" else {"type":"integration","domain":"forge_files","command":command}}
             for command,(required,optional) in specs.items()]

def _workflows():
    if __package__:
        from .workflows import Workflows
    else:
        from workflows import Workflows
    return Workflows(BACKUP_ROOT,_batch_read_one,lambda body:_validate_batch_policy(WriteBatchRequest.model_validate(body)),backup_json,audit_event)

def _workflow_commands():
    specs={"@workflow_list":([],[]),"@workflow_get":(["name"],[]),"@workflow_run":(["name","inputs"],[]),
           "@workflow_plan":(["action","name"],["definition","expected_hash"]),"@workflow_apply":(["action","name","plan_hash"],["definition","expected_hash"])}
    rows=[]
    for command,(required,optional) in specs.items():
        write=command=="@workflow_apply"
        rows.append({"domain":"forge_workflows","name":command,"type":command,"access":"write" if write else "read","transport":"integration_action" if write else "integration_read",
                     "required_fields":required,"optional_fields":optional,"streaming":False,
                     "call":{"tool":"ha_integration","body":{"domain":"forge_workflows","command":command,"confirm_write":True}} if write else {"type":"integration","domain":"forge_workflows","command":command}})
    return rows

def _knowledge():
    if __package__:
        from .knowledge_store import Knowledge
    else:
        from knowledge_store import Knowledge
    return Knowledge(CONFIG_ROOT,audit=audit_event)

def _knowledge_commands():
    specs={"@knowledge_status":([],[]),"@knowledge_list":([],["q","kind","status","archived","limit","offset","revision"]),
           "@knowledge_get":(["id"],["offset","limit"]),"@knowledge_plan":(["action"],["id","entry","expected_version"]),
           "@knowledge_apply":(["action","plan_hash"],["id","entry","expected_version"])}
    return [{"domain":"forge_knowledge","name":name,"type":name,"access":"write" if name.endswith("_apply") else "read",
             "transport":"integration_action" if name.endswith("_apply") else "integration_read","required_fields":req,"optional_fields":opt,"streaming":False,
             "call":{"tool":"ha_integration","body":{"domain":"forge_knowledge","command":name,"confirm_write":True}} if name.endswith("_apply") else {"type":"integration","domain":"forge_knowledge","command":name}}
             for name,(req,opt) in specs.items()]

def _knowledge_execute(command,p,confirm,require_read):
    store=_knowledge()
    if command=="@knowledge_apply":
        if require_read or not confirm:raise HTTPException(403,"Explicit knowledge write required")
        return store.apply(p)
    if confirm:raise HTTPException(422,"Knowledge lookup and preview are read-only")
    if command=="@knowledge_status":
        if p:raise HTTPException(422,"Unexpected knowledge status parameters")
        value=store.status()
    elif command=="@knowledge_list":value=store.list(p)
    elif command=="@knowledge_get":value=store.get(p)
    elif command=="@knowledge_plan":value=store.plan(p)
    else:raise HTTPException(422,"Unsupported knowledge operation")
    return {"status":"ok","domain":"forge_knowledge","command":command,"access":"read","result":_redact_sensitive(value)}

def admin_knowledge(operation,p,confirm=False):
    if not isinstance(p,dict):raise ValueError("Invalid knowledge parameters")
    store=_knowledge()
    if operation=="status" and not p:return store.status()
    if operation=="list":return store.list(p)
    if operation=="get":return store.get(p,local=True)
    if operation=="plan":return store.plan(p)
    if operation=="apply" and confirm is True:return store.apply(p)
    if operation=="cleanup_preview":return store.cleanup_preview(p)
    if operation=="cleanup_apply" and confirm is True:return store.cleanup_apply(p)
    raise ValueError("Unknown or unconfirmed knowledge operation")
app.state.admin_knowledge=admin_knowledge

def _integration_execute(
    domain: str,
    command_type: str,
    payload: dict[str, Any] | None = None,
    *,
    confirm_write: bool = False,
    timeout: float = INTEGRATION_READ_TIMEOUT,
    require_read: bool = False,
    refresh: bool = False,
    response_offset: int = 0,
    response_limit: int | None = None,
) -> dict[str, Any]:
    domain = (domain or "").strip()
    command_type = (command_type or "").strip()
    if not domain or not command_type:
        raise HTTPException(400, "domain and command are required")

    if not _CUSTOM_WS_DOMAIN_RE.fullmatch(domain):
        raise HTTPException(400, "Invalid integration domain")
    if domain in _INTERNAL_INTEGRATION_DOMAINS or command_type.split("/", 1)[0] in _INTERNAL_INTEGRATION_DOMAINS:
        raise HTTPException(403, "Internal integration is protected")
    if domain=="forge_knowledge":
        return _knowledge_execute(command_type,payload or {},confirm_write,require_read)
    if domain == "forge_journal":
        return _journal_integration_execute(command_type,payload or {},confirm_write,require_read)
    if domain=="forge_config_history":
        value=_dashboard_history_execute(command_type,payload or {},confirm_write,require_read) if (payload or {}).get("config_domain")=="dashboard" else _config_history().execute(command_type,payload or {},confirm_write,require_read)
        return value if command_type.endswith("_apply") else {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain=="forge_files":
        value=_assets().execute(command_type,payload or {},confirm_write,require_read)
        return value if command_type=="@asset_apply" else {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain=="forge_workflows":
        value=_workflows().execute(command_type,payload or {},confirm_write,require_read)
        return value if command_type=="@workflow_apply" else {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}

    if domain=="shelly" and command_type=="@rpc_read":
        if confirm_write:raise HTTPException(422,"Shelly RPC configuration read is read-only")
        return {"status":"ok","domain":domain,"command":command_type,"access":"read","result":_shelly_config_read(payload or {})}
    if domain=="forge_diagnostics":
        if confirm_write:raise HTTPException(422,"Diagnostic operations are read-only")
        if __package__:from .diagnostic_reads import read
        else:from diagnostic_reads import read
        value=read(command_type,payload or {},config=lambda:ha_request("GET","/api/config",timeout=10),
                   ws=ha_ws_command,redact=_redact_sensitive,bluetooth=getattr(app.state,"bluetooth_diagnostics",None))
        return {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain=="forge_inventory" and command_type=="@installed_packages":
        if confirm_write:raise HTTPException(422,"Installation inventory is read-only")
        args=payload or {}
        if not isinstance(args,dict) or set(args)-{"include_usage"} or "include_usage" in args and type(args["include_usage"]) is not bool:raise HTTPException(422,"Invalid inventory parameters")
        if __package__:
            from .maintenance_management import installed_packages
        else:
            from maintenance_management import installed_packages
        try:config=ha_request("GET","/api/config",timeout=5)
        except HTTPException:config=None
        try:entries=ha_ws_command({"type":"config_entries/get"},timeout=10)
        except HTTPException:entries=None
        value=installed_packages(CONFIG_ROOT,args,config,entries,_dashboard_resource_list(),_dashboard_resource_audit() if args.get("include_usage") else None)
        return {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain in {"recorder_admin","logger_admin"} and command_type in native_management.DOMAINS[domain]:
        if command_type=="@recorder_apply" and (payload or {}).get("action") in {"pause","adjust_sum"} and not getattr(app.state,"critical_policy",None):
            raise HTTPException(409,"Set up Forge local administration to manage critical changes")
        if __package__:
            from .maintenance_management import Maintenance
        else:
            from maintenance_management import Maintenance
        manager=Maintenance(ws=ha_ws_command,export=_statistics_export,backup_details=_native_management()._restore_details,
            backup_data=backup_json,hash_data=config_hash,audit=audit_event,redact=_redact_sensitive)
        if command_type=="@recorded_activity":
            if confirm_write:raise HTTPException(422,"Recorder activity is read-only")
            if __package__:from .maintenance_management import recorded_activity
            else:from maintenance_management import recorded_activity
            value=recorded_activity(CONFIG_ROOT,payload or {},manager.info())
        else:value=manager.execute(domain,command_type,payload or {},confirm_write,require_read)
        return value if command_type.endswith("_apply") else {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain=="frontend_modules" and command_type in native_management.DOMAINS[domain]:
        if command_type=="@module_apply" and not getattr(app.state,"critical_policy",None):
            raise HTTPException(409,"Set up Forge local administration to manage critical changes")
        if __package__:
            from .yaml_management import FrontendModules
        else:
            from yaml_management import FrontendModules
        manager=FrontendModules(root=CONFIG_ROOT,hash_data=config_hash,audit=audit_event,backup=backup_file,check=check_config,
            protected=_yaml_protected_blocks,package_protected=_package_protected_sections,inventory=_yaml_path_inventory,
            scan=_scan_yaml_literal,invalidate=_invalidate_config_index_cache,lock=YAML_WRITE_LOCK,replace=_atomic_yaml_replace)
        value=manager.execute_module(command_type,payload or {},confirm_write,require_read)
        return value if command_type=="@module_apply" else {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain=="yaml_files" and command_type in native_management.DOMAINS[domain]:
        if command_type=="@file_apply" and (payload or {}).get("action")=="delete" and not getattr(app.state,"critical_policy",None):
            raise HTTPException(409,"Set up Forge local administration to manage critical changes")
        if __package__:
            from .yaml_management import Files
        else:
            from yaml_management import Files
        manager=Files(root=CONFIG_ROOT,hash_data=config_hash,audit=audit_event,backup=backup_file,check=check_config,
            protected=_yaml_protected_blocks,package_protected=_package_protected_sections,inventory=_yaml_path_inventory,
            scan=_scan_yaml_literal,invalidate=_invalidate_config_index_cache,lock=YAML_WRITE_LOCK,replace=_atomic_yaml_replace)
        value=manager.execute(command_type,payload or {},confirm_write,require_read)
        return value if command_type=="@file_apply" else {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain in {"system_updates","radio_network"} and command_type in native_management.DOMAINS[domain]:
        if command_type.endswith("_apply"):
            from importlib import import_module
            classify=import_module((__package__+"." if __package__ else "")+"risk_policy").classify
            if classify("integration",{"domain":domain,"command":command_type,"payload":payload or {}}) and not getattr(app.state,"critical_policy",None):
                raise HTTPException(409,"Set up Forge local administration to manage critical changes")
        if __package__:
            from .platform_management import Platform
        else:
            from platform_management import Platform
        manager=Platform(config=lambda:ha_request("GET","/api/config",timeout=10),request=ha_request,ws=ha_ws_command,
            hash_data=config_hash,audit=audit_event,redact=_redact_sensitive,backup_data=backup_json,backup_root=BACKUP_ROOT,nvm=_ha_nvm)
        value=manager.execute(domain,command_type,payload or {},confirm_write,require_read)
        if command_type.endswith("_apply"):return value
        return {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain=="supervisor_apps" and command_type in native_management.DOMAINS[domain]:
        if command_type in {"@app_apply","@repository_apply"}:
            from importlib import import_module
            classify=import_module((__package__+"." if __package__ else "")+"risk_policy").classify
            if classify("integration",{"domain":domain,"command":command_type,"payload":payload or {}}) and not getattr(app.state,"critical_policy",None):
                raise HTTPException(409,"Set up Forge local administration to manage critical changes")
        if __package__:
            from .supervisor_management import Apps
        else:
            from supervisor_management import Apps
        manager=Apps(config=lambda:ha_request("GET","/api/config",timeout=10),ws=ha_ws_command,hash_data=config_hash,
            audit=audit_event,redact=_redact_sensitive,backup_data=backup_json,log_tail=_ha_supervisor_log_tail,request=ha_request)
        value=manager.execute(command_type,payload or {},confirm_write,require_read)
        if command_type in {"@app_apply","@repository_apply"}:return value
        return {"status":"ok","domain":domain,"command":command_type,"access":"read","result":value}
    if domain in native_management.DOMAINS and command_type in native_management.DOMAINS[domain]:
        if command_type=="@config_apply" and (payload or {}).get("review_protected_conditions") is True:
            if __package__:
                from .risk_policy import APPROVED_CONDITION_EDITS
            else:
                from risk_policy import APPROVED_CONDITION_EDITS
            if (domain,(payload or {}).get("plan_hash")) not in APPROVED_CONDITION_EDITS.get():
                raise HTTPException(403,"Protected condition changes require exact MCP critical-policy authorization")
        if command_type.endswith("_apply") and isinstance(payload,dict) and ((domain=="calendar" and payload.get("action")=="delete") or (domain=="blueprint" and payload.get("action")=="delete") or (domain in {"registry_admin","assist_pipeline","backup"} and payload.get("action")=="delete") or (domain=="backup" and command_type=="@restore_selection_apply") or (domain in native_management.CONFIG_DOMAINS and (payload.get("action")=="delete" or payload.get("action")=="run" and payload.get("skip_condition") is True))):
            if not getattr(app.state,"critical_policy",None):raise HTTPException(409,"Set up Forge local administration to manage critical changes")
        return _native_management().execute(domain,command_type,payload or {},confirm_write,require_read)
    if domain == "external_services":
        if command_type in {"@log_sources","@log_tail"}:
            if confirm_write:raise HTTPException(403,"External logs are read-only")
            try:
                if command_type=="@log_sources":
                    if payload:raise ValueError("Unexpected log inventory payload")
                    result={"sources":service_admin.log_sources(BACKUP_ROOT)}
                else:result=service_admin.log_tail(BACKUP_ROOT,payload or {},_redact_known_secrets,_SENSITIVE_TEXT_RE)
            except PermissionError:raise HTTPException(403,"Log source not approved")
            except (OSError,ValueError,TypeError,KeyError):raise HTTPException(422,"Log source unavailable or invalid request")
            return {"status":"ok","domain":domain,"command":command_type,"access":"read","result":result}
        if __package__:
            from .supervisor_apps import COMMAND, discover
        else:
            from supervisor_apps import COMMAND, discover
        if confirm_write or command_type != COMMAND:
            raise HTTPException(403, "External service inventory supports only the fixed read")
        if payload is not None and payload != {}:
            raise HTTPException(422, "Unexpected external service inventory payload")
        result = discover(lambda: ha_request("GET", "/api/config", timeout=5),
                          lambda command: ha_ws_command(command, timeout=12))
        return {"status": "ok", "domain": domain, "command": command_type, "access": "read", "result": result}
    if domain == "matter_hub":
        if __package__:
            from .matter_hub import execute
        else:
            from matter_hub import execute
        if confirm_write:
            raise HTTPException(403, "Matter Hub is read-only")
        result = execute(command_type, payload if payload is not None else {},
                         lambda kind: ha_ws_command({"type": kind}, timeout=15))
        return {"status": "ok", "domain": domain, "command": command_type, "access": "read", "result": result}
    if command_type.startswith("@"):
        if not isinstance(payload if payload is not None else {}, dict):
            raise HTTPException(422, "Integration payload must be an object")
        payload = payload or {}
        if command_type == "@details":
            if payload:
                raise HTTPException(422, "Unexpected details payload")
            result = _integration_details(domain, refresh=refresh)
        elif command_type in {"@logs", "@error_log"}:
            rows, report = (_integration_logs if command_type == "@logs" else _integration_error_log)(domain, payload)
            return {"status": "ok", "domain": domain, "command": command_type, "access": "read",
                    "result": rows, "log_coverage": report}
        elif command_type == "@http_access_log" and domain == "hass_web_proxy":
            rows, report = _proxy_access_log(payload)
            return {"status": "ok", "domain": domain, "command": command_type, "access": "read",
                    "result": rows, "log_coverage": report}
        elif command_type == "@configuration":
            if set(payload) - {"entry_id"} or ("entry_id" in payload and not isinstance(payload["entry_id"], str)):
                raise HTTPException(422, "Only entry_id may be supplied")
            result = _integration_configuration(domain, entry_id=payload.get("entry_id"))
        elif command_type == "@statistics_diagnostics" and domain == "recorder":
            rows, diagnostics = _statistics_diagnostics(payload)
            return {"status": "ok", "domain": domain, "command": command_type, "access": "read",
                    "result": rows, "diagnostics": diagnostics}
        elif command_type == "@statistics_export" and domain == "recorder":
            rows, report = _statistics_export(payload)
            return {"status": "ok", "domain": domain, "command": command_type, "access": "read",
                    "result": rows, "export": report}
        elif command_type == "@statistics_native_prepend_plan" and domain == "recorder":
            result = _native_prepend_preview(payload)
        elif command_type == "@statistics_merge_plan" and domain == "recorder":
            result = _statistics_merge_plan(payload)
        elif command_type == "@statistics_migration_preview" and domain == "recorder":
            result = _statistics_migration_preview(payload)
        elif command_type == "@diagnostics":
            result = _integration_diagnostics(domain, payload, timeout=max(2.0, min(float(timeout), 120.0)))
        elif command_type.startswith("@http/"):
            result = _integration_local_http(domain, command_type, payload, timeout=max(2.0, min(float(timeout), 120.0)))
        else:
            raise HTTPException(404, "Unknown generic integration read")
        return {"status": "ok", "domain": domain, "command": command_type, "access": "read", "result": result}
    if domain == "hass_web_proxy" or command_type.startswith("hass_web_proxy/"):
        raise HTTPException(403, "Direct proxy dispatch is not a safe metadata read; use native integration inventory")
    if (domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS - {"hacs", "marketplace"}
            or command_type.split("/", 1)[0] in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS - {"hacs", "marketplace"}):
        raise HTTPException(403, "Integration dispatch is protected; use native validated administrative tools")
    if domain in {"hacs", "marketplace"} or command_type.startswith(("hacs/", "marketplace/")):
        if domain == "hacs" and command_type == "hacs/repository/resolve":
            return _hacs_resolve(payload, timeout=timeout)
        if domain not in {"hacs", "marketplace"} or command_type not in _NATIVE_INTEGRATION_READS[domain]:
            raise HTTPException(403, "Repository administration requires local Home Assistant access")
    # Native commands must use their exact owning domain and never route through
    # an unrelated custom component's source discovery.
    for native_domain, commands in _NATIVE_INTEGRATION_READS.items():
        if command_type in commands and domain != native_domain:
            raise HTTPException(403, "Integration command domain mismatch")

    command, cache_hit = _integration_command_info(domain, command_type, refresh=refresh)
    if command.get("requires_local_read_approval"):
        raise HTTPException(403, "Indirect source declaration requires explicit local read approval; runtime registration is not verified")
    if command["streaming"]:
        raise HTTPException(409, "Subscription/streaming integration commands are not supported by the one-shot API")
    if require_read and command["access"] != "read":
        raise HTTPException(409, {
            "message": "Batch integration reads accept read-only commands only",
            "access": command["access"],
            "command": command["type"],
        })
    if command["access"] != "read" and not confirm_write:
        raise HTTPException(409, {
            "message": "This integration command may change state; confirm_write=true is required",
            "access": command["access"],
            "command": command["type"],
        })

    clean_payload = _integration_validate_payload(command, payload)
    if command_type == "recorder/statistics_during_period":
        if not isinstance(clean_payload.get("statistic_ids"), list) or not clean_payload["statistic_ids"] or not all(isinstance(v, str) and v for v in clean_payload["statistic_ids"]):
            raise HTTPException(422, "Explicit statistic_ids required")
        if not isinstance(clean_payload.get("start_time"), str) or clean_payload.get("period") not in {"5minute", "hour", "day", "week", "month", "year"}:
            raise HTTPException(422, "start_time and valid period required")
    timeout = max(2.0, min(float(timeout), 120.0))
    outbound = {"type": command["type"], **clean_payload}
    target = f"{domain}:{command['type']}"
    started = time.perf_counter()
    try:
        if command["access"] == "read":
            cache_key = _stable_cache_key(
                "integration-read",
                {"domain": domain, "command": command["type"], "payload": clean_payload},
            )
            result = _batch_cached(cache_key, lambda: _store_read(outbound, timeout=timeout) if domain in {"hacs", "marketplace"} else _observed_integration_call(domain, outbound, timeout=timeout))
        else:
            result = _observed_integration_call(domain, outbound, timeout=timeout)
    except Exception as exc:
        if command["access"] != "read":
            try:
                audit_event(
                    "integration_action",
                    target,
                    "failed",
                    {"access": command["access"], "payload": _redact_sensitive(clean_payload)},
                    error=exc,
                )
            except Exception:
                pass
        raise

    safe_result = _integration_result_redact(result)
    # Bound large result lists before serializing. Cursor information lets GPT
    # retrieve later pages without transferring the entire HACS catalog.
    response_offset = max(0, int(response_offset))
    response_limit = max(1, int(response_limit)) if response_limit is not None else None
    page_info = []
    def bound_lists(node, path="result", depth=0):
        if depth > 10:
            return node
        if isinstance(node, list):
            if (response_limit is not None and len(node) > response_limit) or response_offset:
                page_info.append({"path": path, "total": len(node), "offset": response_offset, "limit": response_limit,
                                  "next_offset": response_offset + response_limit if response_limit is not None and response_offset + response_limit < len(node) else None})
                node = node[response_offset:response_offset + response_limit if response_limit is not None else None]
            return [bound_lists(v, path + "[]", depth + 1) for v in node]
        if isinstance(node, dict):
            return {k: bound_lists(v, path + "." + str(k), depth + 1) for k,v in node.items()}
        return node
    if command["access"] == "read":
        safe_result = bound_lists(safe_result)
    response = {
        "status": "ok",
        "domain": domain,
        "command": command["type"],
        "access": command["access"],
        "admin_required": command["admin_required"],
        "discovery_cache": "hit" if cache_hit else "miss",
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        "result": safe_result,
        "pages": page_info,
    }
    if command["access"] != "read":
        audit = audit_event(
            "integration_action",
            target,
            "success",
            {"access": command["access"], "payload": _redact_sensitive(clean_payload), "result": safe_result},
        )
        response["audit_event_id"] = audit["event_id"]
    return response

def _parse_backup_stamp(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y%m%d-%H%M%S-%f").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _file_datetime(path: Path, stamp: str | None = None) -> datetime:
    parsed = _parse_backup_stamp(stamp or "")
    if parsed is not None:
        return parsed
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def _backup_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not BACKUP_ROOT.exists():
        return records
    for path in BACKUP_ROOT.rglob("*"):
        if not path.is_file():
            continue
        try:
            rel = path.relative_to(BACKUP_ROOT)
        except ValueError:
            continue
        if not rel.parts:
            continue
        if rel.parts[0] in {"audit", "migration_plans"} or rel.name == RETENTION_STATUS_FILE.name:
            continue
        if rel.parts[0]=="asset-file-history":
            # Asset metadata and bytes form one revision. Retain the origin
            # and most recent per actual file, just like other backups.
            if len(rel.parts)!=2 or path.suffix!=".json" or path.is_symlink():continue
            try:
                meta,_=_assets()._record(path.stem,metadata_only=True)
                sidecar=path.with_suffix(".meta")
                size=path.stat().st_size+sidecar.stat().st_size
                records.append({"path":path,"paired":sidecar,"target":"asset:"+meta["path"],
                                "created":datetime.fromtimestamp(meta["created"],tz=timezone.utc),"size":size})
            except (HTTPException,OSError,ValueError,OverflowError):continue
            continue
        if rel.parts[0] == "yaml":
            if len(rel.parts) < 3:
                continue
            created = _file_datetime(path, rel.parts[1])
            target = "yaml:" + "/".join(rel.parts[2:])
        else:
            if len(rel.parts) < 3:
                continue
            created = _file_datetime(path, path.stem)
            target = rel.parts[0] + ":" + "/".join(rel.parts[1:-1])
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            continue
        records.append({"path": path, "target": target, "created": created, "size": size})
    return records


def _retention_keep_set(records: list[dict[str, Any]], now: datetime) -> set[Path]:
    keep: set[Path] = set()
    groups: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        groups.setdefault(rec["target"], []).append(rec)

    protect_after = now - timedelta(hours=RETENTION_PROTECT_HOURS)
    for items in groups.values():
        items.sort(key=lambda x: x["created"])
        # Origin anchor + latest state are permanent unless the file disappears manually.
        keep.add(items[0]["path"])
        keep.add(items[-1]["path"])
        buckets: dict[tuple[Any, ...], dict[str, Any]] = {}
        for rec in items:
            created = rec["created"]
            age = now - created
            if created >= protect_after or age <= timedelta(days=BACKUP_KEEP_ALL_DAYS):
                keep.add(rec["path"])
                continue
            if age <= timedelta(days=BACKUP_KEEP_DAILY_DAYS):
                bucket = ("day", created.year, created.month, created.day)
            elif age <= timedelta(days=BACKUP_KEEP_WEEKLY_DAYS):
                iso = created.isocalendar()
                bucket = ("week", iso.year, iso.week)
            else:
                bucket = ("month", created.year, created.month)
            previous = buckets.get(bucket)
            if previous is None or created > previous["created"]:
                buckets[bucket] = rec
        keep.update(rec["path"] for rec in buckets.values())
    return keep


def _remove_empty_backup_dirs() -> None:
    if not BACKUP_ROOT.exists():
        return
    for path in sorted((p for p in BACKUP_ROOT.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        if path in {BACKUP_ROOT, AUDIT_ROOT, MIGRATION_ROOT}:
            continue
        try:
            path.rmdir()
        except OSError:
            pass


def _audit_timestamp(raw: bytes) -> tuple[dict | None, datetime | None]:
    try:
        event = json.loads(raw)
        if not isinstance(event, dict):
            return None, None
        try:
            stamp = datetime.fromisoformat(str(event.get("timestamp", "")).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return event, None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return event, stamp
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None, None


def _prune_audit(now: datetime) -> tuple[int, int]:
    cutoff = now - timedelta(days=AUDIT_RETENTION_DAYS)
    removed_events = removed_diffs = 0
    referenced: set[Path] = set()
    # Hold the lock through replacement and orphan removal. Stream twice only
    # when pruning is necessary, avoiding a full-log allocation or needless SSD writes.
    with AUDIT_LOCK:
        if AUDIT_FILE.exists():
            with AUDIT_FILE.open("rb") as source:
                for raw in source:
                    event, stamp = _audit_timestamp(raw)
                    if stamp is not None and stamp < cutoff:
                        removed_events += 1
                        continue
                    if event and isinstance(event.get("diff_file"), str):
                        try:
                            referenced.add(_audit_diff_path(event))
                        except HTTPException:
                            pass
            if removed_events:
                with _private_atomic_file(AUDIT_FILE) as target, AUDIT_FILE.open("rb") as source:
                    for raw in source:
                        _, stamp = _audit_timestamp(raw)
                        if stamp is None or stamp >= cutoff:
                            target.write(raw)
        details = AUDIT_ROOT / "details"
        protect_after = now - timedelta(hours=RETENTION_PROTECT_HOURS)
        if details.exists():
            for path in details.glob("*.diff"):
                try:
                    created = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
                    if path.resolve() not in referenced and created < protect_after:
                        path.unlink()
                        removed_diffs += 1
                except FileNotFoundError:
                    pass
    return removed_events, removed_diffs


def _prune_migration_plans(now: datetime, *, aggressive: bool = False) -> tuple[int, int]:
    removed = 0
    freed = 0
    if not MIGRATION_ROOT.exists():
        return removed, freed
    cutoff = now - timedelta(days=MIGRATION_PLAN_RETENTION_DAYS)
    protect_after = now - timedelta(hours=RETENTION_PROTECT_HOURS)
    for path in sorted(MIGRATION_ROOT.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        created = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        if created >= protect_after:
            continue
        if created < cutoff or aggressive:
            try:
                size = stat.st_size
                path.unlink()
                removed += 1
                freed += size
            except FileNotFoundError:
                pass
    return removed, freed


def _directory_size(root: Path) -> int:
    total = 0
    if not root.exists():
        return total
    for path in root.rglob("*"):
        if path.is_file():
            try:
                total += path.stat().st_size
            except FileNotFoundError:
                pass
    return total


def _enforce_size_cap(now: datetime, records: list[dict[str, Any]]) -> tuple[int, int, bool]:
    total = _directory_size(BACKUP_ROOT)
    if total <= BACKUP_MAX_BYTES:
        return 0, 0, True

    removed = 0
    freed = 0
    # Migration plans are disposable planning state and go first under pressure.
    r, b = _prune_migration_plans(now, aggressive=True)
    removed += r
    freed += b
    total = _directory_size(BACKUP_ROOT)
    if total <= BACKUP_MAX_BYTES:
        return removed, freed, True

    current = [rec for rec in records if rec["path"].exists()]
    groups: dict[str, list[dict[str, Any]]] = {}
    for rec in current:
        groups.setdefault(rec["target"], []).append(rec)

    protected: set[Path] = set()
    protect_after = now - timedelta(hours=RETENTION_PROTECT_HOURS)
    for items in groups.values():
        items.sort(key=lambda x: x["created"])
        protected.add(items[0]["path"])   # origin anchor
        protected.add(items[-1]["path"])  # newest rollback
        protected.update(rec["path"] for rec in items if rec["created"] >= protect_after)

        # Keep one monthly checkpoint for the latest 24 months under cap pressure.
        months: set[tuple[int, int]] = set()
        for rec in sorted(items, key=lambda x: x["created"], reverse=True):
            key = (rec["created"].year, rec["created"].month)
            if key not in months and len(months) < 24:
                months.add(key)
                protected.add(rec["path"])

    def pressure_rank(rec: dict[str, Any]) -> tuple[int, datetime]:
        age = now - rec["created"]
        if age <= timedelta(days=BACKUP_KEEP_ALL_DAYS):
            tier = 0
        elif age <= timedelta(days=BACKUP_KEEP_DAILY_DAYS):
            tier = 1
        elif age <= timedelta(days=BACKUP_KEEP_WEEKLY_DAYS):
            tier = 2
        else:
            tier = 3
        return (tier, rec["created"])

    candidates = [rec for rec in current if rec["path"] not in protected]
    candidates.sort(key=pressure_rank)
    for rec in candidates:
        if total <= BACKUP_MAX_BYTES:
            break
        try:
            rec["path"].unlink()
            if rec.get("paired"):rec["paired"].unlink(missing_ok=True)
            total -= rec["size"]
            freed += rec["size"]
            removed += 1
        except FileNotFoundError:
            pass

    # Audit diffs are evidence rather than rollback snapshots. Only prune them if
    # the 10 GiB ceiling still cannot be met after thinning rollback backups.
    if total > BACKUP_MAX_BYTES:
        details = AUDIT_ROOT / "details"
        if details.exists():
            diff_candidates = []
            for path in details.glob("*.diff"):
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                created = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                if created < protect_after:
                    diff_candidates.append((created, path, stat.st_size))
            diff_candidates.sort(key=lambda x: x[0])
            for _, path, size in diff_candidates:
                if total <= BACKUP_MAX_BYTES:
                    break
                try:
                    path.unlink()
                    total -= size
                    freed += size
                    removed += 1
                except FileNotFoundError:
                    pass

    return removed, freed, total <= BACKUP_MAX_BYTES


def _retention_cleanup(*, force: bool = False, dry_run: bool = False) -> dict[str, Any]:
    global _RETENTION_LAST_RUN
    with RETENTION_LOCK:
        now_monotonic = time.monotonic()
        if not force and _RETENTION_LAST_RUN and now_monotonic - _RETENTION_LAST_RUN < RETENTION_INTERVAL_MINUTES * 60:
            return {"status": "skipped", "reason": "interval"}
        _RETENTION_LAST_RUN = now_monotonic

        now = datetime.now(timezone.utc)
        before_bytes = _directory_size(BACKUP_ROOT)
        records = _backup_records()
        keep = _retention_keep_set(records, now)
        planned_delete = [rec for rec in records if rec["path"] not in keep]

        if dry_run:
            return {
                "status": "dry_run",
                "version": "2.5.2",
                "backup_root": str(BACKUP_ROOT),
                "total_bytes": before_bytes,
                "max_bytes": BACKUP_MAX_BYTES,
                "backup_files": len(records),
                "would_delete_backup_files": len(planned_delete),
                "would_free_backup_bytes": sum(rec["size"] for rec in planned_delete),
                "policy": {
                    "keep_all_days": BACKUP_KEEP_ALL_DAYS,
                    "daily_until_days": BACKUP_KEEP_DAILY_DAYS,
                    "weekly_until_days": BACKUP_KEEP_WEEKLY_DAYS,
                    "monthly_after_days": BACKUP_KEEP_WEEKLY_DAYS,
                    "origin_anchor_per_target": True,
                    "audit_days": AUDIT_RETENTION_DAYS,
                    "migration_plan_days": MIGRATION_PLAN_RETENTION_DAYS,
                    "protect_hours": RETENTION_PROTECT_HOURS,
                    "max_gb": round(BACKUP_MAX_BYTES / 1024**3, 2),
                },
            }

        deleted_backup_files = 0
        freed_backup_bytes = 0
        for rec in planned_delete:
            try:
                rec["path"].unlink()
                if rec.get("paired"):rec["paired"].unlink(missing_ok=True)
                deleted_backup_files += 1
                freed_backup_bytes += rec["size"]
            except FileNotFoundError:
                pass

        removed_plans, freed_plans = _prune_migration_plans(now)
        removed_audit_events, removed_diffs = _prune_audit(now)
        _remove_empty_backup_dirs()

        remaining_records = _backup_records()
        cap_removed, cap_freed, cap_met = _enforce_size_cap(now, remaining_records)
        _remove_empty_backup_dirs()
        after_bytes = _directory_size(BACKUP_ROOT)

        result = {
            "status": "success",
            "version": "2.5.2",
            "timestamp": now.isoformat(),
            "before_bytes": before_bytes,
            "after_bytes": after_bytes,
            "max_bytes": BACKUP_MAX_BYTES,
            "cap_met": cap_met,
            "deleted_backup_files": deleted_backup_files + cap_removed,
            "removed_migration_plans": removed_plans,
            "removed_audit_events": removed_audit_events,
            "removed_orphan_diffs": removed_diffs,
            "freed_bytes": freed_backup_bytes + freed_plans + cap_freed,
            "policy": {
                "keep_all_days": BACKUP_KEEP_ALL_DAYS,
                "daily_until_days": BACKUP_KEEP_DAILY_DAYS,
                "weekly_until_days": BACKUP_KEEP_WEEKLY_DAYS,
                "monthly_after_days": BACKUP_KEEP_WEEKLY_DAYS,
                "origin_anchor_per_target": True,
                "audit_days": AUDIT_RETENTION_DAYS,
                "migration_plan_days": MIGRATION_PLAN_RETENTION_DAYS,
                "protect_hours": RETENTION_PROTECT_HOURS,
                "max_gb": round(BACKUP_MAX_BYTES / 1024**3, 2),
            },
        }
        _private_json(RETENTION_STATUS_FILE, result)
        if not cap_met:
            print(f"WARNING: backup retention could not reach {BACKUP_MAX_BYTES} bytes without deleting protected origin/latest snapshots")
        return result


def _maybe_retention_cleanup() -> None:
    try:
        _retention_cleanup()
    except Exception as exc:
        # Backup creation must never fail merely because maintenance failed.
        print(f"WARNING: backup retention cleanup failed: {exc}")


@app.on_event("startup")
def _startup_retention_cleanup() -> None:
    try:
        _retention_cleanup(force=True)
    except Exception as exc:
        print(f"WARNING: startup backup retention cleanup failed: {exc}")


@app.on_event("startup")
def _startup_turbo_warmup() -> None:
    # Never make API startup depend on a warm cache/connection.  Failure here
    # only means the first real request reconnects/discovers lazily.
    try:
        result = _warm_ha_ws_pool()
        if result["failed"]:
            print(f"WARNING: WS turbo warmup partial: {result}")
    except Exception as exc:
        print(f"WARNING: WS turbo warmup failed: {exc}")
    global _INTEGRATION_WARMUP_THREAD
    if _INTEGRATION_WARMUP_THREAD and _INTEGRATION_WARMUP_THREAD.is_alive():
        return
    _INTEGRATION_WARMUP_STOP.clear()
    _INTEGRATION_WARMUP_THREAD = threading.Thread(target=_warm_integration_sources,
        name="ha-gpt-source-warmup", daemon=True)
    _INTEGRATION_WARMUP_THREAD.start()


def _warm_integration_sources() -> None:
    # Warm only static descriptors, once, at low concurrency. Runtime data is
    # never pre-fetched or retained. A fresh request validates files again.
    base = CONFIG_ROOT / "custom_components"
    try:
        if not base.is_dir() or base.resolve() != base:
            return
        for child in sorted(base.iterdir()):
            if _INTEGRATION_WARMUP_STOP.is_set():
                return
            if (not _CUSTOM_WS_DOMAIN_RE.fullmatch(child.name) or
                    child.name in _INTERNAL_INTEGRATION_DOMAINS or not child.is_dir() or
                    not (child / "manifest.json").is_file()):
                continue
            try:
                _integration_discovery(child.name)
            except (HTTPException, OSError):
                pass  # Next explicit read reports any error; no stale fallback.
            if _INTEGRATION_WARMUP_STOP.wait(0.1):
                return
    except OSError:
        return


@app.on_event("shutdown")
def _stop_integration_warmup() -> None:
    _INTEGRATION_WARMUP_STOP.set()
    if _INTEGRATION_WARMUP_THREAD and _INTEGRATION_WARMUP_THREAD.is_alive():
        _INTEGRATION_WARMUP_THREAD.join(timeout=1)


@contextmanager
def _private_atomic_file(destination: Path):
    """Publish private, durable backup data or raise before the caller mutates HA.

    Directory creation is synced as well as file replacement. Callers hold the
    appropriate maintenance lock; this helper does not acquire locks itself.
    """
    if not destination.resolve().is_relative_to(BACKUP_ROOT):
        raise HTTPException(500, "Invalid backup destination")
    # Sync parents whose directory entries were newly created, rather than
    # repeatedly flushing the entire directory chain for every audit diff.
    missing = []
    directory = destination.parent
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".ha-gpt-backup-", suffix=".tmp", dir=destination.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, destination)
        for directory in dict.fromkeys([destination.parent, *(path.parent for path in missing)]):
            dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
    finally:
        temp.unlink(missing_ok=True)


def _private_json(destination: Path, data: Any) -> None:
    with _private_atomic_file(destination) as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"))


def backup_file(path: Path) -> Path:
    _maybe_retention_cleanup()
    relative = path.relative_to(CONFIG_ROOT)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    destination = BACKUP_ROOT / "yaml" / stamp / relative
    with RETENTION_LOCK:
        with _private_atomic_file(destination) as handle, path.open("rb") as source:
            shutil.copyfileobj(source, handle)
    return destination


def backup_json(kind: str, name: str, data: Any) -> Path:
    _maybe_retention_cleanup()
    safe_name = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    if safe_name in {"", ".", ".."}:
        safe_name = "_" + safe_name.replace(".", "_")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", kind):
        raise HTTPException(500, "Invalid backup kind")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    destination = BACKUP_ROOT / kind / safe_name / f"{stamp}.json"
    with RETENTION_LOCK:
        _private_json(destination, data)
    return destination


def config_hash(data: Any) -> str:
    encoded = json.dumps(
        data,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def text_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _redact_known_secrets(value: str) -> str:
    for secret in (API_KEY, HA_TOKEN, _ha_token(), instance_settings.get("MCP_OAUTH_LOGIN_SECRET", ""),
                   instance_settings.get("MCP_FORGE_NATIVE_KEY", ""), instance_settings.get("MATTER_HUB_PASSWORD", ""),
                   instance_settings.get("MCP_LOCAL_KEY",""),instance_settings.get("MCP_LAN_KEY",""),getattr(app.state,"lan_mcp_key",""),getattr(app.state,"effective_oauth_secret","")):
        if secret:
            value = value.replace(secret, "***REDACTED***")
    return value


_SENSITIVE_TEXT_RE = re.compile(r"(?i)(?:token|password|passwd|secret|api[_-]?key|authorization|credential|private[_-]?key|bearer\s|https?://[^/\s]+@)")
_WITHHELD_DIFF = "[Diff withheld: potentially sensitive content]"


def _safe_audit_diff(diff: str) -> str:
    # Free-form unified diffs may contain multiline credentials; suppress the
    # entire diff on a suspicious marker rather than leak continuation lines.
    if _SENSITIVE_TEXT_RE.search(diff):
        return _WITHHELD_DIFF
    return _redact_known_secrets(diff)


def _redact_sensitive(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            key_lower = str(key).casefold()
            if any(word in key_lower for word in SENSITIVE_KEYWORDS):
                result[key] = "***REDACTED***"
            else:
                result[key] = _redact_sensitive(item)
        return result
    if isinstance(value, list):
        return [_redact_sensitive(item) for item in value]
    if isinstance(value, str):
        return _redact_known_secrets(value)
    return value


def _diff_text(old_text: str, new_text: str, from_name: str, to_name: str) -> str:
    if _SENSITIVE_TEXT_RE.search(old_text) or _SENSITIVE_TEXT_RE.search(new_text):
        return _WITHHELD_DIFF
    return "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=from_name,
            tofile=to_name,
        )
    )


def _json_diff(old: Any, new: Any, name: str) -> str:
    old_text = json.dumps(old, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    new_text = json.dumps(new, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return _diff_text(old_text, new_text, f"{name}:before", f"{name}:after")


def audit_event(
    action: str,
    target: str,
    status: str,
    details: Any = None,
    error: Any = None,
    diff: str | None = None,
    *, durable: bool = False,
) -> dict[str, Any]:
    _maybe_retention_cleanup()
    now = datetime.now(timezone.utc)
    event_id = now.strftime("%Y%m%dT%H%M%S.%fZ") + "-" + secrets.token_hex(4)
    event: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": now.isoformat(),
        "actor": AUDIT_ACTOR,
        "action": action,
        "target": _redact_known_secrets(target),
        "status": status,
    }
    journal_id = AUDIT_JOURNAL_ID.get()
    if journal_id is not None:
        event["journal_id"] = journal_id
    if details is not None:
        event["details"] = _redact_sensitive(details)
    if error is not None:
        if isinstance(error, HTTPException):
            event["error"] = _redact_sensitive(error.detail)
        else:
            event["error"] = _redact_known_secrets(str(error))

    with RETENTION_LOCK, AUDIT_LOCK:
        AUDIT_ROOT.mkdir(parents=True, exist_ok=True)
        if diff:
            diff_path = AUDIT_ROOT / "details" / f"{event_id}.diff"
            with _private_atomic_file(diff_path) as handle:
                handle.write(_safe_audit_diff(diff).encode("utf-8"))
            event["diff_file"] = str(diff_path.relative_to(BACKUP_ROOT))
        line = (json.dumps(event, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
        fd = os.open(AUDIT_FILE, os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a+b") as handle:
            os.fchmod(handle.fileno(), 0o600)
            # A crash can leave an incomplete final line. Keep that evidence,
            # but never concatenate the next valid intent onto it.
            if handle.seek(0, os.SEEK_END):
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    handle.write(b"\n")
            handle.write(line)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        if durable:
            # Persist the directory entry too, including a newly created audit file.
            for directory in (AUDIT_ROOT, BACKUP_ROOT):
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
    return event


def _audit_diff_path(event: dict) -> Path:
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}", event_id):
        raise HTTPException(500, "Invalid audit diff path")
    expected = AUDIT_ROOT / "details" / f"{event_id}.diff"
    if event.get("diff_file") != str(expected.relative_to(BACKUP_ROOT)) or expected.resolve() != expected:
        raise HTTPException(500, "Invalid audit diff path")
    return expected


def _read_audit_event(event_id: str) -> dict[str, Any] | None:
    if not AUDIT_FILE.exists():
        return None
    # Event IDs are ASCII timestamps with a random suffix. Filter the raw
    # lines first so older large payloads need not be decoded on every lookup.
    if not isinstance(event_id,str):return None
    needle=event_id.encode("utf-8")
    with AUDIT_FILE.open("rb") as handle:
        for line in handle:
            if needle not in line:continue
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                continue
            if isinstance(event, dict) and event.get("event_id") == event_id:
                return event
    return None


def _local_journal_resolve(key: str, outcome: str, audit_event_id: str) -> dict[str, Any]:
    """Local CLI only. Require an actual correlated terminal audit record."""
    event = _read_audit_event(audit_event_id)
    if (not event or event.get("journal_id") != key
            or event.get("status") not in ("failed", "uncertain", "verified", "success", "rollback_verified")):
        raise ValueError("Correlated non-dispatch audit event required")
    if __package__:
        from .mcp_write_guard import WriteGuard
    else:
        from mcp_write_guard import WriteGuard
    return WriteGuard(BACKUP_ROOT / "mcp-write-guard.sqlite3").resolve_reviewed(key, outcome, audit_event_id)


# Read-only audit endpoints; historical audit events remain accessible.
@app.get("/audit", dependencies=[Depends(authorize)])
def list_audit_events(
    limit: int | None = Query(None, ge=1),
    action: str | None = Query(None),
    status: str | None = Query(None),
    q: str | None = Query(None),
    event_id: str | None = Query(None),
    include_diff: bool = Query(False),
    since: str | None = Query(None),
    until: str | None = Query(None),
    journal_id: str | None = Query(None),
):
    if isinstance(journal_id, str) and not re.fullmatch(r"[a-f0-9]{64}", journal_id):
        raise HTTPException(422, "Invalid journal ID")
    start = _parse_datetime(since) if isinstance(since, str) else None
    end = _parse_datetime(until) if isinstance(until, str) else None
    if start and end and start > end:
        raise HTTPException(422, "Invalid audit time range")
    if event_id:
        event = _read_audit_event(event_id)
        if event is None:
            raise HTTPException(404, "Audit event not found")
        result = dict(event)
        if include_diff and event.get("diff_file"):
            path = _audit_diff_path(event)
            if path.exists():
                result["diff"] = _safe_audit_diff(path.read_text(encoding="utf-8"))
        return result

    if not AUDIT_FILE.exists():
        return []

    matches: list[dict[str, Any]] = []
    with AUDIT_FILE.open("rb") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            if start or end:
                try:
                    stamp = _parse_datetime(event.get("timestamp"))
                except (HTTPException, AttributeError, TypeError):
                    continue
                if stamp is None or (start and stamp < start) or (end and stamp > end):
                    continue
            if isinstance(journal_id, str):
                details = event.get("details")
                legacy_batch = (event.get("action") in {"write_batch", "write_batch_start", "write_batch_child"}
                                and isinstance(details, dict) and details.get("recovery_id") == journal_id)
                if event.get("journal_id") != journal_id and not legacy_batch:
                    continue
            if action and event.get("action") != action:
                continue
            if status and event.get("status") != status:
                continue
            if q and q.casefold() not in json.dumps(event, ensure_ascii=False).casefold():
                continue
            matches.append(event)
            if type(limit) is int and len(matches) > limit:
                matches.pop(0)

    matches.reverse()
    return matches


@app.get("/audit/{event_id}", dependencies=[Depends(authorize)])
def get_audit_event(event_id: str):
    event = _read_audit_event(event_id)
    if event is None:
        raise HTTPException(404, "Audit event not found")

    result = dict(event)
    diff_file = event.get("diff_file")
    if diff_file:
        path = _audit_diff_path(event)
        if path.exists():
            result["diff"] = _safe_audit_diff(path.read_text(encoding="utf-8"))
    return result


def check_config():
    return ha_request("POST", "/api/config/core/check_config", {})


def _parse_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"Invalid ISO datetime: {value}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def validate_period(start: str | None, end: str | None):
    start_dt = _parse_datetime(start)
    end_dt = _parse_datetime(end)

    if start_dt is None:
        return

    compare_end = end_dt or datetime.now(timezone.utc)
    if compare_end < start_dt:
        raise HTTPException(400, "end must be after start")


def _history_path(base: str, start: str | None) -> str:
    if not start:
        return base
    return f"{base}/{quote(start, safe=':TZ+-')}"


def _require_list_not_null(data: dict[str, Any], key: str):
    if key in data and data[key] is None:
        raise HTTPException(400, f"{key}=null is not valid; use [] to clear it")


class PatchRequest(BaseModel):
    path: str
    old_text: str
    new_text: str
    reload: Literal["none", "automations", "all"] = "automations"


class EntityRegistryUpdateRequest(BaseModel):
    entity_id: str
    aliases: list[str | None] | None = None
    area_id: str | None = None
    categories: dict[str, str | None] | None = None
    device_class: str | None = None
    icon: str | None = None
    labels: list[str] | None = None
    name: str | None = None
    new_entity_id: str | None = None
    disabled_by: Literal["user"] | None = None
    hidden_by: Literal["user"] | None = None


class DeviceRegistryUpdateRequest(BaseModel):
    device_id: str
    area_id: str | None = None
    disabled_by: Literal["user"] | None = None
    labels: list[str] | None = None
    name_by_user: str | None = None


class AreaRegistryUpdateRequest(BaseModel):
    area_id: str
    aliases: list[str] | None = None
    floor_id: str | None = None
    humidity_entity_id: str | None = None
    icon: str | None = None
    labels: list[str] | None = None
    name: str | None = None
    picture: str | None = None
    temperature_entity_id: str | None = None


class ServiceCallRequest(BaseModel):
    model_config = {"extra": "forbid"}
    domain: str
    service: str
    target: dict[str, Any] | None = None
    service_data: dict[str, Any] | None = None
    return_response: bool = False


class TemplateRequest(BaseModel):
    template: str


class DashboardPatchRequest(BaseModel):
    mode: Literal["full", "fragment"] = "full"
    url_path: str = "default"
    old_config: Any | None = None
    new_config: Any | None = None
    pointer: str | None = None
    old_fragment: Any | None = None
    new_fragment: Any | None = None
    expected_dashboard_hash: str | None = None


_MDI_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MDI_CATALOG_CACHE = {"mtime": None, "names": None}
_MDI_CATALOG_LOCK = threading.Lock()


def _mdi_catalog():
    path = BACKUP_ROOT.parent / "mdi-icons.json"
    with _MDI_CATALOG_LOCK:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
                return None
            mtime = path.stat().st_mtime_ns
            if _MDI_CATALOG_CACHE["mtime"] == mtime:
                return _MDI_CATALOG_CACHE["names"]
            value = json.loads(path.read_text())
            icons = value.get("icons")
            if not isinstance(icons, list) or not 1000 <= len(icons) <= 50000 or any(not isinstance(i, str) or not _MDI_NAME.fullmatch(i) for i in icons):
                return None
            names = frozenset(icons)
            if len(names) < 1000:
                return None
            _MDI_CATALOG_CACHE.update(mtime=mtime, names=names)
            return names
        except (OSError, ValueError, TypeError, AttributeError):
            return None


def _validate_mdi_icon(icon):
    # Custom icon packs and templated/dynamic icons are not MDI catalog values.
    if icon is None or not isinstance(icon, str) or not icon.startswith("mdi:") or "{{" in icon or "{%" in icon:
        return
    name = icon[4:]
    if not _MDI_NAME.fullmatch(name):
        raise HTTPException(422, "Invalid MDI icon syntax")
    names = _mdi_catalog()
    if names is not None and name not in names:
        raise HTTPException(422, {"code": "unknown_mdi_icon", "icon": icon,
                                 "message": "Icon not in local HA frontend catalog; refresh with ha-gpt mdi-sync if HA was updated"})


class DashboardManageRequest(BaseModel):
    model_config = {"extra": "forbid"}
    operation: Literal["create", "update", "delete"]
    url_path: str
    title: str | None = None
    config: dict[str, Any] | None = None
    icon: str | None = None
    show_in_sidebar: bool | None = Field(default=None, strict=True)
    require_admin: bool | None = Field(default=None, strict=True)
    expected_hash: str | None = None
    confirm_delete: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_operation(self):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,63}", self.url_path) or "-" not in self.url_path:
            raise ValueError("url_path must be a non-reserved slug containing a hyphen")
        if self.operation in {"create", "update"}:
            if not self.title or not self.title.strip() or len(self.title) > 100:
                raise ValueError("title must be 1-100 characters")
            if self.icon is not None and not re.fullmatch(r"mdi:[a-z0-9]+(?:-[a-z0-9]+)*", self.icon):
                raise ValueError("icon must be a mdi: icon string")
            if any(name in self.model_fields_set and getattr(self, name) is None for name in ("show_in_sidebar", "require_admin")):
                raise ValueError("sidebar/admin flags must be booleans")
        if self.operation == "create" and "config" in self.model_fields_set and (self.config is None or not isinstance(self.config.get("views"), list)):
            raise ValueError("config must contain views array")
        if self.operation != "create" and not self.expected_hash:
            raise ValueError("expected_hash required")
        if self.operation == "delete" and not self.confirm_delete:
            raise ValueError("confirm_delete=true required")
        return self


class HelperReferenceRequest(BaseModel):
    action: Literal["scan", "replace"]
    old_entity_id: str
    new_entity_id: str | None = None
    config_entry_ids: list[str] | None = None


class EntityMigrationPlanRequest(BaseModel):
    old_entity_id: str
    new_entity_id: str


class EntityMigrationExecuteRequest(BaseModel):
    plan_hash: str


class PluginConfigRequest(BaseModel):
    # The GPT-facing contract deliberately keeps plugin/operation open-ended.
    # The server remains authoritative and rejects unknown routes in the
    # dispatcher.  This lets new adapters ship server-side without requiring a
    # new Custom-GPT schema for every plugin name or operation.
    plugin: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")
    operation: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")
    payload: dict[str, Any] | None = None
    domain: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")
    item_id: str | None = None
    q: str | None = None
    expected_hash: str | None = None
    changes: dict[str, Any] | None = None
    offset: int | None = Field(default=None, ge=0)
    limit: int | None = Field(default=None, ge=1)
    confirm_delete: bool = False
    selector: dict[str, Any] | None = None
    patches: list[dict[str, Any]] | None = None
    old_entity_id: str | None = None
    new_entity_id: str | None = None
    integration_domain: str | None = None
    flow_id: str | None = None
    flow_kind: str | None = Field(default=None, min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    user_input: dict[str, Any] | None = None
    target: dict[str, Any] | None = None
    service_data: dict[str, Any] | None = None
    statistic_ids: list[str] | None = None
    entity_id: str | None = None
    old_area_id: str | None = None
    new_area_id: str | None = None
    url_path: str | None = None
    dashboard_id: str | None = None
    resource_id: str | None = None
    view_index: int | None = None
    position: int | None = None
    return_response: bool = False

    @model_validator(mode="before")
    @classmethod
    def _merge_stable_payload(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        payload = data.get("payload")
        if payload is None:
            return data
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")

        known = set(cls.model_fields) - {"plugin", "operation", "payload"}
        for key, item in payload.items():
            if key not in known:
                # Keep unknown fields in payload for future adapters; existing
                # handlers only receive fields they explicitly understand.
                continue
            if key in data and data[key] is not None and data[key] != item:
                raise ValueError(f"Conflicting plugin parameter: {key}")
            if key not in data or data[key] is None:
                data[key] = item
        return data



class IntegrationActionRequest(BaseModel):
    response_offset: int = Field(default=0, ge=0)
    response_limit: int | None = Field(default=None, ge=1)
    domain: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")
    command: str = Field(min_length=1, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)
    confirm_write: bool = False
    timeout: float = Field(default=30.0, ge=2.0, le=120.0)
    refresh: bool = False


class CoreDispatchRequest(BaseModel):
    operation: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")
    payload: dict[str, Any] = Field(default_factory=dict)
    # Explicit fields improve tool compatibility while preserving the generic payload.
    integration_domain: str | None = None
    selector: dict[str, Any] | None = None
    flow_kind: str | None = None
    changes: dict[str, Any] | None = None
    item_id: str | None = None
    expected_hash: str | None = None
    q: str | None = None
    offset: int | None = Field(default=None, ge=0)
    limit: int | None = Field(default=None, ge=1)
    confirm_delete: bool = False


class HelperConfigRequest(CoreDispatchRequest):
    helper_type: Literal["native", "template", "native_helper", "template_helper"]
    domain: str | None = None


class SystemConfigRequest(CoreDispatchRequest):
    component: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")


class RepairsRequest(BaseModel):
    operation: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    domain: str | None = None
    issue_id: str | None = None
    ignore: bool | None = None
    flow_id: str | None = None
    user_input: dict[str, Any] | None = None
    q: str | None = None


@app.get("/ha/integrations", dependencies=[Depends(authorize)])
def get_integrations(
    domain: str | None = Query(None),
    refresh: bool = Query(False),
    full: bool = Query(False),
    mode: str | None = None,
    q: str | None = None,
):
    started = time.perf_counter()
    if mode == "functions":
        return _integration_function_catalog(domain=domain, q=q, refresh=bool(refresh))
    if mode is not None and mode != "list":
        raise HTTPException(422, "Integration mode must be list or functions")
    if q is not None and not isinstance(q, str):
        raise HTTPException(422, "Integration search query must be a string")
    if domain in {"forge_journal","forge_workflows","forge_files","forge_config_history","forge_knowledge"}:
        return {"domain":domain,"configured":True,"commands":_journal_commands() if domain=="forge_journal" else _workflow_commands() if domain=="forge_workflows" else _asset_commands() if domain=="forge_files" else _config_history_commands() if domain=="forge_config_history" else _knowledge_commands()}
    if domain in native_management.DOMAINS and domain not in {*native_management.CONFIG_DOMAINS,"assist_pipeline"}:
        return {"domain":domain,"commands":native_management.descriptors(domain),"availability":"Verify actual HA integration, supported features and plan before write."}
    if domain == "external_services":
        if __package__:
            from .supervisor_apps import function_descriptor
        else:
            from supervisor_apps import function_descriptor
        return {"domain": domain, "configured": None, "read_only": True, "commands": [function_descriptor(), *_external_log_descriptors()]}
    if domain == "matter_hub":
        if __package__:
            from .matter_hub import descriptor
        else:
            from matter_hub import descriptor
        return descriptor()
    if domain:
        discovery, cache_hit = _integration_discovery(domain, refresh=bool(refresh))
        discovery = _annotate_registry(discovery, _runtime_registry_snapshot(refresh=bool(refresh)))
        return {
            "domain": domain,
            "cache": "hit" if cache_hit else "miss",
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            **discovery,
            **({"managed_commands":native_management.descriptors(domain)} if domain in native_management.DOMAINS else {}),
            "generic_reads": ["@details", "@logs", "@error_log"] + (["@http_access_log"] if domain == "hass_web_proxy" else []) + (["@configuration"] if domain not in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS - {"hass_web_proxy", "hacs", "marketplace"} else []) + (["@diagnostics"] if domain not in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS else []) + (["@statistics_diagnostics", "@statistics_migration_preview", "@statistics_export", "@statistics_merge_plan", "@statistics_native_prepend_plan"] if domain == "recorder" else []) + list(_local_http_rules(domain)),
            "function_search": {"type": "integrations", "mode": "functions", "domain": domain},
            **({"managed_reads":["@rpc_read"]} if domain=="shelly" else {}),
            "command_discovery_complete": discovery["command_discovery_complete"],
        }
    catalog, cache_hit = _integration_catalog(refresh=bool(refresh), full=bool(full))
    if q:
        tokens = q.casefold().split()
        catalog = [row for row in catalog if _catalog_matches(row, tokens)]
    return {
        "integrations": catalog,
        "count": len(catalog),
        "cache": "hit" if cache_hit else "miss",
        "cache_ttl_seconds": INTEGRATIONS_CACHE_TTL,
        "inventory_freshness": "live_per_request",
        "source_cache_validation": "file_metadata_per_use",
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
    }


@app.post("/ha/integrations/action", dependencies=[Depends(authorize)])
def integration_action(request: IntegrationActionRequest, http_request: Request):
    if request.domain=="radio_network" and request.command=="@radio_apply" and request.payload.get("action") in {"network_restore","nvm_restore"}:
        if not http_request.scope.get("ha_gpt_internal_mcp") or not getattr(app.state,"critical_policy",None):
            raise HTTPException(403,"Network restoration requires Forge permission policy")
    if request.domain=="supervisor_apps" and request.command=="@repository_apply":
        if not http_request.scope.get("ha_gpt_internal_mcp") or not getattr(app.state,"critical_policy",None):
            raise HTTPException(403,"Repository changes require Forge permission policy")
    if request.domain=="forge_config_history" and request.command=="@config_restore_apply":
        if not http_request.scope.get("ha_gpt_internal_mcp") or not getattr(app.state,"critical_policy",None):
            raise HTTPException(403,"Object restoration requires Forge permission policy")
    if request.domain=="frontend_modules" and request.command=="@module_apply":
        if not http_request.scope.get("ha_gpt_internal_mcp") or not getattr(app.state,"critical_policy",None):
            raise HTTPException(403,"Frontend module migration requires Forge permission policy")
    if request.domain=="forge_files" and request.command=="@asset_apply":
        from importlib import import_module
        policy=import_module((__package__+"." if __package__ else "")+"risk_policy")
        if policy.classify("integration",request.model_dump()) and (not http_request.scope.get("ha_gpt_internal_mcp") or not getattr(app.state,"critical_policy",None)):
            raise HTTPException(403,"Critical asset changes require Forge permission policy")
    if request.domain=="forge_workflows" and request.command=="@workflow_apply" and request.payload.get("action")=="delete":
        if not http_request.scope.get("ha_gpt_internal_mcp") or not getattr(app.state,"critical_policy",None):
            raise HTTPException(403,"Saved workflow deletion requires MCP permission policy")
    if request.command in {"@critical_prepare", "@critical_execute"}:
        # Only the trusted internal MCP transport can supply an actor identity.
        actor = http_request.scope.get("ha_gpt_mcp_actor", "local")
        return _critical_action(request.domain, request.command, request.payload, request.confirm_write, actor=actor,
            local_approval=http_request.scope.get("ha_gpt_local_admin_proof") is True)
    return _integration_execute(
        request.domain,
        request.command,
        request.payload,
        confirm_write=request.confirm_write,
        timeout=request.timeout,
        require_read=False,
        refresh=request.refresh,
        response_offset=request.response_offset,
        response_limit=request.response_limit,
    )


@app.post("/ha/repairs", dependencies=[Depends(authorize)])
def manage_repairs(request: RepairsRequest):
    operation = request.operation
    if operation in {"fix_start","fix_submit"}:
        _require_effect_authorization("repairs",request.model_dump(exclude_none=True))
    if operation == "capabilities":
        return {
            "operations": ["capabilities", "list", "get", "ignore", "fix_start", "fix_get", "fix_submit", "fix_abort"],
            "transport": "Home Assistant repairs API",
        }

    if operation == "list":
        result = ha_ws_command({"type": "repairs/list_issues"}) or {}
        issues = result.get("issues", []) if isinstance(result, dict) else []
        if not isinstance(issues, list):
            issues = []
        if request.q:
            needle = request.q.casefold()
            issues = [x for x in issues if needle in json.dumps(x, ensure_ascii=False, default=str).casefold()]
        return {"issues": issues, "count": len(issues)}

    if operation in {"get", "ignore", "fix_start"}:
        domain = (request.domain or "").strip()
        issue_id = (request.issue_id or "").strip()
        if not domain or not issue_id:
            raise HTTPException(400, "domain and issue_id are required")
        target = f"{domain}:{issue_id}"

        if operation == "get":
            return {
                "domain": domain,
                "issue_id": issue_id,
                "result": ha_ws_command({"type": "repairs/get_issue_data", "domain": domain, "issue_id": issue_id}),
            }

        if operation == "ignore":
            if request.ignore is None:
                raise HTTPException(400, "ignore is required")
            details = {"domain": domain, "issue_id": issue_id, "ignore": bool(request.ignore)}
            try:
                result = ha_ws_command({
                    "type": "repairs/ignore_issue",
                    "domain": domain,
                    "issue_id": issue_id,
                    "ignore": bool(request.ignore),
                })
                audit = audit_event("repairs_ignore", target, "success", details)
                return {"status": "changed", **details, "result": result, "audit_event_id": audit["event_id"]}
            except Exception as exc:
                audit_event("repairs_ignore", target, "failed", details, error=exc)
                raise

        details = {"domain": domain, "issue_id": issue_id}
        try:
            result = ha_request("POST", "/api/repairs/issues/fix", {"handler": domain, "issue_id": issue_id})
            if isinstance(result,dict) and isinstance(result.get("flow_id"),str):
                details["flow_id"]=result["flow_id"]
            audit = audit_event("repairs_fix_start", target, "success", details)
            if isinstance(result, dict):
                result = dict(result)
                result["audit_event_id"] = audit["event_id"]
                return result
            return {"result": result, "audit_event_id": audit["event_id"]}
        except Exception as exc:
            audit_event("repairs_fix_start", target, "failed", details, error=exc)
            raise

    if operation in {"fix_get", "fix_submit", "fix_abort"}:
        flow_id = (request.flow_id or "").strip()
        if not flow_id:
            raise HTTPException(400, "flow_id is required")
        path = f"/api/repairs/issues/fix/{quote(flow_id, safe='')}"
        if operation == "fix_get":
            return ha_request("GET", path)
        action = "repairs_fix_submit" if operation == "fix_submit" else "repairs_fix_abort"
        try:
            if operation == "fix_submit":
                result = ha_request("POST", path, request.user_input or {})
            else:
                result = ha_request("DELETE", path)
            audit = audit_event(action, flow_id, "success", {"flow_id": flow_id})
            if isinstance(result, dict):
                result = dict(result)
                result["audit_event_id"] = audit["event_id"]
                return result
            return {"result": result, "audit_event_id": audit["event_id"]}
        except Exception as exc:
            audit_event(action, flow_id, "failed", {"flow_id": flow_id}, error=exc)
            raise

    raise HTTPException(400, f"Unsupported repairs operation: {operation}")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "version": app.version,
        "contract_version": API_CONTRACT_VERSION,
    }


def _health_failure(exc: Exception) -> dict[str, Any]:
    # Never echo upstream response bodies, URLs, credentials or exception text.
    status = getattr(exc, "status_code", None)
    if status in (401, 403):
        code = "authorization_failed"
    elif status == 504 or isinstance(exc, TimeoutError):
        code = "timeout"
    elif status in (502, 503):
        code = "upstream_unavailable"
    else:
        code = "probe_failed"
    return {"code": code, "type": type(exc).__name__, "http_status": status if type(status) is int else None}


_RESTART_RECONCILE_LOCK=threading.Lock()


def _reconcile_observed_restart():
    """Resolve only an exact restart audit with a fresh, running HA process.

    HA terminates its websocket during restart; a healthy connection alone
    cannot prove that the process restarted. Bound by the dispatch time and
    correlate the journal identity. No original command is ever replayed.
    """
    if not _RESTART_RECONCILE_LOCK.acquire(blocking=False):return
    try:
        now=time.time()
        guard=app.state.write_guard
        keys={row["journal_id"] for row in guard.unresolved() if row["action"]=="integration" and 0<=now-datetime.fromisoformat(row["created_at"]).timestamp()<=1800 and (row["status"]=="uncertain" or now-datetime.fromisoformat(row["created_at"]).timestamp()>180)}
        if not keys or not AUDIT_FILE.is_file():return
        # Bounded audit tail; missing evidence remains unresolved, never guessed.
        with AUDIT_FILE.open("rb") as handle:
            size=handle.seek(0,os.SEEK_END);start=max(0,size-2097152);handle.seek(start)
            if start:handle.readline()
            records={}
            for line in handle:
                if b'"homeassistant_restart"' not in line:continue
                try:event=json.loads(line)
                except (ValueError,TypeError):continue
                if event.get("journal_id") in keys and event.get("action")=="homeassistant_restart" and event.get("target")=="homeassistant.restart" and event.get("status")=="dispatching" and event.get("details")=={"action":"restart","plan_verified":True}:
                    records[event["journal_id"]]=event
        if not records:return
        boot=ha_ws_command({"type":"ha_mcp_forge/boot_status"},timeout=5)
        started=boot.get("process_started_at") if isinstance(boot,dict) and boot.get("running") is True else None
        if type(started) not in (int,float) or not 0<started<=now:return
        for key,event in records.items():
            stamp=datetime.fromisoformat(event["timestamp"]).timestamp()
            if not stamp<started<=stamp+300:continue
            token=AUDIT_JOURNAL_ID.set(key)
            try:
                evidence=audit_event("homeassistant_restart","homeassistant.restart","verified",{"assessment":"new_ha_process_running","dispatch_event_id":event["event_id"],"process_started_at":started,"original_write_not_retried":True},durable=True)
                guard.resolve_restart_observed(key,evidence["event_id"])
            finally:AUDIT_JOURNAL_ID.reset(token)
    except (HTTPException,OSError,ValueError,KeyError,AttributeError,TypeError,sqlite3.Error):
        pass
    finally:_RESTART_RECONCILE_LOCK.release()


@app.get("/health/deep", dependencies=[Depends(authorize)])
def health_deep():
    """Authenticated end-to-end smoke test for doctor/monitoring."""
    checks: dict[str, Any] = {}
    failures: dict[str, Any] = {}

    try:
        ha_request("GET", "/api/", timeout=15)
        checks["ha_rest"] = True
    except Exception as exc:
        checks["ha_rest"] = False
        failures["ha_rest"] = _health_failure(exc)

    try:
        areas = ha_ws_command({"type": "config/area_registry/list"}, timeout=15)
        checks["ha_websocket"] = True
        checks["ha_websocket_result_type"] = type(areas).__name__
    except Exception as exc:
        checks["ha_websocket"] = False
        failures["ha_websocket"] = _health_failure(exc)

    integration_fields = set(IntegrationActionRequest.model_fields)
    required_integration_fields = {"domain", "command", "payload", "confirm_write", "timeout"}
    integrations_contract_ok = required_integration_fields.issubset(integration_fields)
    checks["integrations_request_model"] = integrations_contract_ok
    if not integrations_contract_ok:
        failures["integrations_request_model"] = {
            "missing": sorted(required_integration_fields - integration_fields),
        }

    service_fields = set(ServiceCallRequest.model_fields)
    required_service_fields = {"domain", "service", "target", "service_data", "return_response"}
    service_contract_ok = required_service_fields.issubset(service_fields)
    checks["service_request_model"] = service_contract_ok
    if not service_contract_ok:
        failures["service_request_model"] = {
            "missing": sorted(required_service_fields - service_fields),
        }

    config_flow_fields = set(PluginConfigRequest.model_fields)
    required_config_flow_fields = {"integration_domain", "item_id", "flow_kind", "changes", "selector"}
    config_flow_execute_ok = required_config_flow_fields.issubset(config_flow_fields)
    checks["config_flow_execute_model"] = config_flow_execute_ok
    if not config_flow_execute_ok:
        failures["config_flow_execute_model"] = {
            "missing": sorted(required_config_flow_fields - config_flow_fields),
        }

    try:
        catalog, _cache_hit = _integration_catalog()
        domains = {item.get("domain") for item in catalog if isinstance(item, dict)}
        hidden_ok = not (domains & _INTERNAL_INTEGRATION_DOMAINS)
        checks["integrations_internal_hidden"] = hidden_ok
        checks["integrations_detected"] = len(catalog)
        if not hidden_ok:
            failures["integrations_internal_hidden"] = {
                "domains": sorted(domains & _INTERNAL_INTEGRATION_DOMAINS),
            }
    except Exception as exc:
        hidden_ok = False
        checks["integrations_internal_hidden"] = False
        failures["integrations_internal_hidden"] = _health_failure(exc)

    if getattr(app.state, "runtime_inventory", None) is not None:
        registry = _runtime_registry_snapshot()
        checks["runtime_inventory"] = {"source":"home_assistant","complete":registry["complete"],
                                       "commands":len(registry["commands"])}
    try:
        if checks.get("ha_rest") and checks.get("ha_websocket"):_reconcile_observed_restart()
        checks["write_journal"] = app.state.write_guard.diagnostics()
        journal_ok = True
    except Exception as exc:
        journal_ok = False
        failures["write_journal"] = _health_failure(exc)
    checks["write_journal_available"] = journal_ok
    checks["turbo"] = {
        "http_keepalive": True,
        "http_max_connections": HA_HTTP_POOL_CONNECTIONS,
        "ws_pool": _ha_ws_pool_metrics(),
        "batch_worker_limit": _BATCH_WORKER_LIMIT,
        "read_snapshots": READ_SNAPSHOTS.stats(),
        "integrations_cache_ttl_seconds": INTEGRATIONS_CACHE_TTL,
        "integration_source_cache_validation": "file_metadata_per_use",
        "integration_runtime_evidence_ttl_seconds": INTEGRATION_RUNTIME_EVIDENCE_TTL,
        "config_index_cache_ttl_seconds": CONFIG_INDEX_CACHE_TTL,
        "config_entry_cache_ttl_seconds": CONFIG_ENTRY_CACHE_TTL,
        "entity_registry_cache": {
            "ttl_seconds": ENTITY_REGISTRY_CACHE_TTL,
            "hits": _ENTITY_REGISTRY_LIST_COUNTERS["hits"],
            "misses": _ENTITY_REGISTRY_LIST_COUNTERS["misses"],
            "invalidations": _ENTITY_REGISTRY_LIST_COUNTERS["invalidations"],
        },
    }

    ok = (
        bool(checks.get("ha_rest"))
        and bool(checks.get("ha_websocket"))
        and integrations_contract_ok
        and service_contract_ok
        and config_flow_execute_ok
        and hidden_ok
        and journal_ok
    )
    result = {
        "status": "ok" if ok else "problem",
        "version": app.version,
        "contract_version": API_CONTRACT_VERSION,
        "checks": checks,
    }
    if failures:
        result["failures"] = failures
    if not ok:
        raise HTTPException(status_code=503, detail=result)
    return result


# -----------------------------------------------------------------------------
# YAML CONFIG
# -----------------------------------------------------------------------------


def _invalidate_config_index_cache() -> None:
    global _CONFIG_INDEX_CACHE
    with _CONFIG_INDEX_CACHE_LOCK:
        _CONFIG_INDEX_CACHE = None


def _config_index(*, refresh: bool = False) -> tuple[list[dict[str, Any]], bool]:
    global _CONFIG_INDEX_CACHE
    now = time.monotonic()
    if CONFIG_INDEX_CACHE_TTL > 0 and not refresh:
        with _CONFIG_INDEX_CACHE_LOCK:
            cached = _CONFIG_INDEX_CACHE
            if cached and now - cached[0] < CONFIG_INDEX_CACHE_TTL:
                return copy.deepcopy(cached[1]), True

    entries, _failures = (_yaml_path_inventory() if refresh else
                          _batch_cached("config:yaml-path-inventory", _yaml_path_inventory))
    result = [{"path": relative, "size": size} for relative, _resolved, size in entries]
    result.sort(key=lambda x: x["path"])
    if CONFIG_INDEX_CACHE_TTL > 0:
        with _CONFIG_INDEX_CACHE_LOCK:
            _CONFIG_INDEX_CACHE = (now, copy.deepcopy(result))
    return result, False


@app.get("/config/files", dependencies=[Depends(authorize)])
def list_files(
    limit: int | None = Query(None, ge=1),
    refresh: bool = Query(False),
):
    result, cache_hit = _config_index(refresh=bool(refresh))
    effective_limit = limit if type(limit) is int else None
    # Keep the historical response shape for compatibility. Batch metadata
    # reports cache state separately where useful.
    return result[:effective_limit]


@app.get("/config/file", dependencies=[Depends(authorize)])
def read_file(path: str = Query(...)):
    file = safe_path(path)
    if not file.exists():
        raise HTTPException(404, "File not found")
    if file.stat().st_size > MAX_FILE_SIZE:
        raise HTTPException(413, "File too large")
    return {"path": path, "content": file.read_text(encoding="utf-8")}


@app.get("/config/search", dependencies=[Depends(authorize)])
def search_file(
    path: str = Query(...),
    q: str = Query(...),
    context: int = Query(20, ge=0),
    max_matches: int | None = Query(None, ge=1),
    cursor: str | None = Query(None),
):
    if type(max_matches) is not int or isinstance(cursor, str):
        item = {"type": "config_search", "path": path, "q": q,
                "context": context if type(context) is int else 20}
        if type(max_matches) is int:
            item["max_matches"] = max_matches
        if isinstance(cursor, str):
            item["cursor"] = cursor
        response = read_batch({"requests": [item]})
        result = response["results"][0]
        if result.get("ok") and not result.get("next_cursor") and not result.get("response_format") and not isinstance(cursor, str):
            return result["result"]
        return response
    file = safe_path(path)
    if not file.exists():
        raise HTTPException(404, "File not found")
    if file.stat().st_size > MAX_FILE_SIZE:
        raise HTTPException(413, "File too large")

    lines = file.read_text(encoding="utf-8").splitlines(keepends=True)
    needle = q.lower()
    matches = []
    total_matches = 0

    for i, line in enumerate(lines):
        if needle not in line.lower():
            continue
        total_matches += 1
        if type(max_matches) is int and len(matches) >= max_matches:
            # Keep counting, without building further costly context windows.
            continue
        start = max(0, i - context)
        end = min(len(lines), i + context + 1)
        matches.append(
            {
                "match_line": i + 1,
                "start_line": start + 1,
                "end_line": end,
                "content": "".join(lines[start:end]),
            }
        )

    return {
        "path": path, "query": q, "matches": matches,
        "total_count": total_matches,
        "available_count": len(matches),
        "source_cap_reached": total_matches > len(matches),
    }


def _normalize_automation_alias(value: str) -> str:
    """Normalize an automation alias for safe, tolerant lookup.

    Keeps words and numbers intact while treating common dash characters and
    repeated whitespace as separators. Exact IDs remain the preferred lookup.
    """
    value = unicodedata.normalize("NFKC", value).casefold().strip()
    value = re.sub(r"[\-\u2010\u2011\u2012\u2013\u2014\u2015]+", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value



from threading import Lock as _AutomationIndexLock

_AUTOMATION_INDEX_LOCK = _AutomationIndexLock()
_AUTOMATION_INDEX_CACHE = None


def _automation_file_signature(file):
    stat = file.stat()
    return (
        str(file),
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


def _automation_index(file):
    global _AUTOMATION_INDEX_CACHE

    with _AUTOMATION_INDEX_LOCK:
        for attempt in range(3):
            try:
                signature = _automation_file_signature(file)

                cached = _AUTOMATION_INDEX_CACHE
                if cached is not None and cached[0] == signature:
                    return cached[1]

                text = file.read_text(encoding="utf-8")
                lines = text.splitlines(keepends=True)

                starts = [
                    index
                    for index, line in enumerate(lines)
                    if line.startswith("- ") and ":" in line
                ]
                starts.append(len(lines))

                items = []

                for pos in range(len(starts) - 1):
                    start = starts[pos]
                    end = starts[pos + 1]
                    block = "".join(lines[start:end])

                    try:
                        parsed = yaml.safe_load(block)
                    except yaml.YAMLError:
                        continue

                    if not isinstance(parsed, list) or len(parsed) != 1:
                        continue

                    automation = parsed[0]
                    if not isinstance(automation, dict):
                        continue

                    items.append({
                        "id": str(automation.get("id", "")),
                        "alias": str(automation.get("alias", "")),
                        "start_line": start + 1,
                        "end_line": end,
                        "content": block,
                    })

                # Never cache an index built during a concurrent file change.
                if _automation_file_signature(file) != signature:
                    continue

                _AUTOMATION_INDEX_CACHE = (signature, tuple(items))
                return _AUTOMATION_INDEX_CACHE[1]

            except FileNotFoundError:
                _AUTOMATION_INDEX_CACHE = None
                raise HTTPException(404, "automations.yaml not found")

        raise HTTPException(
            409, "automations.yaml changed during indexing; retry read"
        )


@app.get("/config/automation", dependencies=[Depends(authorize)])
def get_automation(alias: str | None = Query(None), id: str | None = Query(None)):
    if not alias and not id:
        raise HTTPException(400, "Provide alias and/or id")

    file = safe_path("automations.yaml")
    items = _automation_index(file)

    normalized_alias = (
        _normalize_automation_alias(alias) if alias else None
    )

    matches = []

    for automation in items:
        if id and automation["id"] != id:
            continue

        if alias:
            exact_match = (
                automation["alias"].casefold() == alias.casefold()
            )
            normalized_match = (
                _normalize_automation_alias(automation["alias"])
                == normalized_alias
            )
            if not exact_match and not normalized_match:
                continue

        matches.append(automation)

    if not matches:
        raise HTTPException(404, "Automation not found")

    if len(matches) > 1:
        raise HTTPException(
            409,
            {
                "message": "Multiple automations matched",
                "matches": [
                    {
                        "id": item["id"],
                        "alias": item["alias"],
                        "start_line": item["start_line"],
                    }
                    for item in matches
                ],
            },
        )

    # Do not expose mutable cached dictionaries.
    return dict(matches[0])


def _atomic_yaml_replace(path: Path, expected: str, desired: str) -> None:
    """Publish a whole file or nothing. Cooperating API writers hold YAML_WRITE_LOCK."""
    if len(desired.encode("utf-8")) > MAX_FILE_SIZE:
        raise HTTPException(413, "YAML file exceeds write size limit")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_SIZE:
        raise HTTPException(409, "Not a supported regular YAML file")
    if path.read_text(encoding="utf-8") != expected:
        raise HTTPException(409, "YAML changed since it was read")
    fd, temp_name = tempfile.mkstemp(prefix=".ha-gpt-write-", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            # Write and chmod while we still own the temporary inode. Changing
            # ownership last avoids CAP_FOWNER; confirm metadata before publish.
            handle.write(desired.encode("utf-8"))
            handle.flush()
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            current = os.fstat(handle.fileno())
            if (current.st_uid, current.st_gid) != (info.st_uid, info.st_gid):
                os.fchown(handle.fileno(), info.st_uid, info.st_gid)
            prepared = os.fstat(handle.fileno())
            if (prepared.st_uid, prepared.st_gid, stat.S_IMODE(prepared.st_mode)) != (
                    info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)):
                raise HTTPException(409, "Cannot preserve YAML ownership and permissions safely")
            os.fsync(handle.fileno())
        latest = path.stat()
        if ((latest.st_dev, latest.st_ino, latest.st_size, latest.st_mtime_ns, latest.st_ctime_ns) !=
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                or path.read_text(encoding="utf-8") != expected):
            raise HTTPException(409, "YAML changed during write preparation")
        os.replace(temp, path)
        _invalidate_config_index_cache()
        # Replacement is already committed; a directory fsync failure is reported
        # as uncertain, never as a successful durable write.
        dirfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        temp.unlink(missing_ok=True)


def _yaml_protected_blocks(text: str, *, allow_blueprint_inputs: bool = False) -> Counter:
    """Conservative structural gate, not a sandbox for arbitrary HA integrations."""
    from yaml.nodes import MappingNode, SequenceNode, ScalarNode
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise HTTPException(422, "Cannot safely parse YAML") from exc
    if root is None:
        return Counter()
    if not isinstance(root, (MappingNode, SequenceNode)):
        raise HTTPException(422, "Expected a YAML mapping or sequence")
    protected = Counter()
    visits = 0
    forbidden_keys = {"shell_command", "python_script", "rest_command", "command_line",
                      "pyscript", "hassio", "supervisor"}
    core_tags = {"map", "seq", "str", "int", "float", "bool", "null", "timestamp", "binary"}

    def risky(node, ancestors=(), depth=0, path=()):
        nonlocal visits
        visits += 1
        if visits > 100000 or depth > 80 or id(node) in ancestors:
            raise HTTPException(422, "YAML aliases or nesting exceed safe analysis limits")
        ancestors = (*ancestors, id(node))
        if node.tag == "!secret" and isinstance(node, ScalarNode):
            return False
        if allow_blueprint_inputs and node.tag == "!input" and isinstance(node,ScalarNode) and re.fullmatch(r"[A-Za-z0-9_]+",node.value):
            return False
        result = node.tag not in {"tag:yaml.org,2002:" + t for t in core_tags}
        if isinstance(node, MappingNode):
            keys = set()
            for k, v in node.value:
                if not isinstance(k, ScalarNode):
                    raise HTTPException(422, "Complex YAML keys are not supported")
                name = k.value.casefold()
                if name in keys:
                    raise HTTPException(422, "Duplicate YAML keys are not supported")
                keys.add(name)
                if name in forbidden_keys or name == "<<":
                    result = True
                if name in {"service", "service_template", "action", "action_template"} and isinstance(v, ScalarNode):
                    service = v.value.strip()
                    # HA event triggers and notification action buttons carry
                    # literal identifiers, not executable service names.
                    # Restrict the exception to those payload positions and
                    # simple IDs; templates and dotted service names still
                    # pass through the existing protected-action gate.
                    literal_action = (name == "action"
                        and (path[-1:] == ("event_data",)
                             or path[-3:] == ("data", "actions", None))
                        and re.fullmatch(r"[A-Za-z0-9_:-]+", service))
                    if not literal_action and (
                            not re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*", service)
                            or _dangerous_service(*service.split(".", 1))):
                        result = True
                # Always visit every child, even if a parent is already risky.
                child_key = risky(k, ancestors, depth + 1, path)
                child_value = risky(v, ancestors, depth + 1, (*path, name))
                result = result or child_key or child_value
        elif isinstance(node, SequenceNode):
            for child in node.value:
                child_risky = risky(child, ancestors, depth + 1, (*path, None))
                result = result or child_risky
        return result

    if isinstance(root, MappingNode):
        # Protect the entire named script/template, including the key and its triggers.
        # Check duplicate top-level keys without traversing each subtree twice.
        keys = set()
        for k, v in root.value:
            if not isinstance(k, ScalarNode) or k.value.casefold() in keys:
                raise HTTPException(422, "Complex or duplicate top-level YAML key")
            keys.add(k.value.casefold())
            block = MappingNode(root.tag, [(k, v)])
            if risky(block):
                protected[yaml.serialize(block)] += 1
    else:
        if root.tag != "tag:yaml.org,2002:seq":
            raise HTTPException(403, "Unsupported YAML root tag")
        for block in root.value:
            if risky(block):
                protected[yaml.serialize(block)] += 1
    return protected


def _writable_yaml_policy() -> dict[str, str]:
    """Explicit, private local opt-in for additional automation YAML files.

    Never accept paths or section permissions from a remote request. Default
    files retain their existing contract, even without a policy file.
    """
    result = {name: "legacy" for name in YAML_WRITABLE_FILES}
    policy = BACKUP_ROOT.parent / "yaml-writes.json"
    try:
        info = policy.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 1024 * 1024:
            return result
        rules = json.loads(policy.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return result
    if not isinstance(rules, dict):
        return result
    for name, kind in rules.items():
        if not isinstance(name, str) or not isinstance(kind, str) or kind not in {"automation", "script", "scene", "template", "package"}:
            continue
        relative = Path(name)
        if (relative.is_absolute() or relative.as_posix() != name or ".." in relative.parts
                or name in result or relative.name.casefold() in {"configuration.yaml", "configuration.yml", "secrets.yaml", "secrets.yml"}
                or set(relative.parts) & (BLOCKED_PARTS | {"custom_components"})):
            continue
        try:
            target = safe_path(name)
            if target != CONFIG_ROOT / relative or not target.is_file():
                continue
        except (HTTPException, OSError):
            continue
        result[name] = kind
    return result


def _package_protected_sections(text: str) -> dict[str, str]:
    """Compare all non-automation package sections structurally, including aliases."""
    from yaml.nodes import MappingNode, ScalarNode
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise HTTPException(422, "Cannot safely parse YAML package") from exc
    if root is None:
        return {}
    if not isinstance(root, MappingNode) or root.tag != "tag:yaml.org,2002:map":
        raise HTTPException(422, "YAML package must be a mapping")
    protected = {}
    seen = set()
    for key, value in root.value:
        if not isinstance(key, ScalarNode) or key.tag != "tag:yaml.org,2002:str" or key.value.casefold() in seen:
            raise HTTPException(422, "Complex or duplicate package section")
        seen.add(key.value.casefold())
        # HA permits multiple instances of a domain using a space suffix.
        if not re.fullmatch(r"(?:automation|script|scene|template)(?: [a-zA-Z0-9_ -]+)?", key.value):
            protected[key.value] = yaml.serialize(MappingNode(root.tag, [(key, value)]))
    return protected


def _validate_yaml_patch(file: Path, original: str, changed: str) -> None:
    kind = _writable_yaml_policy().get(file.relative_to(CONFIG_ROOT).as_posix())
    if kind is None:
        raise HTTPException(403, "System YAML must be edited locally; additional automation YAML requires local policy")
    if len(changed.encode("utf-8")) > MAX_FILE_SIZE:
        raise HTTPException(413, "YAML file exceeds write size limit")
    if _yaml_protected_blocks(changed) != _yaml_protected_blocks(original):
        raise HTTPException(403, "Changes to protected YAML actions, dynamic services or includes require local administration")
    if kind == "package":
        if _package_protected_sections(original) != _package_protected_sections(changed):
            raise HTTPException(403, "Changes outside automation, script, scene and template package sections require local administration")
    elif kind != "legacy":
        expected = "map" if kind == "script" else "seq"
        for text in (original, changed):
            root = yaml.compose(text, Loader=yaml.SafeLoader)
            if root is not None and root.tag != "tag:yaml.org,2002:" + expected:
                raise HTTPException(422, "YAML root does not match local file policy")


@app.post("/config/patch", dependencies=[Depends(authorize)])
def patch_file(request: PatchRequest):
    with YAML_WRITE_LOCK:
        return _patch_file_locked(request)


def _prepare_yaml_patch(request: PatchRequest):
    """Read/validate the current patch candidate without mutating HA or disk."""
    file = safe_path(request.path)
    if not file.exists():
        raise HTTPException(404, "File not found")
    if not request.old_text:
        raise HTTPException(400, "old_text may not be empty")
    info = file.stat()
    if not stat.S_ISREG(info.st_mode):
        raise HTTPException(403, "Only regular YAML files can be patched")
    if info.st_size > MAX_FILE_SIZE:
        raise HTTPException(413, "YAML file exceeds write size limit")
    original = file.read_text(encoding="utf-8")
    matches = original.count(request.old_text)
    if matches == 0:
        raise HTTPException(409, "old_text was not found. Read the current file first.")
    if matches > 1:
        raise HTTPException(409, f"old_text occurs {matches} times. Provide a more specific block.")
    changed = original.replace(request.old_text, request.new_text, 1)
    _validate_yaml_patch(file, original, changed)
    return file, original, changed


def _patch_file_locked(request: PatchRequest):
    target = request.path
    try:
        file, original, changed = _prepare_yaml_patch(request)
    except HTTPException as exc:
        audit_event("yaml_patch", target, "blocked" if exc.status_code == 403 else "failed", error=exc)
        raise
    backup = backup_file(file)
    _atomic_yaml_replace(file, original, changed)
    diff = _WITHHELD_DIFF if (_SENSITIVE_TEXT_RE.search(original) or _SENSITIVE_TEXT_RE.search(changed)) else _diff_text(
        request.old_text,
        request.new_text,
        f"{request.path}:before",
        f"{request.path}:after",
    )

    def rollback_yaml():
        try:
            _atomic_yaml_replace(file, changed, original)
        except Exception as exc:
            failure = HTTPException(502, {"code": "yaml_rollback_unconfirmed",
                "message": "YAML validation failed and automatic rollback was not confirmed. Inspect local file and backup; no blind overwrite.",
                "backup": str(backup.relative_to(BACKUP_ROOT))})
            audit_event("yaml_patch", target, "partial", {"rollback": "unconfirmed"}, error=failure)
            raise failure from exc

    try:
        validation = check_config()
    except Exception as exc:
        rollback_yaml()
        audit = audit_event(
            "yaml_patch",
            target,
            "failed",
            {
                "backup": str(backup.relative_to(BACKUP_ROOT)),
                "old_hash": text_hash(original),
                "attempted_hash": text_hash(changed),
                "reload": request.reload,
                "rollback": "completed",
            },
            error=exc,
            diff=diff,
        )
        raise

    if validation.get("result") != "valid":
        rollback_yaml()
        exc = HTTPException(
            422,
            {
                "message": "Configuration invalid. Automatic rollback completed.",
                "validation": validation,
            },
        )
        audit_event(
            "yaml_patch",
            target,
            "failed",
            {
                "backup": str(backup.relative_to(BACKUP_ROOT)),
                "old_hash": text_hash(original),
                "attempted_hash": text_hash(changed),
                "reload": request.reload,
                "validation": validation,
                "rollback": "completed",
            },
            error=exc,
            diff=diff,
        )
        raise exc

    if file.read_text(encoding="utf-8") != changed:
        failure = HTTPException(409, "YAML changed externally after validation; reload skipped")
        audit_event("yaml_patch", target, "partial", {"backup": str(backup.relative_to(BACKUP_ROOT))}, error=failure)
        raise failure

    reload_result = None
    try:
        if request.reload == "automations":
            reload_result = ha_request("POST", "/api/services/automation/reload", {})
        elif request.reload == "all":
            reload_result = ha_request("POST", "/api/services/homeassistant/reload_all", {})
    except Exception as exc:
        # The YAML is valid and remains written; only the requested reload failed.
        audit_event(
            "yaml_patch",
            target,
            "partial",
            {
                "backup": str(backup.relative_to(BACKUP_ROOT)),
                "old_hash": text_hash(original),
                "new_hash": text_hash(changed),
                "validation": validation,
                "reload": request.reload,
                "reload_status": "failed",
            },
            error=exc,
            diff=diff,
        )
        raise

    audit = audit_event(
        "yaml_patch",
        target,
        "success",
        {
            "backup": str(backup.relative_to(BACKUP_ROOT)),
            "old_hash": text_hash(original),
            "new_hash": text_hash(changed),
            "validation": validation,
            "reload": request.reload,
        },
        diff=diff,
    )

    return {
        "status": "changed",
        "path": request.path,
        "backup": str(backup.relative_to(BACKUP_ROOT)),
        "validation": validation,
        "reload": request.reload,
        "reload_result": reload_result,
        "audit_event_id": audit["event_id"],
    }


# -----------------------------------------------------------------------------
# HOME ASSISTANT CORE / STATES
# -----------------------------------------------------------------------------


def _release_status_snapshot():
    """Only locally observed release metadata; never read provider credentials."""
    path = BACKUP_ROOT.parent / "forge-release-status.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"status": "not_checked"}
    except OSError:
        return {"status": "unavailable"}
    try:
        import stat
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 4096:
                raise ValueError
            row = json.loads(stream.read(4097))
        if (not isinstance(row, dict) or set(row) != {"latest_version", "assets_ready", "checked_at"} or
                not isinstance(row["latest_version"], str) or not re.fullmatch(r"4\.\d+\.\d+", row["latest_version"]) or
                type(row["assets_ready"]) is not bool or not isinstance(row["checked_at"], str)):
            raise ValueError
        checked = datetime.fromisoformat(row["checked_at"])
        if checked.utcoffset() is None or checked > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError
        stale = datetime.now(timezone.utc) - checked > timedelta(days=1)
        return {"status": "last_local_check", **row, "stale": stale,
                "update_available": row["assets_ready"] and tuple(map(int,row["latest_version"].split("."))) >
                    tuple(map(int, APP_VERSION.split("."))) if re.fullmatch(r"4\.\d+\.\d+", APP_VERSION) else None}
    except (OSError, ValueError, TypeError, RecursionError):
        return {"status": "invalid_snapshot"}


@app.get("/ha/capabilities", dependencies=[Depends(authorize)])
def api_capabilities():
    """Compact stable contract; runtime discovery supplies changing details."""
    if __package__:
        from .matter_hub import descriptor as matter_hub_descriptor
    else:
        from matter_hub import descriptor as matter_hub_descriptor
    if __package__:
        from .z2m_logs import configured_log_root
    else:
        from z2m_logs import configured_log_root
    if __package__:
        from .nodered import settings as nodered_settings
    else:
        from nodered import settings as nodered_settings
    profile = instance_settings.get("FORGE_DEPLOYMENT_KIND", "")
    profile = profile if profile in ("docker", "haos_app", "native") else "unknown"
    try:
        nr_configured = (BACKUP_ROOT.parent / "nodered.json").is_file()
        nr = nodered_settings(BACKUP_ROOT) if nr_configured else {}
        nr_metadata = {"status": "configured" if nr else "not_configured", "write_enabled": nr.get("allow_write") is True}
    except HTTPException:
        nr_metadata = {"status": "invalid_configuration", "write_enabled": False}
    try:
        log_root = configured_log_root(CONFIG_ROOT)
        log_metadata = {"status": "directory_available" if log_root.is_dir() and not log_root.is_symlink() else "source_unavailable",
                        "source": "ha_config" if instance_settings.get("Z2M_HA_CONFIG_LOGS") == "1" else "dedicated_log_mount"}
    except (HTTPException, OSError):
        log_metadata = {"status": "unsafe_or_unavailable", "source": "not_verified"}
    return {
        "api_version": APP_VERSION,
        "contract_version": API_CONTRACT_VERSION,
        "revision": 4,
        "policy": "default_allow_with_deny_rules",
        "features": {
            "states": True,
            "registries": True,
            "services": True,
            "templates": True,
            "history": True,
            "logs": True,
            "traces": True,
            "dashboards": True,
            "helpers": True,
            "config_flows": True,
            "config_options_flows": True,
            "integrations": True,
            "integration_batch_reads": True,
            "critical_integration_plans": True,
            "repairs": True,
            "entity_migration": True,
            "turbo": True,
        },
        "read_types": list(BATCH_READ_TYPES),
        "registry_kinds": ["entity", "device", "area", "category", "label", "floor"],
        "nodered": {"optional": True, "path": "/ha/nodered", "local_setup": "HA MCP Forge → Settings → Optional connections" if profile == "native" else "ha-gpt nodered-setup"},
        "matter_hub": {"optional": True, "read_only": True, "domain": "matter_hub", "command": "@matter_hub_status"},
        "deployment": {"backend_profile": profile, "native_integration_is_client": profile != "native",
                        "native_standalone": profile == "native",
                        "supervisor_app_discovery": {"type": "integration", "domain": "external_services", "command": "@supervisor_apps"},
                        "release_status": _release_status_snapshot(),
                        "runtime_acceptance_verified": False,
                        "external_services": {"nodered": nr_metadata,
                                              "matter_hub": matter_hub_descriptor(),
                                              "zigbee2mqtt": {**log_metadata, "installation_verified": False}},
                        "metadata_is_not_reachability_test": True},
        "routing": {
            "custom_integrations": "/ha/integrations",
            "integration_actions": "/ha/integrations/action",
            "integration_reads_in_batch": {"type": "integration"},
            "critical_integration_plans": {"tool": "ha_integration", "prepare": "@critical_prepare", "execute": "@critical_execute",
                "domains": ["hacs", "marketplace", "lovelace", "nodered", "homeassistant"], "expires_seconds": _CRITICAL_TTL,
                "single_use": True, "separate_user_confirmation": True, "batch_supported": False,
                "marketplace_install_warning_confirmation": "confirm_marketplace_warning",
                "nodered_code_confirmation": "confirm_nodered_code", "nodered_local_policy": "HA MCP Forge → Settings → Optional connections" if profile == "native" else "ha-gpt nodered-package-policy enable"},
            "hidden_internal_integrations": sorted(_INTERNAL_INTEGRATION_DOMAINS),
            "rule": "Native component/config-entry inventory plus all custom manifests; source command discovery is incomplete. Native read commands and local exact read grants use the same integration API.",
        },
        "discovery": {
            "integrations": {
                "method": "GET",
                "path": "/ha/integrations",
                "filters": ["domain", "refresh", "full", "mode", "q"],
                "function_search": {"type": "integrations", "mode": "functions", "q": "<search terms>"},
                "cache_ttl_seconds": INTEGRATIONS_CACHE_TTL,
            },
            "services": {
                "method": "GET",
                "path": "/ha/services",
                "filters": ["domain", "q"],
            },
            "config_flows": {
                "method": "POST",
                "path": "/ha/config-flow",
                "operations": ["capabilities", "list", "execute", "start", "get", "submit", "abort", "enable", "disable", "delete"],
                "flow_kinds": ["create", "reconfigure", "options", "auto"],
            },
            "helper_config": {"method": "POST", "path": "/ha/helper-config"},
            "system_config": {"method": "POST", "path": "/ha/system-config",
                              "components": ["energy", "recorder"],
                              "energy_read": {"component": "energy", "operation": "get"},
                              "energy_batch_read": {"type": "energy"}},
            "repairs": {"method": "POST", "path": "/ha/repairs"},
        },
        "turbo": {
            "batch_first": True,
            "batch_max_items": None,
            "batch_request_max_bytes": 4 * 1024 * 1024,
            "batch_response_max_bytes": BATCH_MAX_BYTES,
            "write_batch": True,
            "entity_migration_batch": True,
            "batch_max_concurrency": 12,
            "batch_upstream_timeout_seconds": BATCH_UPSTREAM_TIMEOUT,
            "http_keepalive": True,
            "ws_pool_size": HA_WS_POOL_SIZE,
            "request_local_deduplication": True,
            "integration_discovery_cache_seconds": INTEGRATIONS_CACHE_TTL,
            "integration_source_cache_validation": "file_metadata_per_use",
            "config_index_cache_seconds": CONFIG_INDEX_CACHE_TTL,
            "config_entry_cache_seconds": CONFIG_ENTRY_CACHE_TTL,
        },
        "restrictions": {
            "blocked_service_domains": sorted(BLOCKED_SERVICE_DOMAINS),
            "blocked_service_pairs": [
                f"{domain}.{service}"
                for domain, service in sorted(BLOCKED_SERVICE_PAIRS)
                if (domain, service) != ("update", "install")
            ],
            "guarded_service_pairs": {"update.install": "explicit hardware firmware entities only; runtime registry/version check; direct service route only"},
            "blocked_service_names": sorted(BLOCKED_SERVICE_NAMES),
            "blocked_update_target_patterns": ["*omv*"],
            "writable_yaml_files": sorted(_writable_yaml_policy()),
            "writable_yaml_file_kinds": _writable_yaml_policy(),
            "protected_yaml_actions": "unchanged blocks only; local administration required for changes",
            "hacs_repository_administration": "confirmed_critical_plan",
        },
        "guidance": {
            "discovery_required_before_every_action": False,
            "batch_independent_reads": True,
            "integration_discovery_only_when_unknown": True,
            "use_discovery_when": [
                "capability is unknown",
                "integration command is unknown",
                "previous call indicates unsupported operation",
            ],
            "batch_future_parameters": "Known fields may be flat; params object remains a forward-compatible fallback",
            "prefer_filtered_queries": True,
        },
    }


@app.get("/ha/info", dependencies=[Depends(authorize)])
def ha_info(
    mode: Literal["info", "services", "todo"] = Query("info"),
    domain: str | None = Query(None),
    q: str | None = Query(None),
    entity_id: str | None = Query(None),
    status: Literal["all", "needs_action", "completed"] = Query("all"),
    limit: int | None = Query(None, ge=1),
):
    if mode == "services":
        services = ha_request("GET", "/api/services")
        if domain:
            services = [item for item in services if item.get("domain") == domain]
        if q:
            needle = q.casefold()
            services = [
                item
                for item in services
                if needle in json.dumps(item, ensure_ascii=False).casefold()
            ]
        return {"mode": "services", "services": services}

    if mode == "todo":
        if not entity_id:
            raise HTTPException(422, "entity_id is required for mode=todo")
        entity_id = entity_id.strip()
        if not entity_id.startswith("todo."):
            raise HTTPException(422, "mode=todo only accepts todo.* entity IDs")

        # Verify that the target is a real current ToDo entity before invoking
        # the one hard-coded read-only service. This endpoint is intentionally
        # not a generic service passthrough.
        ha_request("GET", f"/api/states/{entity_id}")

        command: dict[str, Any] = {
            "type": "call_service",
            "domain": "todo",
            "service": "get_items",
            "target": {"entity_id": entity_id},
            "return_response": True,
        }
        if status != "all":
            command["service_data"] = {"status": [status]}

        result = ha_ws_command(command)

        # Internal callers invoke this FastAPI endpoint function directly.
        # In that case an omitted Query default is not resolved by FastAPI.
        effective_limit = limit if type(limit) is int else None

        total_count = None
        returned_count = None
        if isinstance(result, dict):
            response = result.get("response")
            if isinstance(response, dict):
                entity_response = response.get(entity_id)
                if isinstance(entity_response, dict):
                    items = entity_response.get("items")
                    if isinstance(items, list):
                        total_count = len(items)
                        entity_response["items"] = items[:effective_limit]
                        returned_count = len(entity_response["items"])

        return {
            "mode": "todo",
            "entity_id": entity_id,
            "status": status,
            "limit": effective_limit,
            "returned_count": returned_count,
            "total_count": total_count,
            "truncated": (
                total_count is not None
                and returned_count is not None
                and returned_count < total_count
            ),
            "service_response": result,
        }

    return {"mode": "info", "info": ha_request("GET", "/api/config")}


@app.post("/ha/check-config", dependencies=[Depends(authorize)])
def api_check_config():
    return check_config()


@app.post("/ha/reload-automations", dependencies=[Depends(authorize)])
def reload_automations():
    try:
        result = ha_request("POST", "/api/services/automation/reload", {})
        audit = audit_event("automation_reload", "automation", "success")
        return {"result": result, "audit_event_id": audit["event_id"]}
    except Exception as exc:
        audit_event("automation_reload", "automation", "failed", error=exc)
        raise


@app.get("/ha/state/{entity_id}", dependencies=[Depends(authorize)])
def get_state(entity_id: str):
    return ha_request("GET", f"/api/states/{entity_id}")


@app.get("/ha/search-states", dependencies=[Depends(authorize)])
def search_states(q: str, limit: int | None = Query(None, ge=1)):
    states = ha_request("GET", "/api/states")
    q_lower = q.lower()
    matches = []

    for state in states:
        entity_id = state.get("entity_id", "")
        attributes = state.get("attributes", {})
        friendly_name = attributes.get("friendly_name", "")
        if q_lower in entity_id.lower() or q_lower in str(friendly_name).lower():
            matches.append(
                {
                    "entity_id": entity_id,
                    "state": state.get("state"),
                    "friendly_name": friendly_name,
                    "attributes": attributes,
                }
            )
        if type(limit) is int and len(matches) >= limit:
            break
    return matches


def fuzzy_state_suggestions(q: str):
    """Opt-in entity name suggestions; never substitute a write target."""
    import unicodedata
    from difflib import SequenceMatcher
    def normalize(value):
        value=unicodedata.normalize("NFKD",str(value).casefold())
        return " ".join(re.findall(r"[a-z0-9]+","".join(c for c in value if not unicodedata.combining(c))))
    query=normalize(q)
    if len(query.replace(" ",""))<3 or len(query)>128:
        raise HTTPException(422,"Fuzzy search requires 3-128 normalized characters")
    states=ha_request("GET","/api/states")
    if not isinstance(states,list):raise HTTPException(502,"Home Assistant state inventory unavailable")
    def grams(text):return {text[i:i+2] for i in range(len(text)-1)}
    qgrams=grams(query);query_tokens=query.split();candidates=[]
    for state in states:
        if not isinstance(state,dict):continue
        eid=state.get("entity_id");attrs=state.get("attributes") or {}
        if not isinstance(eid,str) or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",eid) or not isinstance(attrs,dict):continue
        name=attrs.get("friendly_name") or eid
        labels=(normalize(eid.split(".",1)[-1])[:256],normalize(name)[:256])
        exact=any(query in label for label in labels)
        rough=max((len(qgrams&grams(label))/max(1,len(qgrams)) for label in labels),default=0)
        if exact or rough>=.2:candidates.append((exact,rough,eid,name,labels,state))
    # Cheap overlap prefilter keeps expensive similarity work bounded on Green.
    candidates.sort(key=lambda t:(not t[0],-t[1],t[2]))
    result=[]
    for exact,_,eid,name,labels,state in candidates[:80]:
        score=1.0 if exact else max(max(SequenceMatcher(None,query,t,autojunk=False).ratio(),
            sum(max((SequenceMatcher(None,word,part,autojunk=False).ratio() for part in t.split()),default=0) for word in query_tokens)/len(query_tokens)) for t in labels if t)
        if score>=.65:
            result.append({"entity_id":eid,"state":state.get("state"),"friendly_name":name,
                "match_type":"normalized_match" if exact else "suggestion","similarity":round(score*100)})
    result.sort(key=lambda r:(-r["similarity"],r["entity_id"]))
    return result[:12]


# -----------------------------------------------------------------------------
# ENTITY / DEVICE / AREA REGISTRIES
# -----------------------------------------------------------------------------


# Cache only full list snapshots. HA does not support server-side pagination for
# config/entity_registry/list; avoid repeating the expensive full-WS transfer for
# adjacent GPT reads. Never cache entry/get or post-update verification.
_ENTITY_REGISTRY_LIST_LOCK = threading.Lock()
_ENTITY_REGISTRY_LIST_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_ENTITY_REGISTRY_LIST_COUNTERS = {"hits": 0, "misses": 0, "invalidations": 0}


def _invalidate_entity_registry_list_cache() -> None:
    global _ENTITY_REGISTRY_LIST_CACHE
    with _ENTITY_REGISTRY_LIST_LOCK:
        _ENTITY_REGISTRY_LIST_CACHE = None
        _ENTITY_REGISTRY_LIST_COUNTERS["invalidations"] += 1


def _entity_registry_list_snapshot() -> list[dict[str, Any]]:
    global _ENTITY_REGISTRY_LIST_CACHE
    if ENTITY_REGISTRY_CACHE_TTL <= 0:
        result = ha_ws_command({"type": "config/entity_registry/list"})
        if not isinstance(result, list):
            raise HTTPException(502, "Invalid Home Assistant entity registry response")
        with _ENTITY_REGISTRY_LIST_LOCK:
            _ENTITY_REGISTRY_LIST_COUNTERS["misses"] += 1
        return result
    with _ENTITY_REGISTRY_LIST_LOCK:
        now = time.monotonic()
        if _ENTITY_REGISTRY_LIST_CACHE and now < _ENTITY_REGISTRY_LIST_CACHE[0]:
            _ENTITY_REGISTRY_LIST_COUNTERS["hits"] += 1
            return _ENTITY_REGISTRY_LIST_CACHE[1]
        # Single-flight on a cold read; there is no cached stale fallback on error.
        result = ha_ws_command({"type": "config/entity_registry/list"}) or []
        if not isinstance(result, list):
            raise HTTPException(502, "Invalid Home Assistant entity registry response")
        _ENTITY_REGISTRY_LIST_CACHE = (time.monotonic() + ENTITY_REGISTRY_CACHE_TTL, result)
        _ENTITY_REGISTRY_LIST_COUNTERS["misses"] += 1
        return result


@app.get("/ha/entity-registry", dependencies=[Depends(authorize)])
def list_entity_registry(
    mode: Literal["entities", "entry", "categories"] = Query("entities"),
    q: str | None = Query(None),
    limit: int | None = Query(None, ge=1),
    entity_id: str | None = Query(None),
    scope: str = Query("helpers"),
):
    if mode == "categories":
        # Categories are read through HA's registry API; no .storage access.
        categories = ha_ws_command(
            {"type": "config/category_registry/list", "scope": scope}
        ) or []
        if q:
            needle = q.casefold()
            categories = [
                item
                for item in categories
                if needle in json.dumps(item, ensure_ascii=False).casefold()
            ]
        return {"mode": "categories", "scope": scope, "categories": categories[:limit if type(limit) is int else None]}

    if mode == "entry":
        if not entity_id:
            raise HTTPException(400, "entity_id is required for mode=entry")
        return ha_ws_command(
            {"type": "config/entity_registry/get", "entity_id": entity_id}
        )

    entries = _entity_registry_list_snapshot()
    if q:
        needle = q.casefold()
        entries = [
            item
            for item in entries
            if needle in json.dumps(item, ensure_ascii=False).casefold()
        ]
    return entries[:limit if type(limit) is int else None]


@app.get("/ha/entity-registry/{entity_id}", dependencies=[Depends(authorize)])
def get_entity_registry(entity_id: str):
    # Kept for backwards compatibility. The GPT schema can use mode=entry instead.
    return ha_ws_command(
        {"type": "config/entity_registry/get", "entity_id": entity_id}
    )


@app.post("/ha/entity-registry/update", dependencies=[Depends(authorize)])
def update_entity_registry(request: EntityRegistryUpdateRequest):
    data = request.model_dump(exclude_unset=True)
    _validate_mdi_icon(data.get("icon"))
    _require_list_not_null(data, "aliases")
    _require_list_not_null(data, "labels")
    if "categories" in data and data["categories"] is None:
        raise HTTPException(400, "categories=null is not valid; omit it or pass a mapping")
    if "new_entity_id" in data and data["new_entity_id"] is None:
        raise HTTPException(400, "new_entity_id=null is not valid; omit it if unchanged")

    # Validate each supplied scope via HA; preserve all unrelated scopes.
    requested_categories = data.get("categories")
    if requested_categories is not None:
        if not requested_categories or len(requested_categories) > 20:
            raise HTTPException(400, "Expected one or more category scopes")
        for scope, category_id in requested_categories.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", scope):
                raise HTTPException(400, "Invalid category scope")
            categories = ha_ws_command({"type": "config/category_registry/list", "scope": scope}) or []
            if category_id is not None and category_id not in {item.get("category_id") for item in categories}:
                raise HTTPException(400, "Unknown category_id in scope " + scope)

    target = request.entity_id
    before = None
    result = None
    try:
        before = ha_ws_command({"type": "config/entity_registry/get", "entity_id": target})
        before_entry = before.get("entity_entry", before) if isinstance(before, dict) else before
        if isinstance(before_entry,dict) and before_entry.get("platform")=="ha_mcp_forge":raise HTTPException(403,"HA MCP Forge settings are local administrator only")
        before_categories = dict((before_entry or {}).get("categories") or {})

        result = ha_ws_command({"type": "config/entity_registry/update", **data})
        result_entry = result.get("entity_entry", result) if isinstance(result, dict) else result
        effective_entity_id = data.get("new_entity_id") or target

        # Re-read from HA instead of trusting only the update response.
        after = ha_ws_command(
            {"type": "config/entity_registry/get", "entity_id": effective_entity_id}
        )
        after_entry = after.get("entity_entry", after) if isinstance(after, dict) else after

        # Generic registry writes must verify requested values. A successful HA
        # websocket acknowledgement does not prove that disabled_by was cleared.
        # This also catches silent failures for names, labels and area assignments.
        actual_fields = after_entry if isinstance(after_entry, dict) else {}
        for field_name in ("disabled_by", "hidden_by", "name", "area_id", "icon", "labels", "device_class"):
            if field_name not in data:
                continue
            expected_value = data[field_name]
            if field_name not in actual_fields:
                raise HTTPException(409, {"code": "entity_registry_verification_unavailable",
                                          "entity_id": effective_entity_id, "field": field_name})
            current_value = actual_fields[field_name]
            if field_name == "labels":
                correct = set(current_value or []) == set(expected_value or [])
            else:
                correct = current_value == expected_value
            if not correct:
                # Do not claim success if Home Assistant ignored the write.
                raise HTTPException(409, {
                    "code": "entity_registry_verification_failed",
                    "entity_id": effective_entity_id,
                    "field": field_name,
                    "requested": expected_value,
                    "actual": current_value,
                    "guidance": "Inspect HA registry ownership, then retry with the supported value.",
                })

        if requested_categories is not None:
            expected_categories = dict(before_categories)
            for scope, category_id in requested_categories.items():
                if category_id is None:
                    expected_categories.pop(scope, None)
                else:
                    expected_categories[scope] = category_id
            actual_categories = dict((after_entry or {}).get("categories") or {})
            if actual_categories != expected_categories:
                # Avoid overwriting concurrent edits. Return mismatch for inspection.
                raise HTTPException(409, "Entity category verification mismatch; inspect current registry")

        audit = audit_event(
            "entity_registry_update",
            target,
            "success",
            {
                "request": data,
                "before_hash": config_hash(before),
                "after_hash": config_hash(after),
            },
            diff=_json_diff(before, after, target),
        )
        if isinstance(result, dict):
            result = dict(result)
            result["verified_entity"] = after_entry
            result["verified"] = True
            result["audit_event_id"] = audit["event_id"]
        return result
    except Exception as exc:
        audit_event(
            "entity_registry_update",
            target,
            "failed",
            {"request": data, "before": before},
            error=exc,
        )
        raise


@app.get("/ha/devices", dependencies=[Depends(authorize)])
def list_devices(q: str | None = Query(None), limit: int | None = Query(None, ge=1)):
    devices = ha_ws_command({"type": "config/device_registry/list"}) or []
    if q:
        needle = q.casefold()
        devices = [
            item
            for item in devices
            if needle in json.dumps(item, ensure_ascii=False).casefold()
        ]
    return devices[:limit if type(limit) is int else None]


def _device_detail(params):
    allowed={"mode","device_id","entity_id","include","limit","section_offsets","full","summary_only","cursor"}
    if set(params)-allowed:raise HTTPException(422,"Unsupported device detail parameter")
    device_id=params.get("device_id");entity_id=params.get("entity_id")
    if bool(device_id)==bool(entity_id):raise HTTPException(422,"Specify one exact device_id or entity_id")
    entities=_entity_registry_list_snapshot()
    if entity_id:
        if not isinstance(entity_id,str) or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",entity_id):raise HTTPException(422,"Invalid entity_id")
        row=next((x for x in entities if isinstance(x,dict) and x.get("entity_id")==entity_id),None)
        device_id=row.get("device_id") if row else None
        if not device_id:raise HTTPException(404,"Entity has no device registry entry")
    if not isinstance(device_id,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}",device_id):raise HTTPException(422,"Invalid device_id")
    devices=ha_ws_command({"type":"config/device_registry/list"})
    if not isinstance(devices,list):raise HTTPException(502,"Device inventory unavailable")
    device=next((d for d in devices if isinstance(d,dict) and d.get("id")==device_id),None)
    if device is None:raise HTTPException(404,"Device not found")
    include=params.get("include",["entities","links"])
    if not isinstance(include,list) or any(not isinstance(x,str) or x not in {"entities","links","related","automation_options"} for x in include) or len(set(include))!=len(include):
        raise HTTPException(422,"Specify entities, links, related or automation_options")
    limit=_batch_int(params,"limit",40,1,1000)
    full=_batch_bool(params,"full",False)
    offsets=params.get("section_offsets",{})
    if not isinstance(offsets,dict) or len(offsets)>30 or any(not isinstance(k,str) or not re.fullmatch(r"(?:entities|links|trigger|condition|action|related\.[a-z_]{1,40})",k) or type(v) is not int or v<0 for k,v in offsets.items()):
        raise HTTPException(422,"Invalid exact device section offsets")
    fields=("id","name","name_by_user","manufacturer","model","model_id","hw_version","sw_version","area_id","via_device_id","config_entries","disabled_by","labels")
    result={"mode":"detail","device":_redact_sensitive(device) if full else {k:device[k] for k in fields if k in device},"sections":{},"warnings":[]}
    def compact(rows,keys,section):
        rows=[{k:_redact_sensitive(row[k]) for k in keys if k in row} for row in rows if isinstance(row,dict)]
        rows.sort(key=lambda row:json.dumps(row,sort_keys=True,default=str))
        start=offsets.get(section,0);selected=rows[start:start+limit]
        return {"count":len(rows),"returned":len(selected),"more":start+limit<len(rows),"next_offset":start+limit if start+limit<len(rows) else None,"items":selected}
    if "entities" in include:
        rows=[x for x in entities if isinstance(x,dict) and x.get("device_id")==device_id]
        rows.sort(key=lambda x:x.get("entity_id",""))
        result["sections"]["entities"]=compact(rows,("entity_id","name","original_name","platform","device_class","disabled_by","hidden_by","area_id","labels","entity_category"),"entities")
    if "links" in include:
        rows=[x for x in devices if isinstance(x,dict) and (x.get("via_device_id")==device_id or x.get("id")==device.get("via_device_id"))]
        result["sections"]["links"]=compact(rows,fields,"links")
    if "related" in include:
        try:
            related=ha_ws_command({"type":"search/related","item_type":"device","item_id":device_id,"include_disabled_entities":True},timeout=12)
            if not isinstance(related,dict):raise ValueError
            def related_page(k,v):
                v=sorted(v,key=lambda row:json.dumps(row,sort_keys=True,default=str))
                start=offsets.get("related."+k,0)
                return {"count":len(v),"more":start+limit<len(v),"next_offset":start+limit if start+limit<len(v) else None,"items":v[start:start+limit]}
            result["sections"]["related"]={k:related_page(k,v) for k,v in related.items() if isinstance(v,list)}
        except (HTTPException,OSError,ValueError,TypeError):
            result["warnings"].append("Native related-items search unavailable; no claim that dependencies are absent")
    if "automation_options" in include:
        for kind in ("trigger","condition","action"):
            try:
                rows=ha_ws_command({"type":"device_automation/"+kind+"/list","device_id":device_id},timeout=12)
                if not isinstance(rows,list):raise ValueError
                result["sections"][kind]=compact(rows,("device_id","domain","type","subtype","entity_id","metadata","platform"),kind)
            except (HTTPException,OSError,ValueError,TypeError):
                result["warnings"].append("Device "+kind+" options unavailable")
    return result


@app.post("/ha/device-registry/update", dependencies=[Depends(authorize)])
def update_device_registry(request: DeviceRegistryUpdateRequest):
    data = request.model_dump(exclude_unset=True)
    _require_list_not_null(data, "labels")
    target = request.device_id
    try:
        devices = ha_ws_command({"type": "config/device_registry/list"}) or []
        before = next((item for item in devices if item.get("id") == target), {})
        if any(isinstance(v,(list,tuple)) and v and v[0]=="ha_mcp_forge" for v in before.get("identifiers",[])):raise HTTPException(403,"HA MCP Forge settings are local administrator only")
        result = ha_ws_command({"type": "config/device_registry/update", **data})
        audit = audit_event(
            "device_registry_update",
            target,
            "success",
            {"request": data, "before_hash": config_hash(before), "after_hash": config_hash(result)},
            diff=_json_diff(before, result, target),
        )
        if isinstance(result, dict):
            result = dict(result)
            result["audit_event_id"] = audit["event_id"]
        return result
    except Exception as exc:
        audit_event("device_registry_update", target, "failed", {"request": data}, error=exc)
        raise


@app.get("/ha/areas", dependencies=[Depends(authorize)])
def list_areas(
    q: str | None = Query(None),
    limit: int | None = Query(None, ge=1),
):
    areas = ha_ws_command({"type": "config/area_registry/list"}) or []

    if not isinstance(areas, list):
        return areas

    effective_q = q.strip() if isinstance(q, str) and q.strip() else None
    effective_limit = limit if type(limit) is int else None

    if effective_q:
        needle = effective_q.casefold()
        areas = [
            item
            for item in areas
            if needle in json.dumps(item, ensure_ascii=False).casefold()
        ]

    return areas[:effective_limit]


@app.post("/ha/area-registry/update", dependencies=[Depends(authorize)])
def update_area_registry(request: AreaRegistryUpdateRequest):
    data = request.model_dump(exclude_unset=True)
    _validate_mdi_icon(data.get("icon"))
    _require_list_not_null(data, "aliases")
    _require_list_not_null(data, "labels")
    target = request.area_id
    try:
        areas = ha_ws_command({"type": "config/area_registry/list"}) or []
        before = next((item for item in areas if item.get("area_id") == target), {})
        result = ha_ws_command({"type": "config/area_registry/update", **data})
        audit = audit_event(
            "area_registry_update",
            target,
            "success",
            {"request": data, "before_hash": config_hash(before), "after_hash": config_hash(result)},
            diff=_json_diff(before, result, target),
        )
        if isinstance(result, dict):
            result = dict(result)
            result["audit_event_id"] = audit["event_id"]
        return result
    except Exception as exc:
        audit_event("area_registry_update", target, "failed", {"request": data}, error=exc)
        raise


# -----------------------------------------------------------------------------
# SERVICES / ACTIONS / TEMPLATES
# -----------------------------------------------------------------------------


@app.get("/ha/services", dependencies=[Depends(authorize)])
def list_services(domain: str | None = Query(None), q: str | None = Query(None)):
    services = ha_request("GET", "/api/services")
    if domain:
        services = [item for item in services if item.get("domain") == domain]
    if q:
        needle = q.casefold()
        services = [
            item
            for item in services
            if needle in json.dumps(item, ensure_ascii=False).casefold()
        ]
    return services


def _dangerous_service(domain: str, service: str) -> bool:
    return (domain in BLOCKED_SERVICE_DOMAINS
            or (domain, service) in BLOCKED_SERVICE_PAIRS
            or service in BLOCKED_SERVICE_NAMES)


_TODO_ADD_LOCK = threading.RLock()


def todo_snapshot(entity_id):
    """Fresh, complete snapshot with stable IDs; never use a summary or truncated list."""
    result = ha_ws_command({"type": "call_service", "domain": "todo", "service": "get_items",
                            "target": {"entity_id": entity_id}, "return_response": True})
    response = result.get("response") if isinstance(result, dict) else None
    entry = response.get(entity_id) if isinstance(response, dict) else None
    items = entry.get("items") if isinstance(entry, dict) else None
    if not isinstance(items, list) or any(not isinstance(i, dict) or not isinstance(i.get("uid"), str) or not i["uid"] for i in items):
        raise HTTPException(502, "ToDo snapshot unavailable or missing item identifiers")
    if len({i["uid"] for i in items}) != len(items):
        raise HTTPException(502, "ToDo snapshot contains duplicate identifiers")
    return items


def _verified_todo_add(command):
    target = command.get("target") or {}
    data = command.get("service_data") or {}
    entity = target.get("entity_id")
    if set(target) != {"entity_id"} or not isinstance(entity, str) or not re.fullmatch(r"todo\.[a-z0-9_]+", entity) or not isinstance(data.get("item"), str) or not data["item"].strip() or "entity_id" in data:
        # Do not pretend a multi-target or dynamic action has been verified.
        return ha_ws_command(command)
    with _TODO_ADD_LOCK:
        try:
            before = {i["uid"] for i in todo_snapshot(entity)}
        except Exception as exc:
            raise HTTPException(409, {"code": "todo_precheck_failed", "write_dispatched": False,
                                     "message": "ToDo could not be read before write; no item was added"}) from exc
        unknown = None
        try:
            result = ha_ws_command(command)
        except HTTPException as exc:
            if not isinstance(exc.detail, dict) or exc.detail.get("code") != "upstream_outcome_unknown":
                raise
            unknown = exc
            result = {}
        try:
            matches = [i for i in todo_snapshot(entity) if i["uid"] not in before
                       and i.get("summary") == data["item"]
                       and ("description" not in data or (i.get("description") or "") == (data["description"] or ""))
                       and ("due_date" not in data or i.get("due") == data["due_date"])
                       and ("due_datetime" not in data or i.get("due") == data["due_datetime"])]
        except Exception:
            matches = []
        if unknown is not None and len(matches) != 1:
            raise unknown
        verification = {"entity_id": entity, "status": "confirmed" if len(matches) == 1 else "not_confirmed"}
        if len(matches) == 1:
            verification["uid"] = matches[0]["uid"]
        return {**(result if isinstance(result, dict) else {"result": result}),
                "verified": len(matches) == 1, "todo_verification": verification,
                "recovered_after_disconnect": unknown is not None}


def _firmware_update_targets(request: ServiceCallRequest) -> list[str]:
    """Static validation only. No wildcard, broad target or competing selector."""
    target = request.target or {}
    data = request.service_data or {}
    if set(target) - {"entity_id"} or set(data) - {"entity_id", "version", "backup"}:
        raise HTTPException(403, "Firmware updates require explicit update entity IDs")
    if "entity_id" in target and "entity_id" in data:
        raise HTTPException(422, "Specify firmware targets only once")
    value = target.get("entity_id", data.get("entity_id"))
    ids = [value] if isinstance(value, str) else value
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(entity, str)
                   or not re.fullmatch(r"update\.[a-z0-9_]+", entity) for entity in ids)
            or len(set(ids)) != len(ids)):
        raise HTTPException(403, "Firmware updates require unique, explicit update entity IDs")
    if request.return_response:
        raise HTTPException(422, "Firmware update service has no response payload")
    if "version" in data and (not isinstance(data["version"], str) or not data["version"].strip()):
        raise HTTPException(422, "Firmware version must be a nonempty string")
    if "backup" in data and type(data["backup"]) is not bool:
        raise HTTPException(422, "Firmware backup flag must be boolean")
    return ids


def _firmware_update_plan(request: ServiceCallRequest) -> dict[str, str]:
    """Fail closed before dispatch unless every target is a real device firmware entity."""
    data = request.service_data or {}
    expected = {}
    critical_platforms = BLOCKED_SERVICE_DOMAINS | {"homeassistant", "homeassistant_os", "omv", "ha_gpt_runtime"}
    for entity in _firmware_update_targets(request):
        try:
            registry = get_entity_registry(entity)
            state = get_state(entity)
        except Exception as exc:
            raise HTTPException(409, f"{entity}: firmware identity/status could not be verified; no update dispatched") from exc
        attributes = state.get("attributes", {}) if isinstance(state, dict) else {}
        platform = registry.get("platform") if isinstance(registry, dict) else None
        if (not isinstance(registry, dict) or registry.get("entity_id") != entity
                or not registry.get("device_id") or registry.get("disabled_by")
                or not isinstance(platform, str) or not platform or platform in critical_platforms
                or registry.get("original_device_class") != "firmware"
                or not isinstance(attributes, dict) or attributes.get("device_class") != "firmware"
                or type(attributes.get("supported_features")) is not int
                or not attributes["supported_features"] & 1):
            raise HTTPException(403, f"{entity}: not a supported device firmware update; critical or unknown targets require local administration")
        latest = attributes.get("latest_version")
        installed = attributes.get("installed_version")
        if (state.get("state") != "on" or attributes.get("in_progress") is not False
                or not isinstance(latest, str) or not latest or not isinstance(installed, str)
                or installed == latest):
            raise HTTPException(409, f"{entity}: no confirmed pending firmware update or already in progress")
        if "version" in data and data["version"] != latest:
            raise HTTPException(409, f"{entity}: requested version does not match the currently offered firmware")
        expected[entity] = latest
    if __package__:
        from .risk_policy import APPROVED_FIRMWARE
    else:
        from risk_policy import APPROVED_FIRMWARE
    approved=APPROVED_FIRMWARE.get()
    if approved is not None and any(approved.get(entity)!=version for entity,version in expected.items()):
        raise HTTPException(409,"Firmware version changed since the approved preview; no update dispatched")
    return expected


def _firmware_update_result(expected: dict[str, str]) -> dict:
    results = []
    for entity, version in expected.items():
        try:
            state = get_state(entity)
            attributes = state.get("attributes", {})
            installed = attributes.get("installed_version")
            status = ("confirmed" if installed == version else
                      "in_progress" if attributes.get("in_progress") else "not_confirmed")
        except Exception:
            installed, status = None, "unavailable"
        results.append({"entity_id": entity, "expected_version": version, "installed_version": installed, "status": status})
    return {"verified": all(row["status"] == "confirmed" for row in results), "firmware_verification": results}


def _validate_service_policy(request: ServiceCallRequest):
    domain = request.domain.strip()
    service = request.service.strip()
    if not all(re.fullmatch(r"[a-z][a-z0-9_]*", part) for part in (domain, service)):
        raise HTTPException(422, "Invalid Home Assistant service name")

    target_entity_ids: list[str] = []
    for source in (request.target, request.service_data):
        if isinstance(source, dict):
            value = source.get("entity_id")
            if isinstance(value, str):
                target_entity_ids.append(value)
            elif isinstance(value, list):
                target_entity_ids.extend(str(item) for item in value)

    omv_update = (
        domain == "update"
        and any("omv" in entity_id.lower() for entity_id in target_entity_ids)
    )

    if (domain, service) == ("update", "install") and not omv_update:
        _firmware_update_targets(request)
        return domain, service

    if (
        _dangerous_service(domain, service)
        or omv_update
    ):
        raise HTTPException(
            403,
            f"Service {domain}.{service} is blocked by the API safety policy",
        )


    return domain, service


def _protect_native_forge_service(request,domain,service):
    inventory=getattr(app.state,"native_forge_entities",None)
    if inventory is None or domain not in {"switch","select","button","homeassistant","update","sensor"}:return False
    try:protected=inventory()
    except Exception:raise HTTPException(503,"Forge entity protection unavailable") from None
    targets={}
    for key in ("entity_id","device_id"):
        targets[key]=[]
        for source in (request.target,request.service_data):
            if not isinstance(source,dict):continue
            v=source.get(key)
            if isinstance(v,str):targets[key].append(v)
            elif isinstance(v,list):targets[key].extend(x for x in v if isinstance(x,str))
    if not set(targets["entity_id"]).intersection(protected["entities"]) and not set(targets["device_id"]).intersection(protected["devices"]):return False
    # Exception: a single, exact explicit lockdown, never enable/toggle, group,
    # area, wildcard, device or a mixed service target. The HA entities themselves
    # independently reject system users, including indirect automation calls.
    switch=protected["external_switch"]
    if ((domain,service)==("switch","turn_off") and switch and targets["entity_id"]==[switch]
        and not targets["device_id"] and not (set(request.target or {})|set(request.service_data or {}))-{"entity_id"}):return True
    raise HTTPException(403,"HA MCP Forge settings are local administrator only")


@app.post("/ha/service", dependencies=[Depends(authorize)])
def call_service(request: ServiceCallRequest):
    target_name = f"{request.domain.strip()}.{request.service.strip()}"
    details = {"target": request.target, "service_data": request.service_data,
               "return_response": request.return_response}
    firmware_expected = None
    try:
        domain, service = _validate_service_policy(request)
        forge_lock=_protect_native_forge_service(request,domain,service)
        _require_effect_authorization("service",request.model_dump(exclude_none=True))
        if (domain, service) == ("update", "install"):
            firmware_expected = _firmware_update_plan(request)
    except HTTPException as exc:
        if exc.status_code == 403 or target_name == "update.install":
            audit_event("service_call", target_name, "blocked", details, error=exc)
        raise

    command: dict[str, Any] = {
        "type": "call_service",
        "domain": domain,
        "service": service,
        "return_response": request.return_response,
    }
    if request.target is not None:
        command["target"] = request.target
    if request.service_data is not None:
        command["service_data"] = request.service_data
    if firmware_expected is not None:
        # The checked version must match latest on every target. HA firmware
        # integrations need not support explicit version selection; use their
        # normal install-latest action and report the actual installed version.
        command["target"] = {"entity_id": list(firmware_expected)}
        command["service_data"] = {key: value for key, value in (request.service_data or {}).items() if key == "backup"}

    try:
        result = (app.state.native_forge_lock() if forge_lock else _verified_todo_add(command) if (domain, service) == ("todo", "add_item")
                  else ha_ws_command(command))
        if firmware_expected is not None:
            result = {**(result if isinstance(result, dict) else {"result": result}),
                      **_firmware_update_result(firmware_expected)}
        audit = audit_event("service_call", target_name, "success", details)
        if isinstance(result, dict):
            result = dict(result)
            result["audit_event_id"] = audit["event_id"]
            return result
        return {"result": result, "audit_event_id": audit["event_id"]}
    except Exception as exc:
        audit_event("service_call", target_name, "failed", details, error=exc)
        raise














@app.post("/ha/template", dependencies=[Depends(authorize)])
def render_template(request: TemplateRequest):
    return {
        "result": ha_request(
            "POST", "/api/template", {"template": request.template}
        )
    }


# -----------------------------------------------------------------------------
# HISTORY / LOGBOOK / LOGS
# -----------------------------------------------------------------------------


@app.get("/ha/history", dependencies=[Depends(authorize)])
def get_history(
    entity_ids: str = Query(..., description="Comma-separated entity IDs"),
    start: str | None = Query(None),
    end: str | None = Query(None),
    minimal_response: bool = Query(True),
    no_attributes: bool = Query(False),
    significant_changes_only: bool = Query(False),
    limit_per_entity: int | None = Query(None, ge=1),
    cursor: str | None = Query(None),
):
    entities = [item.strip() for item in entity_ids.split(",") if item.strip()]
    if not entities:
        raise HTTPException(400, "At least one entity_id is required")

    validate_period(start, end)
    end_dt = _parse_datetime(end) or datetime.now(timezone.utc)
    start_dt = _parse_datetime(start) or end_dt - timedelta(days=1)
    days = max(1, min(HISTORY_WINDOW_DAYS, HISTORY_WINDOW_DAYS * 3 // max(1, min(len(entities), HISTORY_WINDOW_ENTITIES))))
    if isinstance(cursor, str) or len(entities) > HISTORY_WINDOW_ENTITIES or end_dt - start_dt > timedelta(days=days):
        item = {"type": "history", "entity_ids": entities, "start": start, "end": end,
                "minimal_response": minimal_response, "no_attributes": no_attributes,
                "significant_changes_only": significant_changes_only, "summary_only": False}
        if type(limit_per_entity) is int:
            item["limit_per_entity"] = limit_per_entity
        if isinstance(cursor, str):
            item["cursor"] = cursor
        return read_batch({"requests": [item]})

    if start is None:
        start = start_dt.isoformat()
    params: dict[str, Any] = {
        "filter_entity_id": ",".join(entities),
        "minimal_response": str(minimal_response).lower(),
        "no_attributes": str(no_attributes).lower(),
        "significant_changes_only": str(significant_changes_only).lower(),
    }
    if end:
        params["end_time"] = end

    result = ha_request(
        "GET", _history_path("/api/history/period", start), params=params, timeout=120
    )

    if isinstance(result, list) and type(limit_per_entity) is int:
        result = [
            states[-limit_per_entity:] if isinstance(states, list) else states
            for states in result
        ]
    return result


@app.get("/ha/logbook", dependencies=[Depends(authorize)])
def get_logbook(
    start: str | None = Query(None),
    end: str | None = Query(None),
    entity_id: str | None = Query(None),
    limit: int | None = Query(None, ge=1),
    cursor: str | None = Query(None),
):
    # Bound the upstream HA request before downloading large logbook payloads.
    # Explicit start always wins; an end without start means the preceding hour.
    validate_period(start, end)
    end_dt = _parse_datetime(end) or datetime.now(timezone.utc)
    start_dt = _parse_datetime(start) or end_dt - timedelta(hours=1)
    days = HISTORY_WINDOW_DAYS if entity_id else 1
    if isinstance(cursor, str) or end_dt - start_dt > timedelta(days=days):
        item = {"type": "logbook", "start": start, "end": end, "entity_id": entity_id}
        if type(limit) is int:
            item["limit"] = limit
        if isinstance(cursor, str):
            item["cursor"] = cursor
        return read_batch({"requests": [item]})
    if start is None:
        start = start_dt.isoformat()
    params: dict[str, Any] = {}
    if end:
        params["end_time"] = end
    if entity_id:
        params["entity"] = entity_id

    result = ha_request(
        "GET", _history_path("/api/logbook", start), params=params, timeout=120
    )
    if isinstance(result, list) and type(limit) is int:
        return result[-limit:]
    return result


@app.get("/ha/system-log", dependencies=[Depends(authorize)])
def get_system_log(
    q: str | None = Query(None),
    level: str | None = Query(None),
    limit: int | None = Query(None, ge=1),
):
    entries = ha_ws_command({"type": "system_log/list"}) or []
    if level:
        wanted = level.upper()
        entries = [item for item in entries if str(item.get("level", "")).upper() == wanted]
    if q:
        needle = q.casefold()
        entries = [
            item
            for item in entries
            if needle in json.dumps(item, ensure_ascii=False).casefold()
        ]
    return entries[:limit if type(limit) is int else None]


@app.get("/ha/error-log", dependencies=[Depends(authorize)])
def get_error_log(
    q: str | None = Query(None),
    tail_lines: int | None = Query(None, ge=1),
    context: int = Query(3, ge=0),
):
    text = ha_request_text("GET", "/api/error_log", timeout=120)
    lines = text.splitlines()

    if not q:
        selected = lines[-tail_lines:] if type(tail_lines) is int else lines
        return {"lines": selected, "count": len(selected)}

    needle = q.casefold()
    indexes: set[int] = set()
    for index, line in enumerate(lines):
        if needle in line.casefold():
            start = max(0, index - context)
            end = min(len(lines), index + context + 1)
            indexes.update(range(start, end))

    selected = [lines[index] for index in sorted(indexes)]
    selected = selected[-tail_lines:] if type(tail_lines) is int else selected
    return {"query": q, "lines": selected, "count": len(selected)}


# -----------------------------------------------------------------------------
# AUTOMATION / SCRIPT TRACES
# -----------------------------------------------------------------------------


def _trace_target(
    entity_id: str | None = None,
    automation_id: str | None = None,
    alias: str | None = None,
) -> tuple[str, str, str]:
    """Resolve a trace target to (domain, item_id, entity_id).

    Explicit entity_id supports automation.* and script.*.
    For automations, automation_id and/or exact YAML alias can be used instead.
    """
    if entity_id:
        if "." not in entity_id:
            raise HTTPException(400, "entity_id must include a domain")
        domain = entity_id.split(".", 1)[0]
        if domain not in {"automation", "script"}:
            raise HTTPException(
                400,
                "Traces are supported for automation.* and script.*",
            )

        registry = ha_ws_command(
            {"type": "config/entity_registry/get", "entity_id": entity_id}
        )
        unique_id = registry.get("unique_id") if isinstance(registry, dict) else None
        if not unique_id:
            raise HTTPException(404, f"No unique_id found for {entity_id}")
        return domain, str(unique_id), entity_id

    if not automation_id and not alias:
        raise HTTPException(
            400,
            "Provide entity_id, automation_id and/or exact automation alias",
        )

    # Resolve against the current automations.yaml first. This avoids relying on
    # registry display names, which do not necessarily equal the YAML alias.
    automation = get_automation(alias=alias, id=automation_id)
    resolved_id = str(automation.get("id", ""))
    if not resolved_id:
        raise HTTPException(404, "Automation has no ID")

    entries = ha_ws_command({"type": "config/entity_registry/list"}) or []
    matches = [
        item
        for item in entries
        if isinstance(item, dict)
        and str(item.get("entity_id", "")).startswith("automation.")
        and str(item.get("unique_id", "")) == resolved_id
    ]

    if not matches:
        raise HTTPException(
            404,
            f"No automation entity found for automation ID {resolved_id}",
        )
    if len(matches) > 1:
        raise HTTPException(
            409,
            {
                "message": "Multiple automation entities found for automation ID",
                "automation_id": resolved_id,
                "entities": [item.get("entity_id") for item in matches],
            },
        )

    resolved_entity_id = str(matches[0]["entity_id"])
    return "automation", resolved_id, resolved_entity_id


def _trace_target_from_run_id(
    run_id: str,
) -> tuple[str, str, str]:
    """Resolve an automation/script trace target from a run_id.

    Home Assistant trace/get itself requires domain + item_id + run_id.
    This wrapper discovers domain/item_id by checking the currently
    registered automation/script trace lists.
    """
    run_id = run_id.strip()
    if not run_id:
        raise HTTPException(400, "run_id is required")

    entries = ha_ws_command(
        {"type": "config/entity_registry/list"}
    ) or []

    candidates: list[tuple[str, str, str]] = []

    for item in entries:
        if not isinstance(item, dict):
            continue

        entity_id = str(item.get("entity_id") or "")
        item_id = str(item.get("unique_id") or "")

        if not entity_id or not item_id or "." not in entity_id:
            continue

        domain = entity_id.split(".", 1)[0]
        if domain not in {"automation", "script"}:
            continue

        candidates.append((domain, item_id, entity_id))

    if not candidates:
        raise HTTPException(
            404,
            "No automation/script trace targets are registered",
        )

    def inspect(
        candidate: tuple[str, str, str],
    ) -> tuple[str, str, str] | None:
        domain, item_id, entity_id = candidate

        try:
            traces = ha_ws_command(
                {
                    "type": "trace/list",
                    "domain": domain,
                    "item_id": item_id,
                }
            ) or []
        except Exception:
            return None

        if not isinstance(traces, list):
            return None

        for trace in traces:
            if (
                isinstance(trace, dict)
                and str(trace.get("run_id") or "") == run_id
            ):
                return domain, item_id, entity_id

        return None

    # Bound concurrency so a run_id-only lookup cannot hammer HA.
    import concurrent.futures

    workers = min(8, len(candidates))

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=workers
    ) as pool:
        matches = [
            match
            for match in pool.map(inspect, candidates)
            if match is not None
        ]

    if not matches:
        raise HTTPException(
            404,
            f"Trace run_id not found: {run_id}",
        )

    unique = list(dict.fromkeys(matches))

    if len(unique) > 1:
        raise HTTPException(
            409,
            {
                "message": "run_id matched multiple trace targets",
                "run_id": run_id,
                "targets": [
                    {
                        "domain": domain,
                        "item_id": item_id,
                        "entity_id": entity_id,
                    }
                    for domain, item_id, entity_id in unique
                ],
            },
        )

    return unique[0]


@app.get("/ha/traces", dependencies=[Depends(authorize)])
def list_traces(
    entity_id: str | None = Query(None),
    automation_id: str | None = Query(None),
    alias: str | None = Query(None),
    limit: int | None = Query(None, ge=1),
    order: Literal["newest", "oldest"] = Query("newest"),
):
    domain, item_id, resolved_entity_id = _trace_target(
        entity_id=entity_id,
        automation_id=automation_id,
        alias=alias,
    )
    traces = ha_ws_command(
        {"type": "trace/list", "domain": domain, "item_id": item_id}
    ) or []

    if not isinstance(traces, list):
        return traces

    selected = traces[-limit:] if type(limit) is int else list(traces)
    if order == "newest":
        selected = list(reversed(selected))

    return {
        "entity_id": resolved_entity_id,
        "domain": domain,
        "item_id": item_id,
        "traces": selected,
    }


@app.get("/ha/trace", dependencies=[Depends(authorize)])
def get_trace(
    run_id: str,
    entity_id: str | None = Query(None),
    automation_id: str | None = Query(None),
    alias: str | None = Query(None),
    include_config: bool = Query(False),
):
    if not entity_id and not automation_id and not alias:
        domain, item_id, resolved_entity_id = (
            _trace_target_from_run_id(run_id)
        )
    else:
        domain, item_id, resolved_entity_id = _trace_target(
            entity_id=entity_id,
            automation_id=automation_id,
            alias=alias,
        )

    command: dict[str, Any] = {
        "type": "trace/get",
        "domain": domain,
        "item_id": item_id,
        "run_id": run_id,
    }
    trace = ha_ws_command(command)
    if not include_config and isinstance(trace, dict):
        trace = dict(trace)
        trace.pop("config", None)

    if isinstance(trace, dict):
        trace = dict(trace)
        trace.setdefault("entity_id", resolved_entity_id)
    return trace


# -----------------------------------------------------------------------------
# LOVELACE DASHBOARDS
# -----------------------------------------------------------------------------


def _dashboard_command(command_type: str, url_path: str) -> dict[str, Any]:
    command: dict[str, Any] = {"type": command_type}
    if url_path not in {"", "default"}:
        command["url_path"] = url_path
    return command


def _read_dashboard(url_path: str):
    return ha_ws_command(_dashboard_command("lovelace/config", url_path))


def _default_dashboard_absent(url_path: str, exc: Exception) -> bool:
    # Only the optional, unconfigured default dashboard may be skipped.
    # Named dashboards, permissions and transport failures remain blockers.
    if url_path != "default" or not isinstance(exc, HTTPException):
        return False
    if exc.status_code not in (404, 502) or not isinstance(exc.detail, dict):
        return False
    error = exc.detail.get("error")
    return (exc.detail.get("command") == "lovelace/config"
            and isinstance(error, dict) and error.get("code") == "config_not_found")


def _save_dashboard(url_path: str, config: Any):
    command = _dashboard_command("lovelace/config/save", url_path)
    command["config"] = config
    return ha_ws_command(command)


def _dashboard_listing() -> dict[str, Any]:
    dashboards = ha_ws_command({"type": "lovelace/dashboards/list"}) or []
    return {
        "default": {
            "url_path": "default",
            "note": "Use url_path=default for the Home Assistant default/Overview dashboard",
        },
        "dashboards": dashboards,
    }


def _dashboard_find_meta(*, dashboard_id: str | None = None, url_path: str | None = None) -> dict[str, Any] | None:
    items = ha_ws_command({"type": "lovelace/dashboards/list"}) or []
    for item in items:
        if dashboard_id and str(item.get("id")) == dashboard_id:
            return item
        if url_path and item.get("url_path") == url_path:
            return item
    return None


def _dashboard_config_with_hash(url_path: str) -> tuple[Any, str]:
    config = _read_dashboard(url_path)
    return config, config_hash(config)


def _dashboard_save_verified(url_path: str, desired: Any, expected_hash: str | None = None) -> dict[str, Any]:
    current = None
    current_hash = None
    try:
        current = _read_dashboard(url_path)
        current_hash = config_hash(current)
    except HTTPException:
        current = None

    if expected_hash is not None and current_hash != expected_hash:
        raise HTTPException(409, {"message": "Dashboard changed", "expected_hash": expected_hash, "current_hash": current_hash})

    backup = backup_json("dashboards", url_path, current) if current is not None else None
    _save_dashboard(url_path, desired)
    verified = _read_dashboard(url_path)
    if verified != desired:
        if current is not None:
            try:
                _save_dashboard(url_path, current)
            except Exception:
                pass
        raise HTTPException(502, "Dashboard save verification failed")

    return {
        "status": "saved",
        "url_path": url_path,
        "hash": config_hash(verified),
        "backup": str(backup.relative_to(BACKUP_ROOT)) if backup else None,
        "verified": True,
        "config": verified,
    }


def _dashboard_views(config: Any) -> list[dict[str, Any]]:
    if not isinstance(config, dict):
        raise HTTPException(409, "Dashboard config is not an object")
    if "strategy" in config and "views" not in config:
        raise HTTPException(409, "Strategy dashboard has no directly editable views")
    views = config.setdefault("views", [])
    if not isinstance(views, list):
        raise HTTPException(409, "Dashboard views is not a list")
    return views


def _dashboard_resolve_view(views: list[Any], changes: dict[str, Any] | None, view_index: int | None) -> int:
    if view_index is not None:
        if view_index < 0 or view_index >= len(views):
            raise HTTPException(404, "view_index out of range")
        return view_index
    changes = changes or {}
    path = changes.get("path")
    title = changes.get("match_title")
    if path is not None:
        matches = [i for i, view in enumerate(views) if isinstance(view, dict) and view.get("path") == path]
    elif title is not None:
        matches = [i for i, view in enumerate(views) if isinstance(view, dict) and view.get("title") == title]
    else:
        raise HTTPException(400, "view_index or changes.path/changes.match_title is required")
    if len(matches) != 1:
        raise HTTPException(409, {"message": "View selector is not unique", "matches": matches})
    return matches[0]


def _dashboard_resource_list() -> list[dict[str, Any]]:
    result = ha_ws_command({"type": "lovelace/resources/list"})
    if not isinstance(result, list):
        raise HTTPException(502, "Unexpected Lovelace resource response")
    return result


def _local_resource_maintenance(action, expected_hash=None, resource_id=None, url=None,
                                resource_type=None, confirmed=False, *, validate_only=False):
    """Validated resource mutation shared by local CLI and critical API."""
    from urllib.parse import urlsplit
    def inventory():
        rows = _dashboard_resource_list()
        if any(not isinstance(r, dict) or not isinstance(r.get("id"), str) or not r["id"] for r in rows):
            raise HTTPException(502, "Invalid resource inventory")
        if len({r["id"] for r in rows}) != len(rows):
            raise HTTPException(502, "Duplicate resource IDs")
        return sorted(rows, key=lambda r: r["id"])
    before = inventory()
    digest = config_hash(before)
    if action == "probe":
        return {"hash": digest, "resources": _integration_result_redact(before)}
    if action not in {"create", "update", "delete"} or confirmed is not True:
        raise HTTPException(403, "Explicit local confirmation required")
    if digest != expected_hash:
        raise HTTPException(409, "Resource inventory changed")
    by_id = {r["id"]: r for r in before}
    if action == "create" and resource_id is not None:
        raise HTTPException(422, "Create does not accept a resource ID")
    if action != "create" and resource_id not in by_id:
        raise HTTPException(404, "Unknown resource ID")
    if action == "delete":
        if url is not None or resource_type is not None:
            raise HTTPException(422, "Delete accepts no resource content")
    else:
        if not isinstance(url, str) or len(url) > 1024 or resource_type not in {"module", "css"}:
            raise HTTPException(422, "Local module or CSS URL required")
        # Reject encoded path tricks, fragments, ambiguous slashes and control characters.
        if not re.fullmatch(r"/(?:local|hacsfiles)/[A-Za-z0-9_./-]+(?:\?(?:v|hacstag)=[A-Za-z0-9_.-]+)?", url):
            raise HTTPException(422, "Only explicit local resource paths and optional v= or hacstag= allowed")
        path = urlsplit(url).path
        if any(part in {"", ".", ".."} for part in path.split("/")[1:]) or not path.endswith(".js" if resource_type == "module" else ".css"):
            raise HTTPException(422, "Invalid resource path or extension")
        if any(r.get("url") == url and r["id"] != resource_id for r in before):
            raise HTTPException(409, "Resource URL already registered")
    if validate_only:
        return {"valid": True, "hash": digest}
    backup = backup_json("lovelace_resources", "inventory", before)
    target = resource_id or "new"
    details = {"action": action, "hash": digest, "backup": str(backup.relative_to(BACKUP_ROOT))}
    command = {"type": "lovelace/resources/" + action}
    if action != "create":
        command["resource_id"] = resource_id
    if action != "delete":
        command.update(url=url, res_type=resource_type)
    if inventory() != before:
        raise HTTPException(409, "Resource inventory changed during preparation")
    audit_event("local_resource_maintenance", target, "dispatching", details, durable=True)
    try:
        ha_ws_command(command)
        after = inventory()
        remaining = {r["id"]: r for r in after}
        if action == "create":
            added = set(remaining) - set(by_id)
            if len(added) != 1:
                raise HTTPException(502, "Creation not verified")
            target = next(iter(added))
        expected = dict(by_id)
        if action == "delete":
            del expected[resource_id]
        else:
            expected[target] = {**by_id.get(target, {}), "id": target, "url": url, "type": resource_type}
        if remaining != expected:
            raise HTTPException(502, "Resource readback differs; inspect backup, do not retry blindly")
        result = {**details, "resource_id": target, "new_hash": config_hash(after), "verified": True}
        event = audit_event("local_resource_maintenance", target, "verified", result, durable=True)
        return {**result, "audit_event_id": event["event_id"]}
    except Exception:
        audit_event("local_resource_maintenance", target, "uncertain", details, durable=True)
        raise


def _local_hacs_download(repository_id, expected_version, version, confirmed=False, backend="hacs", *, validate_only=False, extra_backup=None, accept_marketplace_warning=False):
    """Exact published release, explicitly chosen store backend; caller checks approval."""
    if backend not in {"hacs", "marketplace"}:
        raise HTTPException(422, "Explicit supported store backend required")
    if confirmed is not True:
        raise HTTPException(403, "Local full-backup and code-install confirmation required")
    if not isinstance(repository_id, str) or not re.fullmatch(r"[0-9]{1,24}", repository_id):
        raise HTTPException(422, "Numeric HACS repository ID required")
    if not isinstance(version, str) or not re.fullmatch(r"v?[0-9][A-Za-z0-9._+-]{0,79}", version):
        raise HTTPException(422, "Exact release tag required")
    def read():
        row = ha_ws_command({"type": backend + "/repository/info", "repository_id": repository_id})
        if not isinstance(row, dict) or str(row.get("id")) != repository_id:
            raise HTTPException(502, "HACS repository identity not verified")
        return row
    def check(row):
        name = row.get("full_name")
        if not isinstance(name, str) or not _HACS_REPO_NAME_RE.fullmatch(name) or name.casefold() in {"hacs/integration"} or row.get("domain") in _INTERNAL_INTEGRATION_DOMAINS:
            raise HTTPException(403, "Protected or invalid repository")
        if row.get("replaces_built_in") or row.get("can_install" if backend == "marketplace" else "can_download") is not True or row.get("category") not in {"integration", "plugin", "theme", "template"}:
            raise HTTPException(403, "Repository download not supported")
        if not isinstance(row.get("installed"), bool):
            raise HTTPException(502, "Unknown installation state")
        actual = row.get("installed_version") if row["installed"] else None
        if actual != expected_version or (row["installed"] and not actual):
            raise HTTPException(409, "Installed version changed")
        if actual == version or version == row.get("default_branch") or not isinstance(row.get("releases"), list) or version not in row["releases"]:
            raise HTTPException(422, "Target must be a different published release")
        return {"repository_id": repository_id, "repository": name, "old_version": actual, "new_version": version, "category": row["category"], "backend": backend}
    before = check(read())
    if validate_only:
        return before
    backup = backup_json("hacs_maintenance", repository_id, before)
    details = {**before, "backup": str(backup.relative_to(BACKUP_ROOT)), "external_full_backup_confirmed": True, **(extra_backup or {})}
    if check(read()) != before:
        raise HTTPException(409, "Repository changed during preparation")
    if backend == "marketplace" and accept_marketplace_warning:
        # Only the confirmed critical installation can authorize this global store acknowledgement.
        audit_event("marketplace_warning_accept", repository_id, "dispatching", details, durable=True)
        try:
            ha_ws_command({"type": "marketplace/warning/accept"}, timeout=30)
        except Exception:
            audit_event("marketplace_warning_accept", repository_id, "uncertain", details, durable=True)
            raise
        audit_event("marketplace_warning_accept", repository_id, "accepted", details, durable=True)
        details["marketplace_warning_accepted"] = True
    audit_event("local_hacs_download", repository_id, "dispatching", details, durable=True)
    try:
        ha_ws_command({"type": "marketplace/repository/install" if backend == "marketplace" else "hacs/repository/download", "repository": repository_id, "version": version}, timeout=120)
        after = read()
        if after.get("full_name") != before["repository"] or after.get("installed") is not True or after.get("installed_version") != version:
            raise HTTPException(502, "Installed version not verified; inspect HA before retry")
        result = {**details, "verified": True, "runtime_reload_verified": False}
        event = audit_event("local_hacs_download", repository_id, "verified", result, durable=True)
        return {**result, "audit_event_id": event["event_id"]}
    except Exception as exc:
        error = exc.detail.get("error") if isinstance(exc, HTTPException) and isinstance(exc.detail, dict) else None
        if (backend == "marketplace" and isinstance(error, dict)
                and exc.detail.get("message") == "Home Assistant WebSocket command failed"
                and exc.detail.get("command") == "marketplace/repository/install"
                and error.get("code") == "warning_not_accepted"):
            # This exact native rejection precedes installation. Confirm unchanged repository state.
            try:
                unchanged = check(read()) == before
            except Exception:
                unchanged = False
            if unchanged:
                audit_event("local_hacs_download", repository_id, "failed", details, error=exc, durable=True)
                raise HTTPException(409, exc.detail) from exc
        audit_event("local_hacs_download", repository_id, "uncertain", details, durable=True)
        raise


# Critical administrative actions use a separate prepare/execute protocol.
_CRITICAL_LOCK = threading.RLock()
if __package__:
    from .risk_policy import TTL as _CRITICAL_TTL
else:
    from risk_policy import TTL as _CRITICAL_TTL


def _critical_store_inventory(domain):
    rows = ha_ws_command({"type": domain + "/repositories/list"}, timeout=60)
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise HTTPException(502, "Invalid repository inventory")
    return rows


def _critical_static(domain, command, payload, confirm_write):
    if domain not in {"lovelace", "hacs", "marketplace", "nodered", "homeassistant"} or not isinstance(payload, dict):
        raise HTTPException(422, "Supported domain and object payload required")
    if command == "@critical_execute":
        if not confirm_write or set(payload) - {"plan_id", "confirm_full_backup", "confirm_marketplace_warning", "confirm_nodered_code"}:
            raise HTTPException(403, "Explicit confirmation and plan ID required")
        if not isinstance(payload.get("plan_id"), str) or not re.fullmatch(r"[a-f0-9]{64}", payload["plan_id"]):
            raise HTTPException(422, "Invalid plan ID")
        if domain=="homeassistant" and set(payload)!={"plan_id"}:
            raise HTTPException(422,"Restart requires only its exact plan ID")
        if "confirm_full_backup" in payload and type(payload["confirm_full_backup"]) is not bool:
            raise HTTPException(422, "Backup confirmation must be boolean")
        if "confirm_marketplace_warning" in payload and (domain != "marketplace" or type(payload["confirm_marketplace_warning"]) is not bool):
            raise HTTPException(422, "Marketplace warning confirmation must be boolean and Marketplace-specific")
        if "confirm_nodered_code" in payload and (domain != "nodered" or type(payload["confirm_nodered_code"]) is not bool):
            raise HTTPException(422, "Node-RED code confirmation must be boolean and Node-RED-specific")
        return
    if command != "@critical_prepare" or confirm_write:
        raise HTTPException(422, "Prepare must not include confirmation")
    if domain=="homeassistant":
        if payload=={"action":"restart"}:return
        if set(payload)=={"action","update_audit_id"} and payload.get("action")=="restart_after_update" and isinstance(payload.get("update_audit_id"),str) and re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}",payload["update_audit_id"]):return
        raise HTTPException(422,"Prepare an exact restart or a verified update's restart receipt")
    if domain == "nodered":
        if __package__:
            from .nodered import package_request
        else:
            from nodered import package_request
        package_request(payload)
        return
    action = payload.get("action")
    if not isinstance(action, str):
        raise HTTPException(422, "Explicit action required")
    if domain == "lovelace":
        if action == "delete_many":
            ids=payload.get("resource_ids")
            if set(payload)!={"action","resource_ids"} or not isinstance(ids,list) or not 1<=len(ids)<=40 or any(not isinstance(i,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",i) for i in ids) or len(set(ids))!=len(ids):
                raise HTTPException(422,"Provide 1–40 distinct exact resource IDs")
            return
        fields = {"create": {"action", "url", "resource_type"}, "update": {"action", "resource_id", "url", "resource_type"}, "delete": {"action", "resource_id"}}
        if action not in fields or set(payload) != fields[action]:
            raise HTTPException(422, "Invalid resource operation")
        if any(not isinstance(value, str) or not value or len(value) > 1024 for value in payload.values()):
            raise HTTPException(422, "Invalid resource field")
        return
    if action == "register":
        if set(payload) != {"action", "repository", "category"}:
            raise HTTPException(422, "Exact repository and category required")
        name = payload["repository"]
        if not isinstance(name, str) or len(name) > 180 or not _HACS_REPO_NAME_RE.fullmatch(name) or name.casefold() == "hacs/integration":
            raise HTTPException(422, "Invalid or protected repository")
        if not isinstance(payload["category"], str) or payload["category"] not in {"integration", "plugin", "theme", "template"}:
            raise HTTPException(422, "Unsupported category")
        return
    if action not in {"install", "uninstall", "unregister"} or set(payload) != ({"action", "repository_id", "version"} if action == "install" else {"action", "repository_id"}):
        raise HTTPException(422, "Invalid repository operation")
    rid = payload["repository_id"]
    if not isinstance(rid, str) or not re.fullmatch(r"[0-9]{1,24}", rid):
        raise HTTPException(422, "Numeric repository ID required")
    if action == "install" and (not isinstance(payload["version"], str) or not re.fullmatch(r"v?[0-9][A-Za-z0-9._+-]{0,79}", payload["version"])):
        raise HTTPException(422, "Exact release tag required")


def _critical_extension_path(row):
    """Only a single known extension root, never the entire HA configuration."""
    value = row.get("local_path")
    if not isinstance(value, str) or not value.startswith("/config/") or len(value) > 1024:
        raise HTTPException(409, "Extension file location not verified")
    relative = value.removeprefix("/config/")
    parts = relative.split("/")
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", p) or p in {".", ".."} for p in parts):
        raise HTTPException(409, "Unsafe extension file location")
    prefixes = {"integration": ("custom_components",), "plugin": ("www", "community"),
                "theme": ("themes",), "template": ("custom_templates",)}
    prefix = prefixes.get(row.get("category"))
    if prefix is None or tuple(parts[:-1]) != prefix:
        raise HTTPException(409, "Extension location is not an isolated package root")
    if row.get("category") == "integration" and (parts[-1] != row.get("domain") or parts[-1] in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS):
        raise HTTPException(403, "Protected or mismatched integration path")
    target = CONFIG_ROOT.joinpath(*parts)
    if target.resolve() != target or any(CONFIG_ROOT.joinpath(*parts[:i]).is_symlink() for i in range(1, len(parts)+1)):
        raise HTTPException(409, "Symlinked package location")
    return target


def _critical_package_backup(domain, snapshot):
    """Bounded private archive of the existing package and resource inventory.

    This is not a full HA backup. No symlink/special file traversal, no restore
    through MCP; a separate full backup must already be confirmed.
    """
    import tarfile
    target = _critical_extension_path(snapshot)
    if not target.exists():
        raise HTTPException(409, "Installed package files unavailable for backup")
    paths = [target]
    if target.is_dir():
        for path in target.rglob("*"):
            paths.append(path)
            if len(paths) > 10000:
                raise HTTPException(413, "Package backup file limit exceeded")
    paths.sort()
    total = 0
    evidence = {}
    def signature(path):
        info = path.lstat()
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)) or path.resolve() != path:
            raise HTTPException(409, "Unsafe file in package backup")
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    for path in paths:
        sig = signature(path)
        evidence[path] = sig
        if stat.S_ISREG(sig[2]):
            total += sig[3]
            if total > 256 * 1024 * 1024:
                raise HTTPException(413, "Package backup size limit exceeded")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    destination = BACKUP_ROOT / "critical_package_files" / (domain + "-" + str(snapshot["id"])) / (stamp + ".tar.gz")
    with RETENTION_LOCK, _private_atomic_file(destination) as handle:
        with tarfile.open(fileobj=handle, mode="w:gz", dereference=True) as archive:
            for path in paths:
                if signature(path) != evidence[path]:
                    raise HTTPException(409, "Package changed during backup")
                info = archive.gettarinfo(str(path), arcname=path.relative_to(CONFIG_ROOT).as_posix())
                if info.isfile():
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, "rb") as source:
                        current = os.fstat(source.fileno())
                        if (current.st_dev, current.st_ino, current.st_mode, current.st_size, current.st_mtime_ns, current.st_ctime_ns) != evidence[path]:
                            raise HTTPException(409, "Package changed during backup")
                        archive.addfile(info, source)
                elif info.isdir():
                    archive.addfile(info)
                else:
                    raise HTTPException(409, "Unsafe archive entry")
                if signature(path) != evidence[path]:
                    raise HTTPException(409, "Package changed during backup")
        if any(signature(path) != sig for path, sig in evidence.items()):
            raise HTTPException(409, "Package changed during backup")
    return str(destination.relative_to(BACKUP_ROOT))


def _critical_compatibility(row):
    minimum = row.get("homeassistant")
    if minimum in (None, ""):
        return {"minimum_ha": None, "declared_minimum_checked": False, "release_specific_verified": False}
    def parse(value):
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}\.\d{1,2}(?:\.\d+)?", value):
            raise HTTPException(409, "Unsupported Home Assistant version format; compatibility not verified")
        return tuple(int(v) for v in (value + ".0" if value.count(".") == 1 else value).split("."))
    config = ha_request("GET", "/api/config", timeout=10)
    current = config.get("version") if isinstance(config, dict) else None
    if parse(current) < parse(minimum):
        raise HTTPException(409, "Home Assistant is below the repository's declared minimum version")
    return {"minimum_ha": minimum, "current_ha": current, "declared_minimum_checked": True, "release_specific_verified": False}


def _restart_preview():
    config=ha_request("GET","/api/config",timeout=10)
    if not isinstance(config,dict) or not isinstance(config.get("version"),str) or not isinstance(config.get("components"),list):
        raise HTTPException(502,"Home Assistant restart state unavailable")
    backup_state="not_installed"
    if "backup" in config["components"]:
        info=ha_ws_command({"type":"backup/info"},timeout=15)
        if not isinstance(info,dict) or info.get("state")!="idle":
            raise HTTPException(409,"Home Assistant backup running or state unknown; wait before restart")
        backup_state="idle"
    validation=check_config()
    if not isinstance(validation,dict) or validation.get("result")!="valid":
        raise HTTPException(409,"Home Assistant configuration check failed; restart not dispatched")
    return {"version":config["version"],"backup_state":backup_state,"configuration_valid":True,
            "requires_full_backup":False,"action":"restart"}


def _critical_preview(domain, payload):
    _critical_static(domain, "@critical_prepare", payload, False)
    if domain=="homeassistant":
        return _restart_preview()
    if domain == "nodered":
        if __package__:
            from .nodered import settings, prepare_package_change
        else:
            from nodered import settings, prepare_package_change
        return prepare_package_change(settings(BACKUP_ROOT), payload)
    action = payload["action"]
    if domain == "lovelace":
        before = _local_resource_maintenance("probe")
        if action=="delete_many":
            by_id={r["id"]:r for r in before["resources"]}
            ids=payload["resource_ids"]
            if any(i not in by_id for i in ids):raise HTTPException(404,"Unknown resource ID in selection")
            audit=_dashboard_resource_audit()
            if any(r.get("status")!="scanned" for r in audit["dashboard_coverage"]):raise HTTPException(409,"Dashboard coverage incomplete; inspect before deleting resources")
            evidence={r["id"]:r for r in audit["resources"]}
            if any(i not in evidence or evidence[i]["explicit_dashboard_references"] for i in ids):raise HTTPException(409,"At least one selected resource has an explicit dashboard reference or missing evidence")
            if _local_resource_maintenance("probe")["hash"] != before["hash"]:raise HTTPException(409,"Resource inventory changed during preview")
            return {"revision":before["hash"],"requires_full_backup":False,"resources":[by_id[i] for i in ids],
                "dependency_evidence":{"dashboards":audit["dashboard_coverage"],"custom_types":audit["custom_types"],"resources":[evidence[i] for i in ids]},
                "dependency_coverage":"No explicit URL references in scanned dashboards; custom element registration or dynamic/global usage is not proof of non-use. Only resource registrations are removed, never installed files."}
        _local_resource_maintenance(action, before["hash"], payload.get("resource_id"),
                                    payload.get("url"), payload.get("resource_type"), True, validate_only=True)
        coverage = None
        if action in {"update", "delete"}:
            audit = _dashboard_resource_audit()
            coverage = {"resource": next((r for r in audit["resources"] if r["id"] == payload["resource_id"]), None),
                        "dashboards": audit["dashboard_coverage"], "custom_types": audit["custom_types"]}
        return {"revision": before["hash"], "requires_full_backup": False, "dependency_evidence": coverage,
                "dependency_coverage": "explicit dashboard resource references; dynamic references not fully resolvable"}
    if action == "register":
        name = payload["repository"]
        matches = [r for r in _critical_store_inventory(domain) if str(r.get("full_name", "")).casefold() == name.casefold()]
        if matches:
            raise HTTPException(409, "Repository already registered")
        return {"revision": config_hash(matches), "requires_full_backup": False}
    rid = payload["repository_id"]
    row = ha_ws_command({"type": domain + "/repository/info", "repository_id": rid}, timeout=60)
    if not isinstance(row, dict) or str(row.get("id")) != rid or type(row.get("installed")) is not bool:
        raise HTTPException(502, "Repository identity/state not verified")
    name = row.get("full_name")
    if not isinstance(name, str) or not _HACS_REPO_NAME_RE.fullmatch(name) or name.casefold() == "hacs/integration" or row.get("domain") in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS or row.get("replaces_built_in"):
        raise HTTPException(403, "Protected repository")
    if row.get("category") not in {"integration", "plugin", "theme", "template"}:
        raise HTTPException(403, "Unsupported repository category")
    version = row.get("installed_version") if row["installed"] else None
    if row["installed"] and not version:
        raise HTTPException(409, "Installed version unknown")
    snapshot = {k: row.get(k) for k in ("id", "full_name", "domain", "category", "installed", "installed_version", "custom", "local_path", "homeassistant", "available_version")}
    if row["installed"] or action == "install":
        package_path = _critical_extension_path(snapshot)
        if row["installed"] and not package_path.exists():
            raise HTTPException(409, "Installed package files unavailable for backup")
        if not row["installed"] and package_path.exists():
            raise HTTPException(409, "Unmanaged files occupy target package path; inspect locally before installing")
    compatibility = None
    evidence = {}
    if action == "install":
        _local_hacs_download(rid, version, payload["version"], True, backend=domain, validate_only=True)
        compatibility = _critical_compatibility(row)
    else:
        if action == "uninstall" and not row["installed"]:
            raise HTTPException(409, "Repository is not installed")
        if action == "unregister" and (row["installed"] or row.get("custom") is not True):
            raise HTTPException(409, "Only uninstalled custom repositories may be unregistered")
        if action == "uninstall" and row.get("category") == "integration":
            owner = row.get("domain")
            if not isinstance(owner, str) or not _CUSTOM_WS_DOMAIN_RE.fullmatch(owner):
                raise HTTPException(409, "Integration domain unknown")
            entries = ha_ws_command({"type": "config_entries/get", "domain": owner})
            if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
                raise HTTPException(502, "Cannot verify integration configuration entries")
            if entries:
                raise HTTPException(409, "Remove active integration configuration entries first")
            yaml_hits = []
            for path in _allowed_yaml_paths():
                count, digest = _scan_yaml_literal(path, owner + ":")
                if count:
                    yaml_hits.append({"path": path.relative_to(CONFIG_ROOT).as_posix(), "count": count, "hash": digest})
            evidence["yaml_domain_candidates"] = yaml_hits
        if action == "uninstall" and row.get("category") == "plugin":
            folder = _critical_extension_path(snapshot).name
            resources = _dashboard_resource_list()
            candidates = []
            for resource in resources:
                if not isinstance(resource, dict) or not isinstance(resource.get("url"), str):
                    raise HTTPException(502, "Invalid Lovelace resource inventory")
                if resource["url"].startswith(("/hacsfiles/" + folder + "/", "/local/community/" + folder + "/")):
                    candidates.append({"id": resource.get("id"), "url": resource["url"]})
            evidence["registered_resource_candidates"] = candidates
        # No automatic deletion of dashboards, resources, entities or config entries.
    verified_update=(action=="install" and snapshot["installed"] is True and isinstance(snapshot.get("available_version"),str)
                     and snapshot["available_version"].removeprefix("v")==payload["version"].removeprefix("v"))
    return {"revision": config_hash(snapshot), "repository": snapshot, "expected_version": version,"verified_update":verified_update,
            "requires_full_backup": True, "compatibility": compatibility, "dependency_evidence": evidence,
            **({"requires_marketplace_warning": True, "marketplace_warning": "Third-party code is installed at your own risk; not reviewed or supported by Home Assistant. Acceptance may persist for Marketplace."} if domain == "marketplace" and action == "install" and not verified_update else {}),
            "dependency_coverage": "config entries, YAML domain candidates and plugin resource registrations where applicable; other/dynamic references not guaranteed"}


def _matching_update_restart_issue(backend,repository_id,version):
    """Use native, exact store repair identity; no guess based on a generic restart flag."""
    result=ha_ws_command({"type":"repairs/list_issues"},timeout=10)
    if not isinstance(result,dict) or not isinstance(result.get("issues"),list):raise HTTPException(502,"HA restart repairs unavailable")
    ids={f"restart_required_{repository_id}_{version}",f"restart_required_{repository_id}_{version.removeprefix('v')}",f"restart_required_{repository_id}_v{version.removeprefix('v')}"}
    matches=[r["issue_id"] for r in result["issues"] if isinstance(r,dict) and r.get("domain")==backend and r.get("issue_id") in ids and r.get("is_fixable") is True]
    return matches[0] if len(matches)==1 else None


def _critical_action_preview(domain,payload,policy,con,actor):
    if domain!="homeassistant" or payload.get("action")!="restart_after_update":return _critical_preview(domain,payload)
    boot=getattr(app.state,"native_boot_id",None)
    try:evidence=policy.update_restart_evidence(con,payload["update_audit_id"],actor,boot)
    except (ValueError,TypeError):raise HTTPException(403,"No valid update restart permission") from None
    if evidence.get("backend") not in {"hacs","marketplace"}:raise HTTPException(409,"Invalid update evidence")
    row=ha_ws_command({"type":evidence["backend"]+"/repository/info","repository_id":evidence["repository_id"]},timeout=10)
    if (not isinstance(row,dict) or str(row.get("id"))!=evidence["repository_id"] or row.get("installed") is not True
        or row.get("installed_version")!=evidence["version"] or row.get("category")!="integration"
        or _matching_update_restart_issue(evidence["backend"],evidence["repository_id"],evidence["version"])!=evidence["issue_id"]):
        raise HTTPException(409,"Update restart requirement changed or already resolved")
    return {**_restart_preview(),"action":"restart_after_update","update_evidence":evidence}


@contextmanager
def _critical_plan_lock():
    import fcntl
    root = BACKUP_ROOT.parent / "critical_plans"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.resolve() != root or root.stat().st_mode & 0o077:
        raise HTTPException(503, "Unsafe confirmation directory")
    fd = os.open(root / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HTTPException(409, "Another critical action is in progress") from exc
        yield root
    finally:
        os.close(fd)


def _critical_action(domain, command, payload, confirm_write, *, actor="local",local_approval=False):
    import sqlite3
    _critical_static(domain, command, payload, confirm_write)
    policy=getattr(app.state,"critical_policy",None)
    if domain=="homeassistant" and policy is None:
        raise HTTPException(503,"Restart administration is not configured")
    with _CRITICAL_LOCK, _critical_plan_lock() as root:
        # Shared durable database: atomic claim works across workers and restarts.
        db = root / "plans.sqlite3"
        if db.is_symlink():
            raise HTTPException(503, "Unsafe confirmation database")
        fd = os.open(db, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        from contextlib import closing
        with closing(sqlite3.connect(db, timeout=10)) as con:
            con.execute("CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, expires REAL, body TEXT, used INTEGER NOT NULL DEFAULT 0)")
            now = time.time()
            con.execute("DELETE FROM plans WHERE expires < ?", (now,))
            con.commit()
            if command == "@critical_prepare":
                preview = _critical_action_preview(domain,payload,policy,con,actor)
                plan = {"domain": domain, "payload": payload, "preview": preview, "actor": actor}
                token = secrets.token_hex(32)
                con.execute("BEGIN IMMEDIATE")
                if con.execute("SELECT COUNT(*) FROM plans").fetchone()[0] >= 1000:
                    raise HTTPException(429, "Confirmation plan capacity reached")
                token_hash=hashlib.sha256(token.encode()).hexdigest()
                expires=time.time()+_CRITICAL_TTL
                con.execute("INSERT INTO plans VALUES (?,?,?,0)", (token_hash,expires,json.dumps(plan)))
                state=policy.track_plan(con,token_hash,plan,expires) if policy else "existing"
                con.commit()
                result={"status": "confirmation_required", "plan_id": token, "expires_in": _CRITICAL_TTL,
                        "plan": {k: v for k, v in plan.items() if k != "actor"}, "verified": True, "ha_mutated": False, "user_confirmation_required": True}
                if state!="existing":
                    result.update(admin_approval_required=state=="pending",critical_policy_state=state,
                                  approval_location="Home Assistant > HA MCP Forge > Settings" if state=="pending" else None,
                                  status={"pending":"admin_approval_required","allowed":"ready_to_execute","blocked":"blocked_by_admin"}[state])
                    # The existing confirm_write envelope and exact backup
                    # requirements remain; only the additional local approval
                    # is bypassed by 'allow'.
                    if domain=="homeassistant" or (preview.get("verified_update") is True and not preview.get("requires_marketplace_warning") and not preview.get("requires_nodered_code")):
                        result["user_confirmation_required"]=state=="pending"
                return result
            token = payload.get("plan_id")
            if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token):
                raise HTTPException(422, "Invalid plan ID")
            con.execute("BEGIN IMMEDIATE")
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            row = con.execute("SELECT body,used,expires FROM plans WHERE id=?", (token_hash,)).fetchone()
            if row is None or row[1] or row[2] <= time.time():
                raise HTTPException(409, "Plan expired, missing or already used")
            plan = json.loads(row[0])
            if plan["domain"] != domain or plan.get("actor") != actor:
                raise HTTPException(409, "Plan domain or authorization mismatch")
            if policy:
                if local_approval:policy.accept_local_plan_proof(con,token_hash,plan)
                state=policy.check_plan(con,token_hash,plan)
                if state not in {"existing","allowed","approved"}:
                    raise HTTPException(409 if state in {"pending","prepare_again","expired"} else 403,
                                        "Local administrator approval required" if state=="pending" else "Critical plan blocked or no longer valid; prepare again if appropriate")
            before = plan["preview"]
            if before["requires_full_backup"] and payload.get("confirm_full_backup") is not True:
                raise HTTPException(403, "Confirm an existing full external backup of the affected system before executing")
            if before.get("requires_marketplace_warning") and payload.get("confirm_marketplace_warning") is not True:
                raise HTTPException(403, "Explicit Marketplace third-party code warning acceptance required")
            if "confirm_marketplace_warning" in payload and not before.get("requires_marketplace_warning"):
                raise HTTPException(422, "Warning acceptance is only allowed for a confirmed Marketplace installation")
            if before.get("requires_nodered_code") and payload.get("confirm_nodered_code") is not True:
                raise HTTPException(403, "Explicit Node-RED third-party code execution acceptance required")
            if "confirm_nodered_code" in payload and not before.get("requires_nodered_code"):
                raise HTTPException(422, "Code acceptance only applies to confirmed Node-RED installation or upgrade")
            if _critical_action_preview(domain,plan["payload"],policy,con,actor) != before or row[2] <= time.time():
                raise HTTPException(409, "Plan changed or expired; prepare again")
            if policy and not policy.consume_plan(con,token_hash,plan):
                raise HTTPException(409,"Critical plan approval changed; no action dispatched")
            if domain=="homeassistant" and plan["payload"].get("action")=="restart_after_update":
                try:policy.consume_update_restart(con,plan["payload"]["update_audit_id"],actor,getattr(app.state,"native_boot_id",None))
                except ValueError:raise HTTPException(409,"Update restart receipt changed; no action dispatched") from None
            con.execute("UPDATE plans SET used=1 WHERE id=?", (token_hash,))
            con.commit()
        args = plan["payload"]
        action = args["action"]
        if domain=="homeassistant":
            details={"action":action,"plan_verified":True,**({"update_audit_id":args["update_audit_id"]} if action=="restart_after_update" else {})}
            event=audit_event("homeassistant_restart","homeassistant.restart","dispatching",details,durable=True)
            try:
                ha_ws_command({"type":"call_service","domain":"homeassistant","service":"restart","return_response":False},timeout=30)
            except Exception:
                audit_event("homeassistant_restart","homeassistant.restart","uncertain",details,durable=True)
                raise HTTPException(502,"Restart dispatch result unknown; inspect HA before attempting another restart") from None
            audit_event("homeassistant_restart","homeassistant.restart","accepted",details,durable=True)
            return {"status":"restart_requested","verified":False,"audit_event_id":event["event_id"],
                    "note":"Restart requested. Confirm that Home Assistant returns; do not repeat."}
        if domain == "nodered":
            if __package__:
                from .nodered import execute_package_change
            else:
                from nodered import execute_package_change
            return execute_package_change(args, before, BACKUP_ROOT, backup_json, audit_event)
        if domain == "lovelace":
            if action=="delete_many":
                # A single authorized revision-bound ordered plan. Each child verifies the
                # complete remaining inventory and advances the expected hash. Never retry
                # or restore an uncertain child automatically; report exact progress.
                revision=before["revision"];completed=[];ids=args["resource_ids"]
                for index,rid in enumerate(ids):
                    try:
                        result=_local_resource_maintenance("delete",revision,rid,None,None,True)
                        revision=result["new_hash"];completed.append({"resource_id":rid,"backup":result["backup"],"audit_event_id":result["audit_event_id"]})
                    except Exception as exc:
                        details={"completed":completed,"failed_or_uncertain":rid,"not_attempted":ids[index+1:]}
                        event=audit_event("lovelace_resource_delete_many","lovelace","uncertain",details,error=exc,durable=True)
                        raise HTTPException(502,{"code":"upstream_outcome_unknown","message":"Inspect remaining resources before preparing a new plan; no automatic retry",**details,"audit_event_id":event["event_id"]}) from exc
                event=audit_event("lovelace_resource_delete_many","lovelace","verified",{"completed":completed,"new_hash":revision},durable=True)
                return {"action":action,"resource_ids":ids,"completed":completed,"new_hash":revision,"verified":True,"audit_event_id":event["event_id"]}
            return _local_resource_maintenance(action, before["revision"], args.get("resource_id"), args.get("url"), args.get("resource_type"), True)
        file_backup = None
        resource_backup = None
        repository = before.get("repository", {})
        if repository.get("installed"):
            file_backup = _critical_package_backup(domain, repository)
        if action in {"install", "uninstall"} and repository.get("category") in {"plugin", "theme", "template"}:
            resource_backup = str(backup_json("critical_resource_inventory", args["repository_id"], _dashboard_resource_list()).relative_to(BACKUP_ROOT))
        if _critical_preview(domain, args) != before:
            raise HTTPException(409, "Plan changed during backup; prepare again")
        if action == "install":
            eligible=bool(policy and getattr(app.state,"native_boot_id",None) and before.get("verified_update") and repository.get("category")=="integration")
            before_issue=None;proof_available=False
            if eligible:
                try:before_issue=_matching_update_restart_issue(domain,args["repository_id"],args["version"]);proof_available=True
                except HTTPException:pass
            result=_local_hacs_download(args["repository_id"], before["expected_version"], args["version"], True, backend=domain,
                                        extra_backup={"package_backup": file_backup, "resource_backup": resource_backup},
                                        accept_marketplace_warning=before.get("requires_marketplace_warning", False))
            if eligible and proof_available and before_issue is None and result.get("verified") is True:
                try:
                    issue=_matching_update_restart_issue(domain,args["repository_id"],args["version"])
                    if issue and policy.record_update_restart(result["audit_event_id"],actor,app.state.native_boot_id,{"backend":domain,"repository_id":args["repository_id"],"version":args["version"],"issue_id":issue}):
                        result["restart_after_update"]={"action":"restart_after_update","update_audit_id":result["audit_event_id"]}
                except (HTTPException,OSError,ValueError,RuntimeError,sqlite3.Error):pass
            return result
        target = args.get("repository_id", args.get("repository"))
        backup = backup_json("critical_repository", target, {k: v for k, v in plan.items() if k != "actor"})
        details = {"action": action, "backend": domain, "backup": str(backup.relative_to(BACKUP_ROOT)), "package_backup": file_backup, "resource_backup": resource_backup}
        if action == "register":
            outbound = {"type": domain + "/repositories/add", "repository": args["repository"], "category": args["category"]}
        elif action == "unregister":
            outbound = {"type": domain + "/repositories/remove", "repository": target}
        else:
            outbound = {"type": domain + ("/repository/uninstall" if domain == "marketplace" else "/repository/remove"), "repository": target}
        audit_event("critical_repository", target, "dispatching", details, durable=True)
        try:
            ha_ws_command(outbound, timeout=120)
            rows = _critical_store_inventory(domain)
            if action == "register":
                matches = [r for r in rows if str(r.get("full_name", "")).casefold() == target.casefold() and r.get("category") == args["category"]]
                verified = len(matches) == 1 and str(matches[0].get("id", "")).isdecimal()
            else:
                matches = [r for r in rows if str(r.get("id")) == target]
                # A filtered store inventory may omit hidden/removed entries.
                # Verify the exact identity directly, not just list absence.
                try:
                    actual = ha_ws_command({"type": domain + "/repository/info", "repository_id": target}, timeout=60)
                except HTTPException as exc:
                    detail = exc.detail if isinstance(exc.detail, dict) else {}
                    error = detail.get("error")
                    if not isinstance(error, dict) or error.get("code") != "repository_not_found":
                        raise
                    actual = None
                else:
                    if not isinstance(actual, dict) or str(actual.get("id")) != target or actual.get("full_name") != before["repository"]["full_name"]:
                        raise HTTPException(502, "Repository identity not verified after operation")
                verified = (not matches and actual is None) if action == "unregister" else (
                    (not matches and actual is None) or
                    (isinstance(actual, dict) and actual.get("installed") is False and
                     (not matches or len(matches) == 1 and matches[0].get("installed") is False)))
            if not verified:
                raise HTTPException(502, "Repository readback not verified")
            result = {**details, "verified": True, "runtime_reload_verified": False}
            event = audit_event("critical_repository", target, "verified", result, durable=True)
            return {**result, "audit_event_id": event["event_id"]}
        except Exception as exc:
            audit_event("critical_repository", target, "uncertain", details, durable=True)
            raise HTTPException(502, {"code": "upstream_outcome_unknown", "message": "Inspect repository before retry", "backup": details["backup"]}) from exc


def _dashboard_resource_audit() -> dict[str, Any]:
    """Inventory explicit dashboard URL references; never fetch or execute JS modules."""
    from urllib.parse import urlsplit
    resources = _dashboard_resource_list()
    rows = []
    candidates = {}
    for entry in resources:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise HTTPException(502, "Invalid Lovelace resource inventory")
        url = entry.get("url")
        row = {"id": entry["id"], "type": entry.get("type"), "explicit_dashboard_references": []}
        if isinstance(url, str):
            try:
                parsed = urlsplit(url)
                if parsed.path.startswith("/") and not parsed.netloc and not parsed.scheme and not url.startswith("//"):
                    candidates[entry["id"]] = parsed.path
            except ValueError:
                pass
        rows.append(row)
    coverage = []
    custom_types = set()
    candidate_paths = set(candidates.values())
    for path in _dashboard_paths_for_scan():
        try:
            document = _read_dashboard(path)
        except Exception as exc:
            if not _default_dashboard_absent(path, exc):
                coverage.append({"url_path": path, "status": "incomplete"})
            continue
        matched = Counter()
        stack = [document]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                card_type = value.get("type")
                if isinstance(card_type, str) and re.fullmatch(r"custom:[a-zA-Z0-9_-]{1,128}", card_type):
                    custom_types.add(card_type)
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
            elif isinstance(value, str):
                try:
                    parsed = urlsplit(value)
                    if (not parsed.scheme and not parsed.netloc and not value.startswith("//")
                            and parsed.path in candidate_paths):
                        matched[parsed.path] += 1
                except ValueError:
                    pass
        for row in rows:
            count = matched.get(candidates.get(row["id"]), 0)
            if count:
                row["explicit_dashboard_references"].append({"url_path": path, "count": count})
        coverage.append({"url_path": path, "status": "scanned"})
    return {"mode": "resource_audit", "resources": rows, "count": len(rows),
            "dashboard_coverage": coverage, "custom_types": sorted(custom_types),
            "usage_status": "partial", "note": "Only explicit local resource paths and custom type names are inventoried. Frontend modules register elements dynamically; missing URL references do not establish non-use. No JavaScript was loaded or executed."}


def _json_pointer_escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _json_pointer_tokens(pointer: str) -> list[str]:
    if pointer in {"", "/"}:
        return []
    if not pointer.startswith("/"):
        raise HTTPException(400, "JSON pointer must start with /")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def _json_pointer_get(document: Any, pointer: str) -> Any:
    current = document
    for token in _json_pointer_tokens(pointer):
        if isinstance(current, list):
            try:
                index = int(token)
            except ValueError:
                raise HTTPException(400, f"Invalid list index in JSON pointer: {token}")
            if index < 0 or index >= len(current):
                raise HTTPException(404, "Dashboard fragment pointer not found")
            current = current[index]
        elif isinstance(current, dict):
            if token not in current:
                raise HTTPException(404, "Dashboard fragment pointer not found")
            current = current[token]
        else:
            raise HTTPException(404, "Dashboard fragment pointer not found")
    return current


def _json_pointer_set(document: Any, pointer: str, value: Any) -> Any:
    tokens = _json_pointer_tokens(pointer)
    if not tokens:
        return copy.deepcopy(value)
    root = copy.deepcopy(document)
    current = root
    for token in tokens[:-1]:
        if isinstance(current, list):
            current = current[int(token)]
        elif isinstance(current, dict):
            current = current[token]
        else:
            raise HTTPException(404, "Dashboard fragment pointer not found")
    final = tokens[-1]
    if isinstance(current, list):
        index = int(final)
        if index < 0 or index >= len(current):
            raise HTTPException(404, "Dashboard fragment pointer not found")
        current[index] = copy.deepcopy(value)
    elif isinstance(current, dict):
        if final not in current:
            raise HTTPException(404, "Dashboard fragment pointer not found")
        current[final] = copy.deepcopy(value)
    else:
        raise HTTPException(404, "Dashboard fragment pointer not found")
    return root




def _json_pointer_add(document: Any, pointer: str, value: Any) -> Any:
    tokens = _json_pointer_tokens(pointer)
    if not tokens:
        return copy.deepcopy(value)
    root = copy.deepcopy(document)
    current = root
    for token in tokens[:-1]:
        if isinstance(current, list):
            current = current[int(token)]
        elif isinstance(current, dict):
            if token not in current:
                raise HTTPException(404, "Dashboard fragment pointer not found")
            current = current[token]
        else:
            raise HTTPException(404, "Dashboard fragment pointer not found")
    final = tokens[-1]
    if isinstance(current, list):
        if final == "-":
            current.append(copy.deepcopy(value))
        else:
            index = int(final)
            if index < 0 or index > len(current):
                raise HTTPException(400, "List insertion index out of range")
            current.insert(index, copy.deepcopy(value))
    elif isinstance(current, dict):
        current[final] = copy.deepcopy(value)
    else:
        raise HTTPException(404, "Dashboard fragment pointer not found")
    return root


def _json_pointer_remove(document: Any, pointer: str) -> Any:
    tokens = _json_pointer_tokens(pointer)
    if not tokens:
        raise HTTPException(400, "Cannot remove the entire dashboard root")
    root = copy.deepcopy(document)
    current = root
    for token in tokens[:-1]:
        if isinstance(current, list):
            current = current[int(token)]
        elif isinstance(current, dict):
            if token not in current:
                raise HTTPException(404, "Dashboard fragment pointer not found")
            current = current[token]
        else:
            raise HTTPException(404, "Dashboard fragment pointer not found")
    final = tokens[-1]
    if isinstance(current, list):
        index = int(final)
        if index < 0 or index >= len(current):
            raise HTTPException(404, "Dashboard fragment pointer not found")
        current.pop(index)
    elif isinstance(current, dict):
        if final not in current:
            raise HTTPException(404, "Dashboard fragment pointer not found")
        current.pop(final)
    else:
        raise HTTPException(404, "Dashboard fragment pointer not found")
    return root


def _dashboard_apply_patches(document: Any, patches: list[dict[str, Any]]) -> Any:
    result = copy.deepcopy(document)
    for patch in patches:
        if not isinstance(patch, dict):
            raise HTTPException(400, "Each patch must be an object")
        op = patch.get("op")
        path = patch.get("path")
        if op not in {"add", "remove", "replace"} or not isinstance(path, str):
            raise HTTPException(400, "Patch requires op=add/remove/replace and string path")
        if op == "add":
            if "value" not in patch:
                raise HTTPException(400, "add patch requires value")
            result = _json_pointer_add(result, path, patch["value"])
        elif op == "remove":
            result = _json_pointer_remove(result, path)
        else:
            if "value" not in patch:
                raise HTTPException(400, "replace patch requires value")
            result = _json_pointer_set(result, path, patch["value"])
    return result


def _nearest_dashboard_container_pointer(tokens: list[str]) -> str:
    # Prefer the nearest card, then section, then view. This keeps responses small
    # while still returning a useful Lovelace editing unit.
    preferred = ("cards", "sections", "views")
    for key in preferred:
        for idx in range(len(tokens) - 2, -1, -1):
            if tokens[idx] == key and idx + 1 < len(tokens):
                parts = tokens[: idx + 2]
                return "/" + "/".join(_json_pointer_escape(p) for p in parts)
    return ""


def _find_json_string_refs(document: Any, needle: str, max_matches: int | None = None) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []

    def walk(value: Any, tokens: list[str]):
        if type(max_matches) is int and len(matches) >= max_matches:
            return
        if isinstance(value, str):
            if needle in value:
                pointer = "/" + "/".join(_json_pointer_escape(p) for p in tokens) if tokens else ""
                matches.append(
                    {
                        "match_pointer": pointer,
                        "container_pointer": _nearest_dashboard_container_pointer(tokens),
                        "value": value,
                    }
                )
            return
        if isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, [*tokens, str(index)])
            return
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, [*tokens, str(key)])

    walk(document, [])
    return matches


def _replace_string_refs(document: Any, old: str, new: str) -> Any:
    if isinstance(document, str):
        return document.replace(old, new) if old in document else document
    if isinstance(document, list):
        return [_replace_string_refs(item, old, new) for item in document]
    if isinstance(document, dict):
        return {key: _replace_string_refs(item, old, new) for key, item in document.items()}
    return document


# Safe CRUD for storage-mode dashboards. No changes to existing views are
# implicit. Universal-JSON invokes this endpoint through the allowlist.
_DASHBOARD_PATH_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
_DASHBOARD_MUTATION_LOCK = threading.RLock()


def _dashboard_manage_validate_path(path: Any) -> str:
    if not isinstance(path, str) or not _DASHBOARD_PATH_RE.fullmatch(path) or "-" not in path or path in {"default", "lovelace"}:
        raise HTTPException(422, "url_path must be a non-reserved slug (3-64 characters, containing a hyphen)")
    return path


def _dashboard_manage_meta(path: str) -> dict[str, Any]:
    meta = _dashboard_find_meta(url_path=path)
    if meta is None:
        raise HTTPException(404, "dashboard_not_found")
    if meta.get("mode", "storage") != "storage":
        raise HTTPException(409, "Only storage-mode dashboards may be modified")
    return meta


def _dashboard_manage_restore(path: str, title: str, config: Any, meta: dict[str, Any]):
    # Best-effort recovery used only after deletion returned an error.
    if _dashboard_find_meta(url_path=path) is None:
        ha_ws_command({"type": "lovelace/dashboards/create", "url_path": path,
                       "title": title, "icon": meta.get("icon") or "mdi:view-dashboard",
                       "show_in_sidebar": bool(meta.get("show_in_sidebar", True)),
                       "require_admin": bool(meta.get("require_admin", False))})
    _save_dashboard(path, config)
    if _read_dashboard(path) != config:
        raise RuntimeError("Dashboard restoration verification mismatch")


@app.post("/ha/dashboard/manage", dependencies=[Depends(authorize)])
def manage_dashboard(request: DashboardManageRequest):
    request = request.model_dump(exclude_unset=True)
    _validate_mdi_icon(request.get("icon"))
    operation = request.get("operation")
    if operation not in {"create", "update", "delete"}:
        raise HTTPException(422, "operation must be create, update or delete")
    path = _dashboard_manage_validate_path(request.get("url_path"))
    with _DASHBOARD_MUTATION_LOCK:
        if operation == "create":
            title = request.get("title")
            config = request.get("config", {"views": []})
            if not isinstance(title, str) or not title.strip() or len(title) > 100:
                raise HTTPException(422, "title must be 1-100 characters")
            if not isinstance(config, dict) or not isinstance(config.get("views"), list):
                raise HTTPException(422, "config must be an object containing views array")
            if _dashboard_find_meta(url_path=path) is not None:
                raise HTTPException(409, "dashboard_path_already_exists")
            command = {"type": "lovelace/dashboards/create", "url_path": path,
                       "title": title.strip(),
                       "icon": request.get("icon") or "mdi:view-dashboard",
                       "show_in_sidebar": request.get("show_in_sidebar", True),
                       "require_admin": request.get("require_admin", False)}
            if not isinstance(command["icon"], str) or not command["icon"].startswith("mdi:"):
                raise HTTPException(422, "icon must be a mdi: icon string")
            if type(command["show_in_sidebar"]) is not bool or type(command["require_admin"]) is not bool:
                raise HTTPException(422, "sidebar/admin flags must be booleans")
            created = False
            try:
                ha_ws_command(command)
                created = True
                meta = _dashboard_manage_meta(path)
                _save_dashboard(path, config)
                verified = _read_dashboard(path)
                if verified != config:
                    raise RuntimeError("New dashboard config verification mismatch")
                result = {"status": "created", "url_path": path, "id": meta.get("id"),
                          "hash": config_hash(verified), "verified": True}
                result["audit_event_id"] = audit_event("dashboard_create", path, "success", result)["event_id"]
                return result
            except Exception as exc:
                # Delete only if this request actually created the dashboard.
                rollback = "not_needed"
                if created or _dashboard_find_meta(url_path=path) is not None:
                    try:
                        meta = _dashboard_find_meta(url_path=path)
                        if meta is not None:
                            ha_ws_command({"type": "lovelace/dashboards/delete", "dashboard_id": meta["id"]})
                        if _dashboard_find_meta(url_path=path) is not None:
                            raise RuntimeError("Creation rollback verification failed")
                        rollback = "verified"
                    except Exception as rollback_exc:
                        rollback = f"failed: {type(rollback_exc).__name__}"
                audit_event("dashboard_create", path, "failed", {"rollback": rollback}, error=exc)
                raise HTTPException(502, {"code": "dashboard_create_failed", "rollback": rollback,
                                          "message": "Dashboard creation failed"}) from None

        meta = _dashboard_manage_meta(path)
        dashboard_id = meta.get("id")
        if dashboard_id is None:
            raise HTTPException(409, "Dashboard has no storage ID")
        old_config = _read_dashboard(path)
        old_hash = config_hash(old_config)
        if request.get("expected_hash") != old_hash:
            raise HTTPException(409, {"code": "dashboard_stale", "current_hash": old_hash})
        backup = backup_json("dashboards", path, {"metadata": meta, "config": old_config})
        if operation == "update":
            title = request.get("title")
            if not isinstance(title, str) or not title.strip() or len(title) > 100:
                raise HTTPException(422, "title must be 1-100 characters")
            cmd = {"type": "lovelace/dashboards/update", "dashboard_id": dashboard_id,
                   "title": title.strip()}
            for key in ("icon", "show_in_sidebar", "require_admin"):
                if key in request:
                    cmd[key] = request[key]
            try:
                ha_ws_command(cmd)
                after = _dashboard_manage_meta(path)
                if after.get("title") != title.strip() or _read_dashboard(path) != old_config:
                    raise RuntimeError("Dashboard metadata update verification failed")
                result = {"status": "updated", "url_path": path, "id": dashboard_id,
                          "verified": True, "backup": str(backup.relative_to(BACKUP_ROOT))}
                result["audit_event_id"] = audit_event("dashboard_update", path, "success", result)["event_id"]
                return result
            except Exception as exc:
                rollback = "failed"
                try:
                    restore = {"type": "lovelace/dashboards/update", "dashboard_id": dashboard_id,
                               "title": meta["title"], "icon": meta.get("icon") or "mdi:view-dashboard",
                               "show_in_sidebar": bool(meta.get("show_in_sidebar", True)),
                               "require_admin": bool(meta.get("require_admin", False))}
                    ha_ws_command(restore)
                    rollback = "verified" if _dashboard_manage_meta(path).get("title") == meta["title"] else "failed"
                except Exception:
                    pass
                audit_event("dashboard_update", path, "failed", {"rollback": rollback}, error=exc)
                raise HTTPException(502, {"code": "dashboard_update_failed", "rollback": rollback}) from exc

        if request.get("confirm_delete") is not True:
            raise HTTPException(403, "confirm_delete=true required")
        try:
            ha_ws_command({"type": "lovelace/dashboards/delete", "dashboard_id": dashboard_id})
            if _dashboard_find_meta(url_path=path) is not None:
                raise RuntimeError("Dashboard still exists after delete")
            result = {"status": "deleted", "url_path": path, "verified": True,
                      "backup": str(backup.relative_to(BACKUP_ROOT))}
            result["audit_event_id"] = audit_event("dashboard_delete", path, "success", result)["event_id"]
            return result
        except Exception as exc:
            rollback = "not_needed"
            try:
                _dashboard_manage_restore(path, str(meta["title"]), old_config, meta)
                rollback = "verified"
            except Exception as rb_exc:
                rollback = f"failed: {type(rb_exc).__name__}"
            audit_event("dashboard_delete", path, "failed", {"rollback": rollback}, error=exc)
            raise HTTPException(502, {"code": "dashboard_delete_failed", "rollback": rollback}) from exc


def _image_dashboard_aliases(target,document=None):
    """Only collapse the standard default/lovelace alias when live config agrees."""
    if target not in {"default","lovelace"}:return [target]
    try:
        other="lovelace" if target=="default" else "default"
        current=document if document is not None else _read_dashboard(target)
        if _dashboard_find_meta(url_path="lovelace") and config_hash(current)==config_hash(_read_dashboard(other)):
            return ["default","lovelace"]
    except (HTTPException,OSError,ValueError,TypeError):pass
    return [target]


class AssistAudioRequest(BaseModel):
    model_config={"extra":"forbid","strict":True}
    operation: Literal["transcribe","synthesize"]
    pipeline_id: str | None=Field(default=None,max_length=128)
    audio_base64: str | None=Field(default=None,max_length=1300000)
    text: str | None=Field(default=None,max_length=400)
    @model_validator(mode="after")
    def valid_speech(self):
        if self.pipeline_id is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}",self.pipeline_id):
            raise ValueError("Exact Assist pipeline ID required")
        if self.operation=="transcribe" and (not self.audio_base64 or self.text is not None):
            raise ValueError("Transcription needs one explicitly supplied WAV")
        if self.operation=="synthesize" and (not self.text or not self.text.strip() or self.audio_base64 is not None):
            raise ValueError("Synthesis needs text only")
        return self

@app.post("/ha/assist-audio",dependencies=[Depends(authorize)])
def assist_audio(request:AssistAudioRequest):
    import base64
    if __package__:
        from .ha_stream import speech,pcm_from_wav,AUDIO_MAX
    else:
        from ha_stream import speech,pcm_from_wav,AUDIO_MAX
    listed=_native_management()._assist_list()
    ident=request.pipeline_id or listed["preferred_pipeline"]
    rows=[row for row in listed["pipelines"] if row["id"]==ident]
    stage="stt" if request.operation=="transcribe" else "tts"
    if len(rows)!=1 or not rows[0].get(stage+"_engine"):raise HTTPException(409,"The selected Assist pipeline has no configured speech engine for this operation")
    pcm=pcm_from_wav(request.audio_base64) if stage=="stt" else None
    result=speech(_ha_stream_slot,ident,stage,text=request.text,pcm=pcm)
    if stage=="stt":
        event=audit_event("assist_transcribe",ident,"success",{"input_bytes":len(pcm),"output_characters":len(result["text"])})
        return {"pipeline_id":ident,"operation":request.operation,"text":_redact_known_secrets(result["text"]),"audit_event_id":event["event_id"],"intent_executed":False}
    # The URL is provided by the actual HA speech pipeline, not the caller.
    # A signed playback URL never leaves the server. No redirects, no URLs
    # to external services, and no response bodies/credentials in errors.
    try:
        if not re.fullmatch(r"/api/tts_proxy/[A-Za-z0-9_.-]{1,256}",result["path"]):raise ValueError
        with _HA_HTTP_CLIENT.stream("GET",HA_URL+result["path"],timeout=25,follow_redirects=False) as response:
            mime=response.headers.get("content-type","").split(";",1)[0].strip().lower()
            if response.status_code!=200 or mime not in {"audio/mpeg","audio/mp3","audio/wav","audio/x-wav","audio/ogg","audio/flac","audio/aac"}:raise ValueError
            out=bytearray();deadline=time.monotonic()+25
            for chunk in response.iter_bytes(chunk_size=16384):
                if len(out)+len(chunk)>AUDIO_MAX or time.monotonic()>deadline:raise ValueError
                out.extend(chunk)
            if not out:raise ValueError
    except Exception:raise HTTPException(502,"Assist audio is unavailable or exceeds the bounded output size; shorten the text") from None
    mime={"audio/mp3":"audio/mpeg","audio/x-wav":"audio/wav"}.get(mime,mime)
    event=audit_event("assist_synthesize",ident,"success",{"output_bytes":len(out),"mime_type":mime})
    return {"pipeline_id":ident,"operation":request.operation,"audio":{"mime_type":mime,"data":base64.b64encode(out).decode("ascii"),"bytes":len(out)},"audit_event_id":event["event_id"],"played_on_device":False}


class ImageReadRequest(BaseModel):
    # Separate from batch and write operations: no generic URL and no cursor.
    model_config = {"extra": "forbid", "strict": True}
    operation: Literal["inventory", "dashboard_sources", "capture", "dashboard_snapshot", "dashboard_render", "go2rtc_snapshot"]
    entity_id: str | None = Field(default=None, max_length=140)
    stream: str | None = Field(default=None,max_length=128)
    dashboard: str | None = Field(default=None, max_length=128)
    pointer: str | None = Field(default=None, max_length=512)
    view: str | None = Field(default=None,max_length=128)
    viewport: Literal["desktop","tablet","mobile"] | None = None
    expected_reference: str | None = Field(default=None, max_length=512)
    width:int|None=Field(default=None,ge=320,le=2560)
    height:int|None=Field(default=None,ge=320,le=1440)
    quality:Literal["compact","standard","detail"]|None=None
    scroll_y:int=Field(default=0,ge=0,le=12000)
    include_sidebar:bool=False
    profile_id:str|None=Field(default=None,pattern=r"^[a-f0-9]{32}$")
    capture_request_id:str|None=Field(default=None,pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def valid_selection(self):
        if __package__:
            from .image_reads import ENTITY, DASHBOARD, valid_asset
        else:
            from image_reads import ENTITY, DASHBOARD, valid_asset
        if self.entity_id is not None and not ENTITY.fullmatch(self.entity_id):
            raise ValueError("Expected camera or image entity ID")
        if self.dashboard is not None and not DASHBOARD.fullmatch(self.dashboard):
            raise ValueError("Expected dashboard URL path (default for overview)")
        if self.expected_reference is not None and not (
                ENTITY.fullmatch(self.expected_reference) or valid_asset(self.expected_reference)):
            raise ValueError("Expected literal image reference from dashboard_sources")
        if (self.viewport is not None or self.width is not None or self.height is not None or self.quality is not None or self.scroll_y or self.include_sidebar) and self.operation!="dashboard_render":raise ValueError("Viewport options only apply to live dashboard rendering")
        if (self.width is None)!=(self.height is None):raise ValueError("Specify both width and height")
        if self.profile_id is not None and self.operation!="dashboard_render":raise ValueError("Profile is only used for live dashboard rendering")
        if self.capture_request_id is not None and self.profile_id is None:raise ValueError("Capture request ID requires a selected profile")
        if self.view is not None and (self.operation not in {"dashboard_sources","dashboard_snapshot","dashboard_render","capture"} or not DASHBOARD.fullmatch(self.view)):
            raise ValueError("Exact dashboard view path required")
        if self.stream is not None:
            from importlib import import_module
            if self.operation!="go2rtc_snapshot" or not import_module((__package__+"." if __package__ else "")+"image_access").STREAM.fullmatch(self.stream):raise ValueError("Exact registered go2rtc stream required")
        selected = {name for name in ("entity_id", "dashboard", "pointer", "expected_reference", "stream")
                    if getattr(self, name) is not None}
        if self.view is not None and "dashboard" not in selected:raise ValueError("View requires a dashboard")
        if self.operation=="go2rtc_snapshot" and selected=={"stream"}:return self
        if self.operation == "inventory" and not selected:
            return self
        if self.operation in {"dashboard_sources", "dashboard_snapshot", "dashboard_render"} and selected == {"dashboard"}:
            return self
        if self.operation == "capture" and selected in ({"entity_id"}, {"dashboard", "pointer", "expected_reference"}):
            return self
        raise ValueError("Invalid image operation selection")


def _dashboard_renderer_status():
    if not getattr(app.state,"renderer_token_scope",None):return False
    try:
        if __package__:
            from . import host_extension_client
        else:
            import host_extension_client
        cfg=host_extension_client.load(BACKUP_ROOT)
        if not cfg or not host_extension_client.secure_render_transport(cfg):return False
        proof=host_extension_client.probe(cfg)
        return bool(proof.get("dashboard_rendering_available") and (not host_extension_client.local_configured(cfg) or (proof.get("dashboard_private_relay") and proof.get("dashboard_security_status")=="isolated")))
    except (HTTPException,OSError,ValueError):return False


@app.post("/ha/images", dependencies=[Depends(authorize)])
def read_images(request: ImageReadRequest,http_request:Request):
    from fastapi.responses import JSONResponse
    if __package__:
        from .image_reads import ImageReadError, SLOTS, read_policy, dashboard_sources, capture_reference, snapshot_record, SNAPSHOT_MAX_AGE
    else:
        from image_reads import ImageReadError, SLOTS, read_policy, dashboard_sources, capture_reference, snapshot_record, SNAPSHOT_MAX_AGE

    if __package__:
        from . import image_access as ia, render_profiles as rp
    else:
        import image_access as ia,render_profiles as rp
    policy_path=BACKUP_ROOT.parent/"image-reads.json";folder=policy_path.parent
    try:
        policy=read_policy(policy_path);scope=ia.read_scope(folder)
        try:go_cfg=ia.load_go2rtc(folder)
        except ImageReadError:go_cfg={}
        if request.operation=="inventory":
            visible={**policy,**ia.visible_scope(scope,go_cfg)}
            renderer=_dashboard_renderer_status()
            picker=getattr(app.state,"renderer_profiles",None);rules=rp.load(folder)
            granted=[]
            if picker and rules:
                rows={r["id"]:r for r in picker() if r.get("supported")}
                for key,rule in rules.items():
                    parts=key.split("/");profile=rows.get(parts[0])
                    if profile and rule["mode"]!="block":granted.append({"profile_id":parts[0],"name":profile["name"],"dashboard":parts[1],"view":parts[2] if len(parts)==3 else None,"mode":rule["mode"],"sidebar":rule["sidebar"]})
            return JSONResponse({"policy":visible,"profile_approvals":granted,"enabled":any(visible.values()) or bool(granted),"dashboard_rendering":renderer,
                                 "browser_capture_supported":False,"browser_sessions":0,"optional_renderer_ready":renderer,
                                 "imported_snapshots":False,"snapshot_max_age_seconds":SNAPSHOT_MAX_AGE},headers={"Cache-Control":"no-store"})
        if request.entity_id is not None and request.entity_id not in policy["entities"]:raise ImageReadError(403,"Image entity not locally approved")
        if request.stream is not None and request.stream not in ia.visible_scope(scope,go_cfg)["go2rtc_streams"]:raise ImageReadError(403,"go2rtc stream not locally approved")
        target=request.dashboard;document=None;aliases=[];view=request.view;generated=False
        profile=None;profile_rule=None;profile_projection=None;approval_key=None;profile_policy_snapshot=None
        if request.profile_id is not None:
            if not http_request.scope.get("ha_gpt_internal_mcp") or not http_request.scope.get("ha_gpt_mcp_actor"):raise ImageReadError(403,"Profile capture requires an authenticated MCP requester")
            profile_rule=rp.rule(folder,request.profile_id,target,view)
            profile_policy_snapshot=rp.load(folder)
            if profile_rule["mode"]=="block" or request.include_sidebar and not profile_rule["sidebar"]:raise ImageReadError(403,"Dashboard profile or sidebar not locally approved")
            picker=getattr(app.state,"renderer_profiles",None)
            if not picker:raise ImageReadError(409,"Profile rendering requires the native HA integration")
            try:profile=picker(request.profile_id)
            except Exception:raise ImageReadError(403,"Selected HA profile unavailable") from None
        category="screenshots" if request.operation in {"dashboard_snapshot","dashboard_render"} else "dashboards"
        if target is not None:
            # Avoid reading arbitrary unapproved dashboard content. The only
            # legacy aliases are default/lovelace, and are verified live.
            possible={target,"default","lovelace"} if target in {"default","lovelace"} else {target}
            scope_category="screenshot_views" if category=="screenshots" else "dashboard_views"
            if profile is None and not any(d in policy[category] for d in possible) and not any(k.split("/",1)[0] in possible for k in scope[scope_category]):raise ImageReadError(403,"Dashboard image reads not locally approved")
            try:document=_read_dashboard(target)
            except HTTPException as exc:
                if _default_dashboard_absent(target,exc) and view is None and (target in policy[category] or profile is not None) and request.operation in {"dashboard_sources","dashboard_render","dashboard_snapshot"}:
                    generated=True
                else:raise ImageReadError(502,"Dashboard configuration unavailable") from None
            aliases=_image_dashboard_aliases(target,document) if document is not None else [target]
            if view is None and request.operation=="capture":
                index=re.match(r"^/views/([0-9]+)/",request.pointer or "")
                if index:
                    row=next((v for v in ia.view_rows(document) if v["index"]==int(index.group(1)) and v["scopable"]),None)
                    if row:view=row["path"]
            if profile is None and not ia.scoped_allowed(policy,scope,category,aliases,view):raise ImageReadError(403,"Dashboard or named view not locally approved; select an approved view")
            if view is not None:
                # Preserve broad legacy rendering of unnamed numeric views;
                # scoped permissions require stable explicit unique paths.
                if request.operation=="dashboard_render" and view.isdecimal() and (profile is not None or any(d in policy[category] for d in aliases)):
                    views=document.get("views",[]) if isinstance(document,dict) else []
                    if not any(view==str(i) or isinstance(v,dict) and v.get("path")==view for i,v in enumerate(views)):raise ImageReadError(404,"Dashboard view not found")
                else:ia.exact_view(document,view)
            if profile is None and request.operation=="dashboard_render" and isinstance(document,dict):
                rows=document.get("views",[])
                if isinstance(rows,list) and rows:
                    candidates=[r for i,r in enumerate(rows) if isinstance(r,dict) and (view is None and i==0 or view is not None and (r.get("path")==view or view==str(i)))]
                    if any(not rp.visible(r,"") for r in candidates):raise ImageReadError(403,"Profile-specific dashboard view requires a locally approved profile")
            if profile is not None:
                meta=_dashboard_find_meta(url_path="lovelace" if target=="default" else target)
                if isinstance(meta,dict) and meta.get("require_admin") and not profile.get("is_admin"):raise ImageReadError(403,"Dashboard requires an administrator profile")
                def inherited_view(path):
                    r=profile_policy_snapshot.get(rp.key(request.profile_id,target,path),profile_rule)
                    return r==profile_rule or r["mode"]=="allow" and (not request.include_sidebar or r["sidebar"])
                projected=rp.project_dashboard(document,view,request.profile_id,inherited_view if view is None else None)
                if projected is None and not generated:raise ImageReadError(403,"Selected profile has no renderable dashboard")
                panels=ha_ws_command({"type":"get_panels"}) or {}
                if not isinstance(panels,dict):raise ImageReadError(502,"Dashboard navigation unavailable")
                selected=set(aliases)|({"lovelace","home"} if target=="default" else {target})
                allowed_panels={}
                for path,panel in panels.items():
                    if not isinstance(path,str) or not isinstance(panel,dict):continue
                    if panel.get("require_admin") is True and not profile.get("is_admin"):continue
                    if path not in selected and not request.include_sidebar:continue
                    p={k:panel[k] for k in ("component_name","icon","title","url_path","require_admin","default_visible","show_in_sidebar","config_panel_domain") if k in panel}
                    p["config"]={k:v for k,v in (panel.get("config") or {}).items() if k in {"mode","url_path","resource_mode"} and isinstance(v,str)} if path in selected and isinstance(panel.get("config"),dict) else {}
                    if path in selected:p["require_admin"]=False # Authorization enforced above; browser has an actual read-only identity.
                    allowed_panels[path]=p
                if not any(k in selected for k in allowed_panels):raise ImageReadError(403,"Selected dashboard is not available in profile navigation")
                frontend={k:v for k,v in profile.get("frontend_data",{}).items() if k!="sidebar" or request.include_sidebar}
                profile_projection={"user":{"id":profile["id"],"name":profile["name"],"is_admin":bool(profile["is_admin"])},"dashboard":target,"aliases":sorted(selected),"dashboard_config":projected,"panels":allowed_panels,"frontend_data":frontend}
                if len(json.dumps(profile_projection,ensure_ascii=True).encode())>300*1024:raise ImageReadError(413,"Profile projection exceeds the renderer limit")
        if not SLOTS.acquire(blocking=False):raise ImageReadError(429,"Image reads busy; retry later")
        def unchanged():
            if profile is not None:
                if rp.load(folder)!=profile_policy_snapshot or rp.rule(folder,request.profile_id,target,view)!=profile_rule or picker(request.profile_id)!=profile:raise ImageReadError(409,"Dashboard profile changed during capture")
            if read_policy(policy_path)!=policy or ia.read_scope(folder)!=scope:raise ImageReadError(409,"Image permission changed during capture")
            if generated:
                try:_read_dashboard(target)
                except HTTPException as exc:
                    if not _default_dashboard_absent(target,exc):raise ImageReadError(409,"Dashboard availability changed during capture") from None
                else:raise ImageReadError(409,"Dashboard changed during capture")
            if target is not None and document is not None and config_hash(_read_dashboard(target))!=config_hash(document):raise ImageReadError(409,"Dashboard changed during capture")
            if target is not None and document is not None and _image_dashboard_aliases(target,document)!=aliases:raise ImageReadError(409,"Dashboard identity changed during capture")
            if request.stream is not None and ia.load_go2rtc(folder)!=go_cfg:raise ImageReadError(409,"go2rtc connection changed during capture")
        try:
            if request.operation=="go2rtc_snapshot":
                image_target="go2rtc:"+request.stream
                audit_event("image_read",image_target,"dispatching",{"source":"go2rtc_still"},durable=True)
                try:image=ia.capture_go2rtc(go_cfg,request.stream);unchanged()
                except Exception:audit_event("image_read",image_target,"failed",{"reason":"snapshot_unavailable"},durable=True);raise
                event=audit_event("image_read",image_target,"success",{"source":"go2rtc_still",**{k:image[k] for k in ("mime_type","width","height","bytes")}},durable=True)
                return JSONResponse({"image":image,"source":image_target,"source_type":"go2rtc_still","audit_event_id":event["event_id"],"retrieved_at":event["timestamp"],"capture_timestamp_known":False},headers={"Cache-Control":"no-store"})
            if request.operation=="dashboard_render":
                if __package__:
                    from . import host_extension_client
                    from .image_reads import normalize
                else:
                    import host_extension_client
                    from image_reads import normalize
                viewport=request.viewport or "desktop"
                provider=getattr(app.state,"renderer_token_scope",None)
                if not provider:raise ImageReadError(409,"Configure the optional dashboard renderer first")
                cfg=host_extension_client.load(BACKUP_ROOT)
                if not cfg or not host_extension_client.secure_render_transport(cfg):raise ImageReadError(409,"Optional dashboard renderer not configured")
                proof=host_extension_client.probe(cfg)
                if not proof.get("dashboard_rendering_available"):raise ImageReadError(409,"Optional dashboard renderer not configured or security prerequisites unavailable")
                if host_extension_client.local_configured(cfg) and (not proof.get("dashboard_private_relay") or proof.get("dashboard_security_status")!="isolated"):raise ImageReadError(409,"Update the renderer or resolve its security prerequisites")
                if profile is None and not any(d in policy["screenshots"] for d in aliases):
                    if target=="default" and "lovelace" not in aliases:raise ImageReadError(409,"Use an exact named dashboard for individually scoped rendering")
                    if not proof.get("dashboard_view_scope"):raise ImageReadError(409,"Update the renderer before rendering an individually approved view")
                meta=_dashboard_find_meta(url_path="lovelace" if target=="default" else target)
                if isinstance(meta,dict) and meta.get("require_admin") is True and profile is None:raise ImageReadError(403,"Administrator-only dashboards require a locally approved administrator profile")
                viewport=request.viewport or "desktop"
                if request.include_sidebar and profile is None:raise ImageReadError(403,"Sidebar image access must be explicitly permitted for a profile")
                if profile is not None and not proof.get("dashboard_profiles"):raise ImageReadError(409,"Update the renderer for profile capture")
                options={}
                if proof.get("dashboard_viewport_options"):
                    options={"quality":request.quality or "standard","scroll_y":request.scroll_y,"include_sidebar":request.include_sidebar}
                    if request.width is not None:options.update(width=request.width,height=request.height)
                elif request.width is not None or request.scroll_y or request.quality is not None:raise ImageReadError(409,"Update the dashboard renderer for viewport options")
                if profile is not None and profile_rule["mode"]=="confirm":
                    manager=getattr(app.state,"critical_policy",None)
                    if manager is None:raise ImageReadError(503,"Local approval policy unavailable")
                    request_id=request.capture_request_id or secrets.token_hex(16)
                    actor=http_request.scope["ha_gpt_mcp_actor"]
                    server=instance_settings["MCP_SERVER_ID"]
                    exact={**request.model_dump(exclude={"capture_request_id"}),"profile_revision":profile_rule["revision"],"profile_hash":config_hash(profile_projection)}
                    changes=[{"group":"security","kind":"dashboard_profile_render","object_name":target+("/"+view if view else "")+" · "+profile["name"],"profile_id":profile["id"],"dashboard":target,"view":view,"policy_revision":profile_rule["revision"],"include_sidebar":request.include_sidebar}]
                    approval=manager.check(server,actor,request_id,"image_read",exact,changes)
                    if approval["state"]!="approved":raise HTTPException(409,{"status":"admin_approval_required" if approval["state"]=="pending" else "capture_"+approval["state"],"approval_id":approval["id"],"capture_request_id":request_id,"note":"Approve the exact capture in HA MCP Forge, then retry with the same capture_request_id." if approval["state"]=="pending" else "Start a new capture request if appropriate."})
                    if not manager.claim(server,actor,request_id,"image_read",exact,changes):raise ImageReadError(403,"Profile capture authorization changed")
                    approval_key=approval["id"]
                audit_event("image_read",target,"dispatching",{"source":"live_dashboard_render","view":view,"profile":profile["name"] if profile else None},durable=True)
                try:
                    language_picker=getattr(app.state,"renderer_language",None)
                    language=profile["language"] if profile else language_picker() if proof.get("dashboard_locale") and language_picker else None
                    name_picker=getattr(app.state,"renderer_display_name",None)
                    display_name=profile["name"] if profile else name_picker() if proof.get("dashboard_display_name") and name_picker else None
                    templates=ia.approved_render_templates(profile_projection["dashboard_config"] if profile_projection is not None else document,None if profile_projection is not None else view,extended=proof.get("dashboard_extended_templates") is True) if proof.get("dashboard_templates") else None
                    if profile_projection is not None:options["profile"]=profile_projection
                    with provider() as token:raw,render_meta=host_extension_client.render_dashboard(cfg,target,view,token,viewport,ha_origin=HA_URL,language=language,display_name=display_name,approved_templates=templates,render_options=options,with_meta=True)
                    image=normalize(raw,"image/jpeg",max_edge=1280 if request.quality=="compact" else 2560);unchanged()
                    event=audit_event("image_read",target,"success",{"source":"live_dashboard_render","view":view,"profile":profile["name"] if profile else None,**{k:image[k] for k in ("mime_type","width","height","bytes")}},durable=True)
                    if approval_key:manager.record_outcome(approval_key,"confirmed",event["event_id"])
                except Exception:
                    event=audit_event("image_read",target,"failed",{"reason":"renderer_unavailable"},durable=True)
                    if approval_key:manager.record_outcome(approval_key,"failed",event.get("event_id"))
                    raise
                partial=any(render_meta.get(key,0)>0 for key in ("pending_indicators","map_tiles_incomplete","templates_denied","templates_pending","history_failed","history_pending"))
                return JSONResponse({"image":image,"source":target,"source_type":"live_dashboard_render","view":view,"capture_timestamp_known":True,"audit_event_id":event["event_id"],"retrieved_at":event["timestamp"],"viewport":viewport,**render_meta,**({"capture_status":"partial"} if partial else {}),**({"profile":{"id":profile["id"],"name":profile["name"],"is_admin":profile["is_admin"]},"sidebar":request.include_sidebar} if profile else {}),"note":"Actual visible dashboard content cropped from a read-only browser. External resources and unsupported custom-card requests are blocked."},headers={"Cache-Control":"no-store"})
            if request.operation=="dashboard_snapshot":
                audit_event("image_read",target,"dispatching",{"source":"imported_dashboard_snapshot","view":view},durable=True)
                try:
                    for d in [target,*[a for a in aliases if a!=target]]:
                        try:image,imported_at=ia.view_snapshot(folder,d+"/"+view) if view is not None else snapshot_record(folder,d);break
                        except ImageReadError as exc:
                            if exc.status!=404:raise
                    else:raise ImageReadError(404,"No imported dashboard or view snapshot")
                    unchanged()
                    event=audit_event("image_read",target,"success",{"source":"imported_dashboard_snapshot","view":view,"imported_at":imported_at,**{k:image[k] for k in ("mime_type","width","height","bytes")}},durable=True)
                except Exception:audit_event("image_read",target,"failed",{"reason":"snapshot_unavailable"},durable=True);raise
                return JSONResponse({"image":image,"source":target,"view":view,"source_type":"imported_dashboard_snapshot","imported_at":imported_at,"capture_timestamp_known":False,"audit_event_id":event["event_id"],"retrieved_at":event["timestamp"]},headers={"Cache-Control":"no-store"})
            if target is not None:
                if generated and request.operation=="dashboard_sources":
                    unchanged();return JSONResponse({"sources":[],"truncated":False,"generated":True},headers={"Cache-Control":"no-store"})
                sources=ia.sources_for_view(document,policy,view) if view is not None else dashboard_sources(document,policy)
                if request.operation=="dashboard_sources":
                    unchanged();return JSONResponse(sources,headers={"Cache-Control":"no-store"})
                row=next((row for row in sources["sources"] if row["pointer"]==request.pointer),None)
                if not row or not row["allowed"]:raise ImageReadError(403,"Dashboard image reference unavailable or not locally approved")
                ref=row["reference"]
                if ref!=request.expected_reference:raise ImageReadError(409,"Dashboard reference changed; inspect dashboard_sources again")
                audit_target=target+":"+request.pointer
            else:ref=request.entity_id;audit_target=ref
            audit_event("image_read",audit_target,"dispatching",{"source":"dashboard" if target else "entity"},durable=True)
            try:
                image=capture_reference(ref,CONFIG_ROOT,_HA_HTTP_CLIENT,HA_URL);unchanged()
                event=audit_event("image_read",audit_target,"success",{k:image[k] for k in ("mime_type","width","height","bytes")},durable=True)
            except Exception:audit_event("image_read",audit_target,"failed",{"reason":"capture_or_validation_failed"},durable=True);raise
            return JSONResponse({"image":image,"source":audit_target,"audit_event_id":event["event_id"],"retrieved_at":event["timestamp"],"capture_timestamp_known":False},headers={"Cache-Control":"no-store"})
        finally:SLOTS.release()
    except ImageReadError as exc:raise HTTPException(exc.status,str(exc)) from None


@app.get("/ha/dashboards", dependencies=[Depends(authorize)])
def list_dashboards():
    # Kept for backwards compatibility. The GPT schema can use /ha/dashboard?mode=list.
    return _dashboard_listing()


@app.get("/ha/dashboard", dependencies=[Depends(authorize)])
def get_dashboard(
    mode: Literal["list", "get", "search", "fragment", "resources", "resource_audit"] = Query("get"),
    url_path: str = Query("default"),
    q: str | None = Query(None),
    pointer: str | None = Query(None),
    max_matches: int | None = Query(None, ge=1),
    summary_only: bool = Query(False),
):
    if mode == "list":
        return _dashboard_listing()
    if mode == "resource_audit":
        return _dashboard_resource_audit()
    if mode == "resources":
        resources = _dashboard_resource_list()
        if not isinstance(resources, list):
            raise HTTPException(502, "Unexpected Lovelace resource response")
        return {"mode": "resources", "resources": _integration_result_redact(resources), "count": len(resources)}

    config = _read_dashboard(url_path)
    dashboard_hash = config_hash(config)

    if mode == "search":
        if not q:
            raise HTTPException(400, "q is required for mode=search")
        matches = _find_json_string_refs(config, q, max_matches=max_matches)
        # Include each unique editing container once, not the full dashboard.
        containers: dict[str, Any] = {}
        if not summary_only:
            for match in matches:
                container_pointer = match["container_pointer"]
                if container_pointer and container_pointer not in containers:
                    containers[container_pointer] = _json_pointer_get(config, container_pointer)
        return {
            "mode": "search",
            "url_path": url_path,
            "hash": dashboard_hash,
            "query": q,
            "matches": matches,
            "containers": [
                {"pointer": ptr, "fragment": fragment}
                for ptr, fragment in containers.items()
            ],
        }

    if mode == "fragment":
        if pointer is None:
            raise HTTPException(400, "pointer is required for mode=fragment")
        return {
            "mode": "fragment",
            "url_path": url_path,
            "hash": dashboard_hash,
            "pointer": pointer,
            "fragment": _json_pointer_get(config, pointer),
        }

    return {
        "mode": "get",
        "url_path": url_path,
        "hash": dashboard_hash,
        "config": config,
    }


@app.post("/ha/dashboard/patch", dependencies=[Depends(authorize)])
def patch_dashboard(request: DashboardPatchRequest):
    with _DASHBOARD_MUTATION_LOCK:
        return _patch_dashboard_locked(request)


def _patch_dashboard_locked(request: DashboardPatchRequest):
    current = _read_dashboard(request.url_path)
    current_hash = config_hash(current)

    if request.expected_dashboard_hash and request.expected_dashboard_hash != current_hash:
        exc = HTTPException(
            409,
            {
                "message": "Dashboard changed since it was read",
                "current_hash": current_hash,
                "expected_hash": request.expected_dashboard_hash,
            },
        )
        audit_event("dashboard_patch", request.url_path, "failed", error=exc)
        raise exc

    if request.mode == "fragment":
        if request.pointer is None:
            raise HTTPException(400, "pointer is required for fragment patch")
        if request.old_fragment is None and request.new_fragment is None:
            raise HTTPException(400, "old_fragment/new_fragment are required")
        current_fragment = _json_pointer_get(current, request.pointer)
        if current_fragment != request.old_fragment:
            exc = HTTPException(
                409,
                {
                    "message": "Dashboard fragment changed since it was read",
                    "current_hash": current_hash,
                    "pointer": request.pointer,
                },
            )
            audit_event("dashboard_fragment_patch", request.url_path, "failed", error=exc)
            raise exc
        desired = _json_pointer_set(current, request.pointer, request.new_fragment)
        audit_action = "dashboard_fragment_patch"
        diff_name = f"dashboard:{request.url_path}:{request.pointer}"
    else:
        if request.old_config is None or request.new_config is None:
            raise HTTPException(400, "old_config/new_config are required for full patch")
        if current != request.old_config:
            exc = HTTPException(
                409,
                {
                    "message": "Dashboard changed since it was read. Read it again before patching.",
                    "current_hash": current_hash,
                    "provided_old_hash": config_hash(request.old_config),
                },
            )
            audit_event("dashboard_patch", request.url_path, "failed", error=exc)
            raise exc
        desired = request.new_config
        audit_action = "dashboard_patch"
        diff_name = f"dashboard:{request.url_path}"

    backup = backup_json("dashboards", request.url_path, current)
    attempted_save = False
    diff = _json_diff(current, desired, diff_name)

    try:
        attempted_save = True
        _save_dashboard(request.url_path, desired)
        verified = _read_dashboard(request.url_path)
        if verified != desired:
            raise RuntimeError("Dashboard verification mismatch after save")
    except Exception as exc:
        rollback_status = "not_needed"
        rollback_error = None
        if attempted_save:
            try:
                after_failure = _read_dashboard(request.url_path)
                if after_failure != current:
                    _save_dashboard(request.url_path, current)
                    rollback_verified = _read_dashboard(request.url_path)
                    if rollback_verified != current:
                        raise RuntimeError("Rollback verification mismatch")
                    rollback_status = "completed"
            except Exception as rb_exc:
                rollback_status = "failed"
                rollback_error = type(rb_exc).__name__

        http_exc = HTTPException(
            502,
            {
                "message": "Dashboard update failed",
                "error": type(exc).__name__,
                "rollback": rollback_status,
                "rollback_error": rollback_error,
                "backup": str(backup.relative_to(BACKUP_ROOT)),
            },
        )
        audit_event(
            audit_action,
            request.url_path,
            "failed",
            {
                "pointer": request.pointer,
                "backup": str(backup.relative_to(BACKUP_ROOT)),
                "old_hash": current_hash,
                "attempted_hash": config_hash(desired),
                "rollback": rollback_status,
            },
            error=http_exc,
            diff=diff,
        )
        raise http_exc

    audit = audit_event(
        audit_action,
        request.url_path,
        "success",
        {
            "pointer": request.pointer,
            "backup": str(backup.relative_to(BACKUP_ROOT)),
            "old_hash": current_hash,
            "new_hash": config_hash(verified),
            "verified": True,
        },
        diff=diff,
    )

    return {
        "status": "changed",
        "mode": request.mode,
        "url_path": request.url_path,
        "pointer": request.pointer,
        "backup": str(backup.relative_to(BACKUP_ROOT)),
        "old_hash": current_hash,
        "new_hash": config_hash(verified),
        "verified": True,
        "audit_event_id": audit["event_id"],
    }


# -----------------------------------------------------------------------------
# HELPER / CONFIG-ENTRY REFERENCES
# -----------------------------------------------------------------------------


def _validate_entity_id_text(entity_id: str):
    # Home Assistant domains are integration-style slugs and must not be
    # numeric. This deliberately rejects decimal-looking strings such as
    # ``0.4`` before they can ever be treated as entity IDs.
    if not re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z0-9_]+", entity_id):
        raise HTTPException(400, f"Invalid entity_id: {entity_id}")


def _require_registered_entity(entity_id: str, field_name: str = "entity_id") -> dict[str, Any]:
    # Syntax alone is not sufficient: strings such as ``ns.aktiv`` may occur
    # legitimately inside Jinja templates. Public helper-reference operations
    # therefore only accept IDs that really exist in HA's Entity Registry.
    entry = _try_get_registry_entry(entity_id)
    if entry is None:
        raise HTTPException(404, f"{field_name} is not present in the Home Assistant Entity Registry: {entity_id}")
    return entry


def _helper_config_entries() -> list[dict[str, Any]]:
    entries = ha_ws_command({"type": "config_entries/get", "type_filter": ["helper"]})
    if not isinstance(entries, list):
        raise HTTPException(502, "Invalid helper registry response")
    return entries


def _flow_paths(kind: str, flow_id: str | None = None) -> str:
    if kind == "options":
        base = "/api/config/config_entries/options/flow"
    elif kind == "reconfigure":
        base = "/api/config/config_entries/flow"
    else:
        raise ValueError(kind)
    return base if flow_id is None else f"{base}/{quote(flow_id, safe='')}"


def _abort_flow(kind: str, flow_id: str | None):
    if not flow_id:
        return
    try:
        ha_request("DELETE", _flow_paths(kind, flow_id))
    except Exception:
        pass


def _init_helper_flow(entry: dict[str, Any], kind: str) -> dict[str, Any]:
    if kind == "options":
        return ha_request(
            "POST",
            _flow_paths(kind),
            {"handler": entry["entry_id"]},
        )
    return ha_request(
        "POST",
        _flow_paths(kind),
        {"handler": entry["domain"], "entry_id": entry["entry_id"]},
    )


def _flow_field_value(field: dict[str, Any]) -> tuple[bool, Any]:
    if "default" in field:
        return True, field.get("default")
    description = field.get("description")
    if isinstance(description, dict) and "suggested_value" in description:
        return True, description.get("suggested_value")
    return False, None


def _is_entity_selector(field: dict[str, Any]) -> bool:
    selector = field.get("selector")
    return isinstance(selector, dict) and "entity" in selector


def _is_template_selector(field: dict[str, Any]) -> bool:
    selector = field.get("selector")
    return isinstance(selector, dict) and "template" in selector


def _entity_token_pattern(entity_id: str) -> re.Pattern[str]:
    # Match an exact entity-id token inside template text without treating
    # longer IDs such as sensor.foo_bar as references to sensor.foo. A dot
    # is intentionally allowed as a boundary so states.sensor.foo.state is
    # detected and can be migrated safely.
    return re.compile(rf"(?<![a-z0-9_]){re.escape(entity_id)}(?![a-z0-9_])")


def _template_ref_count(value: Any, entity_id: str) -> int:
    if not isinstance(value, str):
        return 0
    return len(_entity_token_pattern(entity_id).findall(value))


def _replace_template_refs(value: Any, old: str, new: str) -> Any:
    if not isinstance(value, str):
        return value
    return _entity_token_pattern(old).sub(new, value)


def _contains_exact_ref(value: Any, entity_id: str) -> bool:
    # Entity selectors store entity IDs as discrete values. Keep equality
    # semantics here; embedded template references are handled separately.
    if isinstance(value, str):
        return value == entity_id
    if isinstance(value, list):
        return any(_contains_exact_ref(item, entity_id) for item in value)
    if isinstance(value, dict):
        return any(_contains_exact_ref(item, entity_id) for item in value.values())
    return False


def _contains_entity_token(value: Any, entity_id: str) -> bool:
    # Conservative detector used only to flag non-whitelisted fields as
    # unsupported migration blockers. It understands exact entity-id tokens
    # embedded in strings but does not make those fields writable.
    if isinstance(value, str):
        return bool(_entity_token_pattern(entity_id).search(value))
    if isinstance(value, list):
        return any(_contains_entity_token(item, entity_id) for item in value)
    if isinstance(value, dict):
        return any(_contains_entity_token(item, entity_id) for item in value.values())
    return False


def _replace_exact_ref(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list):
        return [_replace_exact_ref(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_exact_ref(item, old, new) for key, item in value.items()}
    return value


def _describe_helper_flow(entry: dict[str, Any], kind: str, flow: dict[str, Any], entity_id: str) -> dict[str, Any]:
    descriptor: dict[str, Any] = {
        "entry_id": entry.get("entry_id"),
        "domain": entry.get("domain"),
        "title": entry.get("title"),
        "kind": kind,
        "flow_id": flow.get("flow_id"),
        "flow_type": flow.get("type"),
        "step_id": flow.get("step_id"),
        "safe_fields": [],
        "unsupported_reasons": [],
        "current_payload": {},
    }

    if flow.get("type") != "form":
        if entity_id in json.dumps(flow, ensure_ascii=False):
            descriptor["unsupported_reasons"].append("Reference exists outside a simple form")
        return descriptor

    fields = flow.get("data_schema") or []
    if not isinstance(fields, list):
        descriptor["unsupported_reasons"].append("Unexpected data_schema format")
        return descriptor

    safe_match_count = 0
    for field in fields:
        if not isinstance(field, dict) or not field.get("name"):
            continue
        has_value, value = _flow_field_value(field)
        if field.get("required") and not has_value:
            descriptor["unsupported_reasons"].append(
                f"Required field {field.get('name')} has no recoverable current value"
            )
        if has_value:
            descriptor["current_payload"][field["name"]] = value
        if not has_value:
            continue

        if _is_entity_selector(field) and _contains_exact_ref(value, entity_id):
            safe_match_count += 1
            descriptor["safe_fields"].append(
                {
                    "name": field["name"],
                    "value": value,
                    "selector": field.get("selector"),
                    "match_type": "entity_selector",
                    "occurrences": 1,
                }
            )
            continue

        # Template helpers keep Jinja templates as strings inside the helper
        # config-entry options. The official options/reconfigure flow exposes
        # those values with a TemplateSelector. Treat only exact entity-id
        # tokens inside those fields as safely writable.
        if _is_template_selector(field):
            occurrences = _template_ref_count(value, entity_id)
            if occurrences:
                safe_match_count += 1
                descriptor["safe_fields"].append(
                    {
                        "name": field["name"],
                        "value": value,
                        "selector": field.get("selector"),
                        "match_type": "template_string",
                        "occurrences": occurrences,
                    }
                )
            continue

        if _contains_entity_token(value, entity_id):
            descriptor["unsupported_reasons"].append(
                f"Field {field.get('name')} contains the entity but is neither an entity nor template selector"
            )

    descriptor["safe"] = bool(descriptor["safe_fields"]) and not descriptor["unsupported_reasons"]
    return descriptor


def _scan_helper_references(entity_id: str, config_entry_ids: list[str] | None = None) -> dict[str, Any]:
    _validate_entity_id_text(entity_id)
    allowed_ids = set(config_entry_ids or [])
    entries = _helper_config_entries()
    if allowed_ids:
        entries = [entry for entry in entries if entry.get("entry_id") in allowed_ids]

    references: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    inspected = 0

    for entry in entries:
        kinds: list[str] = []
        if entry.get("supports_options"):
            kinds.append("options")
        if entry.get("supports_reconfigure"):
            kinds.append("reconfigure")
        for kind in kinds:
            flow = None
            flow_id = None
            try:
                flow = _init_helper_flow(entry, kind)
                flow_id = flow.get("flow_id") if isinstance(flow, dict) else None
                inspected += 1
                desc = _describe_helper_flow(entry, kind, flow, entity_id)
                if desc.get("safe_fields"):
                    references.append(desc)
                elif any("contains the entity" in reason for reason in desc.get("unsupported_reasons", [])):
                    unsupported.append(desc)
            except Exception as exc:
                # A flow that cannot even be inspected is not automatically a reference.
                # Report it separately so a full migration can choose to stop conservatively.
                unsupported.append(
                    {
                        "entry_id": entry.get("entry_id"),
                        "domain": entry.get("domain"),
                        "title": entry.get("title"),
                        "kind": kind,
                        "inspection_error": type(exc).__name__,
                        "possible_reference": False,
                    }
                )
            finally:
                _abort_flow(kind, flow_id)

    # Only unsupported entries known to contain the entity are migration blockers.
    blocking_unsupported = [
        item for item in unsupported if item.get("possible_reference", True)
    ]
    return {
        "entity_id": entity_id,
        "helper_entries": len(entries),
        "flows_inspected": inspected,
        "references": references,
        "unsupported": blocking_unsupported,
        "inspection_warnings": [
            item for item in unsupported if not item.get("possible_reference", True)
        ],
    }


def _submit_helper_reference_change(
    entry: dict[str, Any], kind: str, old: str, new: str
) -> dict[str, Any]:
    flow = _init_helper_flow(entry, kind)
    flow_id = flow.get("flow_id") if isinstance(flow, dict) else None
    desc = _describe_helper_flow(entry, kind, flow, old)
    if not desc.get("safe"):
        _abort_flow(kind, flow_id)
        raise HTTPException(
            409,
            {
                "message": "Helper reference is not safely writable through its HA flow",
                "descriptor": desc,
            },
        )

    payload = dict(desc["current_payload"])
    changed_fields = []
    for match in desc["safe_fields"]:
        field_name = match["name"]
        if match.get("match_type") == "template_string":
            payload[field_name] = _replace_template_refs(payload[field_name], old, new)
        else:
            payload[field_name] = _replace_exact_ref(payload[field_name], old, new)
        changed_fields.append(field_name)

    result = ha_request("POST", _flow_paths(kind, flow_id), payload)
    if not isinstance(result, dict) or result.get("type") != "create_entry":
        _abort_flow(kind, result.get("flow_id") if isinstance(result, dict) else flow_id)
        raise HTTPException(
            409,
            {
                "message": "Helper flow requires additional steps; automatic mutation refused",
                "result": result,
            },
        )
    return {
        "descriptor": desc,
        "before_payload": desc["current_payload"],
        "after_payload": payload,
        "fields": changed_fields,
    }


def _verify_helper_reference(entry: dict[str, Any], kind: str, old: str, new: str):
    verify_flow = _init_helper_flow(entry, kind)
    verify_id = verify_flow.get("flow_id") if isinstance(verify_flow, dict) else None
    try:
        old_desc = _describe_helper_flow(entry, kind, verify_flow, old)
        new_desc = _describe_helper_flow(entry, kind, verify_flow, new)
        if old_desc.get("safe_fields") or not new_desc.get("safe_fields"):
            raise RuntimeError("Helper reference verification failed")
    finally:
        _abort_flow(kind, verify_id)


def _replace_helper_reference_once(entry: dict[str, Any], kind: str, old: str, new: str) -> dict[str, Any]:
    backup: Path | None = None
    mutation: dict[str, Any] | None = None
    try:
        # First inspect without committing so the backup contains the exact editable values.
        preview = _init_helper_flow(entry, kind)
        preview_id = preview.get("flow_id") if isinstance(preview, dict) else None
        try:
            desc = _describe_helper_flow(entry, kind, preview, old)
        finally:
            _abort_flow(kind, preview_id)
        if not desc.get("safe"):
            raise HTTPException(
                409,
                {
                    "message": "Helper reference is not safely writable through its HA flow",
                    "descriptor": desc,
                },
            )
        backup = backup_json(
            "helper_flows",
            f"{entry['entry_id']}-{kind}",
            {"entry": entry, "descriptor": desc, "payload": desc["current_payload"]},
        )

        mutation = _submit_helper_reference_change(entry, kind, old, new)
        _verify_helper_reference(entry, kind, old, new)
    except Exception as exc:
        # If the official flow already committed, immediately restore the old value
        # through the same official flow. This prevents an untracked partial helper change.
        rollback_status = "not_needed"
        rollback_error = None
        if mutation is not None:
            try:
                _submit_helper_reference_change(entry, kind, new, old)
                _verify_helper_reference(entry, kind, new, old)
                rollback_status = "completed"
            except Exception as rb_exc:
                rollback_status = "failed"
                rollback_error = type(rb_exc).__name__
        if rollback_status != "not_needed":
            raise HTTPException(
                502,
                {
                    "message": "Helper reference update failed after commit",
                    "error": type(exc).__name__,
                    "rollback": rollback_status,
                    "rollback_error": rollback_error,
                    "backup": str(backup.relative_to(BACKUP_ROOT)) if backup else None,
                },
            )
        raise

    return {
        "entry_id": entry["entry_id"],
        "domain": entry.get("domain"),
        "title": entry.get("title"),
        "kind": kind,
        "fields": mutation["fields"],
        "backup": str(backup.relative_to(BACKUP_ROOT)) if backup else None,
        "before_payload": mutation["before_payload"],
        "after_payload": mutation["after_payload"],
    }


def _replace_helper_references(
    old: str,
    new: str,
    config_entry_ids: list[str] | None = None,
) -> dict[str, Any]:
    scan = _scan_helper_references(old, config_entry_ids)
    if scan["unsupported"]:
        raise HTTPException(
            409,
            {
                "message": "Unsupported helper/config-entry references found; no changes made",
                "unsupported": scan["unsupported"],
            },
        )

    entries_by_id = {entry["entry_id"]: entry for entry in _helper_config_entries()}
    changed: list[dict[str, Any]] = []
    try:
        for ref in scan["references"]:
            entry = entries_by_id.get(ref["entry_id"])
            if not entry:
                raise RuntimeError(f"Helper config entry disappeared: {ref['entry_id']}")
            changed.append(_replace_helper_reference_once(entry, ref["kind"], old, new))
    except Exception as exc:
        rollback = []
        for item in reversed(changed):
            entry = entries_by_id.get(item["entry_id"])
            if not entry:
                rollback.append({"entry_id": item["entry_id"], "status": "missing"})
                continue
            try:
                _replace_helper_reference_once(entry, item["kind"], new, old)
                rollback.append({"entry_id": item["entry_id"], "status": "rolled_back"})
            except Exception as rb_exc:
                rollback.append(
                    {"entry_id": item["entry_id"], "status": "rollback_failed", "error": type(rb_exc).__name__}
                )
        raise HTTPException(
            502,
            {"message": "Helper reference update failed", "error": type(exc).__name__, "rollback": rollback},
        )

    verification = _scan_helper_references(old, [item["entry_id"] for item in changed] or config_entry_ids)
    if verification["references"] or verification["unsupported"]:
        raise HTTPException(502, "Helper reference verification found remaining old references")

    return {"old_entity_id": old, "new_entity_id": new, "changes": changed, "verified": True}


@app.post("/ha/helper-references", dependencies=[Depends(authorize)])
def manage_helper_references(request: HelperReferenceRequest):
    _validate_entity_id_text(request.old_entity_id)

    # Public scans must start from a real Registry entity. This prevents
    # template-local values (for example ns.aktiv) from being misclassified as
    # Home Assistant entity IDs merely because they contain a dot. Internal
    # migration verification still uses _scan_helper_references directly after
    # the old Registry ID has deliberately been renamed away.
    _require_registered_entity(request.old_entity_id, "old_entity_id")

    if request.action == "scan":
        return _scan_helper_references(request.old_entity_id, request.config_entry_ids)

    if not request.new_entity_id:
        raise HTTPException(400, "new_entity_id is required for action=replace")
    _validate_entity_id_text(request.new_entity_id)
    if request.new_entity_id == request.old_entity_id:
        raise HTTPException(400, "old_entity_id and new_entity_id must differ")

    # A standalone replacement is only safe when the destination already
    # exists. Complete entity-ID migration is the intentional exception: it
    # renames the Registry entry first and then calls the private replacement
    # routine directly, so the old ID can be absent while the new ID exists.
    _require_registered_entity(request.new_entity_id, "new_entity_id")

    try:
        result = _replace_helper_references(
            request.old_entity_id,
            request.new_entity_id,
            request.config_entry_ids,
        )
        audit = audit_event(
            "helper_references_replace",
            request.old_entity_id,
            "success",
            result,
            diff=_json_diff(
                {"entity_id": request.old_entity_id, "changes": [x.get("before_payload") for x in result["changes"]]},
                {"entity_id": request.new_entity_id, "changes": [x.get("after_payload") for x in result["changes"]]},
                "helper-references",
            ),
        )
        result["audit_event_id"] = audit["event_id"]
        return result
    except Exception as exc:
        audit_event(
            "helper_references_replace",
            request.old_entity_id,
            "failed",
            {"new_entity_id": request.new_entity_id},
            error=exc,
        )
        raise




# -----------------------------------------------------------------------------
# CONTROLLED STORAGE / PLUGIN ADAPTERS
# -----------------------------------------------------------------------------

NATIVE_HELPER_DOMAINS = {
    "input_boolean",
    "input_number",
    "input_select",
    "input_text",
    "input_datetime",
    "input_button",
    "counter",
    "timer",
    "zone",
}

# Known StorageCollection fields for discovery. The official HA schema
# validates additional fields; routing and identity are reserved locally.
NATIVE_HELPER_CREATE_FIELDS: dict[str, set[str]] = {
    "input_boolean": {"name", "initial", "icon"},
    "input_number": {"name", "min", "max", "initial", "step", "icon", "unit_of_measurement", "mode"},
    "input_select": {"name", "options", "initial", "icon"},
    "input_text": {"name", "min", "max", "initial", "icon", "unit_of_measurement", "pattern", "mode"},
    "input_datetime": {"name", "has_date", "has_time", "icon", "initial"},
    "input_button": {"name", "icon"},
    "counter": {"name", "icon", "initial", "maximum", "minimum", "restore", "step"},
    "timer": {"name", "icon", "duration", "restore"},
    "zone": {"name", "latitude", "longitude", "radius", "passive", "icon"},
}



def _area_id_ref_count(value: Any, area_id: str) -> int:
    count = 0
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "area_id":
                if child == area_id:
                    count += 1
                elif isinstance(child, list):
                    count += sum(1 for item in child if item == area_id)
            count += _area_id_ref_count(child, area_id)
    elif isinstance(value, list):
        for child in value:
            count += _area_id_ref_count(child, area_id)
    return count


def _scan_known_area_references(area_id: str) -> dict[str, Any]:
    yaml_refs: list[dict[str, Any]] = []
    for path in CONFIG_ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".yaml", ".yml"}:
            continue
        try:
            relative = path.relative_to(CONFIG_ROOT)
        except ValueError:
            continue
        if any(part in BLOCKED_PARTS for part in relative.parts) or path.name in BLOCKED_FILES:
            continue
        try:
            path = safe_path(str(relative))
            if path.stat().st_size > MAX_FILE_SIZE:
                continue
            parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        count = _area_id_ref_count(parsed, area_id)
        if count:
            yaml_refs.append({"path": str(relative), "occurrences": count})

    dashboard_refs: list[dict[str, Any]] = []
    try:
        listing = _dashboard_listing()
        paths = ["default"]
        for item in listing.get("dashboards", []):
            if isinstance(item, dict) and item.get("url_path"):
                paths.append(str(item["url_path"]))
        seen: set[str] = set()
        for url_path in paths:
            if url_path in seen:
                continue
            seen.add(url_path)
            try:
                cfg = _read_dashboard(url_path)
            except Exception:
                continue
            count = _area_id_ref_count(cfg, area_id)
            if count:
                dashboard_refs.append({"url_path": url_path, "occurrences": count})
    except Exception:
        pass

    return {
        "area_id": area_id,
        "yaml": yaml_refs,
        "dashboards": dashboard_refs,
        "blocking": bool(yaml_refs or dashboard_refs),
    }




def _plugin_backup(plugin: str, name: str, data: Any) -> str:
    return str(backup_json(f"plugin_{plugin}", name, data).relative_to(BACKUP_ROOT))


def _extra_native_helper_fields(domain: str) -> set[str]:
    """Locally reviewed StorageCollection contract, not arbitrary WS dispatch.

    A new domain must have the standard list/create/update/delete contract,
    including delete for create rollback. Only simple non-sensitive fields
    may be exposed. A local administrator must review that contract first.
    """
    if (not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", domain)
            or domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS):
        return set()
    fields = _local_integration_policy(domain).get("storage_collection_fields")
    if not isinstance(fields, list) or "name" not in fields:
        return set()
    blocked = SENSITIVE_KEYWORDS | {"credential", "cookie", "private", "header", "auth", "key", "command", "action", "script", "template", "url", "path", "file", "service"}
    if any(not isinstance(f, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", f)
           or f in {"id", "type", "entity_id", f"{domain}_id"}
           or any(word in f for word in blocked) for f in fields):
        return set()
    return set(fields)


def _native_helper_supported(domain: str) -> bool:
    return domain in NATIVE_HELPER_DOMAINS or bool(_extra_native_helper_fields(domain))


def _native_helper_capability_fields() -> dict[str, set[str]]:
    fields = dict(NATIVE_HELPER_CREATE_FIELDS)
    path = BACKUP_ROOT.parent / "integration-reads.json"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 1024 * 1024:
            return fields
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fields
    if isinstance(data, dict):
        for domain in data:
            if domain not in fields and (approved := _extra_native_helper_fields(domain)):
                fields[domain] = approved
    return fields


def _validate_extra_helper_values(domain: str, values: dict[str, Any], *, item: bool = False) -> None:
    if domain in NATIVE_HELPER_DOMAINS:
        return
    allowed = _extra_native_helper_fields(domain)
    if not allowed:
        raise HTTPException(400, "Unsupported native helper domain")
    if item:
        allowed = allowed | {"id"}
    def simple(value):
        return (value is None or type(value) in (str, bool, int, float)
                or isinstance(value, list) and all(v is None or type(v) in (str, bool, int, float) for v in value))
    if (set(values) - allowed or any(not simple(v) for v in values.values())
            or _integration_result_redact(values) != values
            or any(_safe_integration_config_value(v) != v for v in values.values())):
        raise HTTPException(403, "StorageCollection fields or values outside locally reviewed contract")


def _native_helper_list(domain: str) -> list[dict[str, Any]]:
    if not _native_helper_supported(domain):
        raise HTTPException(400, "Unsupported native helper domain")
    result = ha_ws_command({"type": f"{domain}/list"}) or []
    if not isinstance(result, list):
        raise HTTPException(502, f"Unexpected {domain}/list response")
    if domain not in NATIVE_HELPER_DOMAINS:
        for item in result:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise HTTPException(502, "Unexpected StorageCollection identity")
            _validate_extra_helper_values(domain, item, item=True)
    return result


def _native_helper_id(item: dict[str, Any]) -> str | None:
    value = item.get("id")
    return str(value) if value is not None else None


def _native_helper_get(domain: str, item_id: str) -> dict[str, Any]:
    for item in _native_helper_list(domain):
        if _native_helper_id(item) == str(item_id):
            return item
    raise HTTPException(404, f"Unknown {domain} item_id: {item_id}")


# Template helpers are Config Entries, not StorageCollection helpers.  Existing
# template helpers are edited through Home Assistant's official options-flow
# API, which is the same UI-backed path used by Home Assistant itself.
TEMPLATE_HELPER_SAFE_SELECTORS = {
    "template",
    "text",
    "select",
    "number",
    "boolean",
    "entity",
    "attribute",
    "icon",
    "duration",
    "device_class",
    "state_class",
    "unit_of_measurement",
    "device",
    "area",
    "label",
    "floor",
    "time",
    "date",
    "datetime",
    "color_rgb",
    "color_temp",
    "location",
    "country",
    "language",
}


def _template_field_writable(field: dict[str, Any]) -> bool:
    # Only data selectors; action/trigger/condition selectors and unknown
    # selectors are intentionally not authorized by a template-helper write.
    return (_selector_kind(field) in TEMPLATE_HELPER_SAFE_SELECTORS
            and not _flow_selector_read_only(field)
            and not any(word in str(field.get("name", "")).casefold() for word in SENSITIVE_KEYWORDS))


def _template_helper_entries() -> list[dict[str, Any]]:
    return [
        item
        for item in _helper_config_entries()
        if isinstance(item, dict) and item.get("domain") == "template"
    ]


def _template_helper_entity_map() -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for item in ha_ws_command({"type": "config/entity_registry/list"}) or []:
        if not isinstance(item, dict):
            continue
        entry_id = item.get("config_entry_id")
        entity_id = item.get("entity_id")
        if entry_id and entity_id:
            mapping.setdefault(str(entry_id), []).append(str(entity_id))
    for values in mapping.values():
        values.sort()
    return mapping


def _template_helper_meta(entry: dict[str, Any], entity_map: dict[str, list[str]] | None = None) -> dict[str, Any]:
    entity_map = entity_map if entity_map is not None else _template_helper_entity_map()
    entry_id = str(entry.get("entry_id") or "")
    return {
        "entry_id": entry_id,
        "domain": "template",
        "title": entry.get("title"),
        "state": entry.get("state"),
        "disabled_by": entry.get("disabled_by"),
        "entity_ids": entity_map.get(entry_id, []),
    }


def _template_helper_find(item_id: str) -> dict[str, Any]:
    entity_map = _template_helper_entity_map()
    matches = []
    for entry in _template_helper_entries():
        meta = _template_helper_meta(entry, entity_map)
        if str(entry.get("entry_id")) == str(item_id) or item_id in meta["entity_ids"]:
            matches.append(entry)
    if not matches:
        raise HTTPException(404, f"Unknown template helper: {item_id}")
    if len(matches) != 1:
        raise HTTPException(409, f"Template helper lookup is ambiguous: {item_id}")
    return matches[0]


def _selector_kind(field: dict[str, Any]) -> str | None:
    selector = field.get("selector")
    if not isinstance(selector, dict) or len(selector) != 1:
        return None
    return next(iter(selector))


def _template_helper_flow_snapshot(entry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    flow = _init_helper_flow(entry, "options")
    flow_id = flow.get("flow_id") if isinstance(flow, dict) else None
    if not isinstance(flow, dict) or flow.get("type") != "form":
        _abort_flow("options", flow_id)
        raise HTTPException(409, "Template helper options flow is not a simple form")

    fields = flow.get("data_schema") or []
    if not isinstance(fields, list):
        _abort_flow("options", flow_id)
        raise HTTPException(502, "Unexpected template helper data_schema")

    payload: dict[str, Any] = {}
    editable: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    missing_required: list[str] = []
    for field in fields:
        if not isinstance(field, dict) or not field.get("name"):
            continue
        name = str(field["name"])
        has_value, value = _flow_field_value(field)
        if field.get("required") and not has_value:
            missing_required.append(name)
        if has_value:
            payload[name] = value
        kind = _selector_kind(field)
        summary = {
            "name": name,
            "selector": kind,
            "required": bool(field.get("required")),
        }
        if _template_field_writable(field):
            editable.append(summary)
        else:
            blocked.append(summary)

    if missing_required:
        _abort_flow("options", flow_id)
        raise HTTPException(
            409,
            {
                "message": "Template helper has required fields whose current value cannot be recovered safely",
                "fields": missing_required,
            },
        )

    meta = _template_helper_meta(entry)
    snapshot = {
        **meta,
        "step_id": flow.get("step_id"),
        "config": payload,
        "editable_fields": editable,
        "blocked_fields": blocked,
    }
    snapshot["hash"] = config_hash(
        {
            "entry_id": meta["entry_id"],
            "step_id": snapshot["step_id"],
            "config": payload,
            "editable_fields": editable,
            "blocked_fields": blocked,
        }
    )
    return snapshot, flow, flow_id


def _template_helper_get(item_id: str) -> dict[str, Any]:
    entry = _template_helper_find(item_id)
    snapshot, _flow, flow_id = _template_helper_flow_snapshot(entry)
    _abort_flow("options", flow_id)
    return _redact_sensitive(snapshot)


def _template_helper_submit(entry: dict[str, Any], expected_hash: str, changes: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    snapshot, flow, flow_id = _template_helper_flow_snapshot(entry)
    backup: str | None = None
    try:
        if snapshot["hash"] != expected_hash:
            raise HTTPException(409, "Template helper changed since get; read it again before patching")
        if not changes:
            raise HTTPException(400, "changes is required")
        editable_names = {item["name"] for item in snapshot["editable_fields"]}
        unknown = sorted(set(changes) - editable_names)
        if unknown:
            raise HTTPException(
                403,
                {
                    "message": "Template helper fields are not safely editable through this adapter",
                    "fields": unknown,
                    "editable_fields": sorted(editable_names),
                },
            )
        desired = copy.deepcopy(snapshot["config"])
        desired.update(copy.deepcopy(changes))
        backup = _plugin_backup("template_helper", str(snapshot["entry_id"]), snapshot)
        result = ha_request("POST", _flow_paths("options", flow_id), desired)
        if not isinstance(result, dict) or result.get("type") != "create_entry":
            _abort_flow("options", result.get("flow_id") if isinstance(result, dict) else flow_id)
            raise HTTPException(
                409,
                {
                    "message": "Template helper options flow requires additional steps; patch refused",
                    "result_type": result.get("type") if isinstance(result, dict) else None,
                    "step_id": result.get("step_id") if isinstance(result, dict) else None,
                },
            )
        return snapshot, desired, str(snapshot["entry_id"]), str(backup)
    except Exception:
        _abort_flow("options", flow_id)
        raise


def _template_helper_restore(entry: dict[str, Any], payload: dict[str, Any]) -> None:
    current, flow, flow_id = _template_helper_flow_snapshot(entry)
    try:
        result = ha_request("POST", _flow_paths("options", flow_id), copy.deepcopy(payload))
        if not isinstance(result, dict) or result.get("type") != "create_entry":
            raise RuntimeError("Template helper rollback flow did not complete")
    finally:
        _abort_flow("options", flow_id)
    verified = _template_helper_get(str(entry["entry_id"]))
    for key, value in payload.items():
        if verified.get("config", {}).get(key) != value:
            raise RuntimeError(f"Template helper rollback verification failed for field: {key}")



def _template_helper_create(changes: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(changes, dict) or not changes:
        raise HTTPException(400, "changes is required")

    requested = copy.deepcopy(changes)
    template_type = requested.pop("template_type", None)
    if not isinstance(template_type, str) or not template_type.strip():
        raise HTTPException(400, "changes.template_type is required")
    template_type = template_type.strip()

    before_ids = {
        str(item.get("entry_id"))
        for item in _template_helper_entries()
        if isinstance(item, dict) and item.get("entry_id")
    }

    flow_id: str | None = None
    try:
        flow = ha_request("POST", "/api/config/config_entries/flow", {"handler": "template"})
        if not isinstance(flow, dict) or flow.get("type") != "menu":
            raise HTTPException(409, "Template config flow did not start at the expected menu")

        flow_id = flow.get("flow_id")
        if not isinstance(flow_id, str) or not flow_id:
            raise HTTPException(502, "Template config flow returned no flow_id")

        allowed_types = _config_flow_menu_choices(flow)
        if template_type not in allowed_types:
            raise HTTPException(
                400,
                {
                    "message": "Unsupported template_type for this Home Assistant version",
                    "template_type": template_type,
                    "allowed_template_types": sorted(allowed_types),
                },
            )

        form = ha_request(
            "POST",
            f"/api/config/config_entries/flow/{quote(flow_id, safe='')}",
            {"next_step_id": template_type},
        )
        if not isinstance(form, dict) or form.get("type") != "form":
            raise HTTPException(409, "Template type did not expose a form")

        remaining = copy.deepcopy(requested)
        seen_steps: set[tuple[str, tuple[str, ...]]] = set()
        for _ in range(12):
            if not isinstance(form, dict) or form.get("type") != "form":
                raise HTTPException(409, "Template creation needs an explicit form step; use config_flow start/submit")
            if form.get("flow_id") != flow_id:
                raise HTTPException(502, "Template flow identity changed")
            fields = form.get("data_schema")
            if not isinstance(fields, list):
                raise HTTPException(502, "Unexpected template helper data_schema")
            step_key = (str(form.get("step_id")), tuple(sorted(remaining)))
            if step_key in seen_steps:
                raise HTTPException(409, "Template helper repeated a form step")
            seen_steps.add(step_key)
            payload = {}
            for field in fields:
                if not isinstance(field, dict) or not isinstance(field.get("name"), str):
                    continue
                name = field["name"]
                if name in remaining:
                    if not _template_field_writable(field):
                        raise HTTPException(403, {"message": "Unsafe template helper field", "field": name})
                    if name == "icon":
                        _validate_mdi_icon(remaining[name])
                    payload[name] = remaining[name]
                elif field.get("required"):
                    if not _template_field_writable(field):
                        raise HTTPException(403, {"message": "Unsafe required template helper field", "field": name})
                    has_value, value = _flow_field_value(field)
                    if not has_value or value is None:
                        raise HTTPException(400, {"message": "Required template helper field missing", "field": name})
                    payload[name] = value
            # A terminal form may commit immediately; do not silently ignore
            # fields not present. Only allow remaining fields if HA explicitly
            # marks this as a multi-step form, otherwise fail before submission.
            unused = set(remaining) - set(payload)
            if unused and form.get("last_step") is not False:
                raise HTTPException(400, {"message": "Fields not in live HA template form; use explicit config_flow steps for multi-step creation", "fields": sorted(unused)})
            result = ha_request("POST", f"/api/config/config_entries/flow/{quote(flow_id, safe='')}", payload)
            if not isinstance(result, dict):
                raise HTTPException(502, "Invalid template flow result")
            if result.get("type") == "form" and result.get("errors"):
                raise HTTPException(400, {"message": "HA rejected template helper fields", "errors": _redact_sensitive(result.get("errors"))})
            for name in payload:
                remaining.pop(name, None)
            if result.get("type") == "create_entry":
                if remaining:
                    raise HTTPException(502, {"message": "Helper created but some fields were not applied; inspect before retrying", "fields": sorted(remaining)})
                break
            form = result
        else:
            raise HTTPException(409, "Template helper exceeded maximum form steps")

        created = [
            item
            for item in _template_helper_entries()
            if isinstance(item, dict)
            and item.get("entry_id")
            and str(item.get("entry_id")) not in before_ids
        ]
        if len(created) != 1:
            raise HTTPException(
                502,
                {
                    "message": "Template helper create verification ambiguous",
                    "new_entry_ids": sorted(
                        str(item.get("entry_id"))
                        for item in created
                        if item.get("entry_id")
                    ),
                },
            )

        entry = created[0]
        entry_id = str(entry.get("entry_id"))
        reported_entry = result.get("result")
        if isinstance(reported_entry, dict) and reported_entry.get("entry_id") and str(reported_entry["entry_id"]) != entry_id:
            raise HTTPException(502, "Template creation returned an inconsistent entry identity")
        verified = _template_helper_get(entry_id)
        for key, value in requested.items():
            if key == "name":
                actual = verified.get("title")
            else:
                actual = verified.get("config", {}).get(key)

            if actual != value:
                raise HTTPException(
                    502,
                    {
                        "message": "Template helper create verification failed",
                        "field": key,
                        "expected": value,
                        "actual": actual,
                    },
                )

        return {
            "status": "created",
            "plugin": "template_helper",
            "template_type": template_type,
            "item_id": entry_id,
            "entry": _template_helper_meta(entry),
            "after": verified,
            "verified": True,
        }

    except Exception:
        if flow_id:
            try:
                ha_request("DELETE", f"/api/config/config_entries/flow/{quote(flow_id, safe='')}")
            except Exception:
                pass
        raise


def _template_helper_patch(item_id: str, expected_hash: str, changes: dict[str, Any]) -> dict[str, Any]:
    _validate_mdi_icon(changes.get("icon"))
    entry = _template_helper_find(item_id)
    before_snapshot, desired, entry_id, backup = _template_helper_submit(entry, expected_hash, changes)
    before_payload = copy.deepcopy(before_snapshot["config"])
    try:
        after = _template_helper_get(entry_id)
        for key, value in changes.items():
            if after.get("config", {}).get(key) != desired.get(key):
                raise RuntimeError(f"Template helper verification failed for field: {key}")
        return {
            "status": "changed",
            "plugin": "template_helper",
            "item_id": entry_id,
            "entity_ids": after.get("entity_ids", []),
            "before": before_snapshot,
            "after": after,
            "old_hash": before_snapshot["hash"],
            "new_hash": after["hash"],
            "backup": backup,
            "verified": True,
        }
    except Exception as exc:
        rollback = "not_needed"
        rollback_error = None
        try:
            _template_helper_restore(entry, before_payload)
            rollback = "completed"
        except Exception as rb_exc:
            rollback = "failed"
            rollback_error = type(rb_exc).__name__
        raise HTTPException(
            502,
            {
                "message": "Template helper patch verification failed; rollback attempted",
                "error": type(exc).__name__,
                "rollback": rollback,
                "rollback_error": rollback_error,
                "backup": backup,
            },
        )


def _native_helper_page(items: list[dict[str, Any]], offset: int | None, limit: int | None) -> dict[str, Any]:
    """Apply requested bounds after HA collection reads (HA list WS has no paging)."""
    start = offset or 0
    page_size = limit if limit is not None else max(1, len(items))
    selected = items[start:start + page_size]
    return {
        "items": selected, "total": len(items), "offset": start,
        "limit": page_size,
        "returned": len(selected),
        "next_offset": start + len(selected) if start + len(selected) < len(items) else None,
    }


def _native_helper_delete(domain: str, item_id: str, expected_hash: str,
                          confirm_delete: bool) -> dict[str, Any]:
    """Delete precisely one HA StorageCollection helper after optimistic-lock checks."""
    if not confirm_delete:
        raise HTTPException(403, {
            "code": "explicit_confirmation_required",
            "message": "Deletion requires confirm_delete=true and an exact item_id and expected_hash",
        })
    if not item_id or not expected_hash or domain not in NATIVE_HELPER_DOMAINS:
        raise HTTPException(422, "A supported domain, exact item_id and expected_hash are required")
    before = _native_helper_get(domain, item_id)
    actual_hash = config_hash(before)
    if expected_hash != actual_hash:
        raise HTTPException(409, {"code": "stale_helper", "current_hash": actual_hash})
    # Fail closed for referenced entities: current HA registry may contain a
    # custom entity_id, so don't assume <domain>.<item_id> is the only name.
    entities = ha_ws_command({"type": "config/entity_registry/list"}) or []
    linked = [e for e in entities if isinstance(e, dict) and
              e.get("platform") == domain and
              (e.get("unique_id") == item_id or e.get("entity_id") == f"{domain}.{item_id}")]
    if len(linked) > 1:
        raise HTTPException(409, {"code": "ambiguous_helper_entities", "count": len(linked)})
    entity_id = linked[0].get("entity_id") if linked else f"{domain}.{item_id}"
    # YAML and dashboards are checked before deletion. Scan failures block the
    # delete rather than pretending the helper is unused.
    references = []
    for path in CONFIG_ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".yaml", ".yml"}:
            continue
        rel = path.relative_to(CONFIG_ROOT)
        if any(part in BLOCKED_PARTS for part in rel.parts) or path.name in BLOCKED_FILES:
            continue
        # Apply the same resolved-path boundary as direct YAML reads.
        try:
            path = safe_path(str(rel))
        except HTTPException as exc:
            raise HTTPException(409, {"code": "reference_scan_incomplete", "path": str(rel)}) from exc
        if path.stat().st_size > MAX_FILE_SIZE:
            raise HTTPException(409, {"code": "reference_scan_incomplete", "path": str(rel)})
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            raise HTTPException(409, {"code": "reference_scan_incomplete", "path": str(rel)})
        if entity_id in content:
            references.append({"source": "yaml", "path": str(rel)})
    try:
        listing = _dashboard_listing()
        paths = ["default"] + [str(item["url_path"]) for item in listing.get("dashboards", [])
                                  if isinstance(item, dict) and item.get("url_path")]
        for url_path in set(paths):
            try:
                dashboard = _read_dashboard(url_path)
            except HTTPException as exc:
                if _default_dashboard_absent(url_path, exc):
                    continue
                raise
            if entity_id in json.dumps(dashboard, ensure_ascii=False):
                references.append({"source": "dashboard", "url_path": url_path})
    except Exception as exc:
        raise HTTPException(409, {"code": "reference_scan_incomplete", "reason": "Reference scan failed"})
    if references:
        raise HTTPException(409, {"code": "helper_referenced", "entity_id": entity_id,
                                  "references": references[:30]})
    helper_refs = _scan_helper_references(entity_id)
    if helper_refs["inspection_warnings"]:
        raise HTTPException(409, {"code": "reference_scan_incomplete",
                                  "reason": "At least one helper/config-entry flow could not be inspected"})
    if helper_refs["references"] or helper_refs["unsupported"]:
        raise HTTPException(409, {"code": "helper_referenced", "entity_id": entity_id,
                                  "reference_count": len(helper_refs["references"]) + len(helper_refs["unsupported"])})
    backup = _plugin_backup("native_helper", f"{domain}-{item_id}-before-delete", before)
    ha_ws_command({"type": f"{domain}/delete", f"{domain}_id": item_id})
    try:
        _native_helper_get(domain, item_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
    else:
        raise HTTPException(409, {"code": "helper_delete_unverified", "backup": backup})
    return {"status": "deleted", "plugin": "native_helper", "domain": domain,
            "item_id": item_id, "entity_id": entity_id, "backup": backup,
            "old_hash": actual_hash, "verified": True}


def _validate_native_helper_fields(domain: str, changes: dict[str, Any]) -> None:
    # The operation/domain are fixed by the adapter. HA's StorageCollection
    # schema is authoritative for configuration fields; never allow callers
    # to replace websocket routing or the server-generated identity.
    if not _native_helper_supported(domain):
        raise HTTPException(400, "Unsupported native helper domain")
    invalid = [key for key in changes if not isinstance(key, str)
               or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", key)
               or key in {"id", "type", f"{domain}_id", "entity_id"}]
    if invalid:
        raise HTTPException(403, "Reserved or invalid native helper fields")
    _validate_mdi_icon(changes.get("icon"))
    _validate_extra_helper_values(domain, changes)


def _native_helper_rejection(exc, domain, operation):
    if not isinstance(exc, HTTPException) or not isinstance(exc.detail, dict):
        return False
    error = exc.detail.get("error")
    return (domain in NATIVE_HELPER_DOMAINS
            and exc.detail.get("message") == "Home Assistant WebSocket command failed"
            and exc.detail.get("command") == f"{domain}/{operation}"
            and isinstance(error, dict) and error.get("code") == "invalid_format")


def _validate_native_known_values(domain, values):
    """Reject demonstrably invalid common fields; HA remains schema authority."""
    import math
    from datetime import date, time as wall_time
    def fail(field):
        raise HTTPException(422, f"Invalid native helper field: {field}")
    if domain not in NATIVE_HELPER_DOMAINS:
        return
    for key in ("name", "unit_of_measurement", "pattern"):
        if key in values and (not isinstance(values[key], str) or (key == "name" and not values[key].strip())):
            fail(key)
    for key in ("has_date", "has_time", "restore", "passive"):
        if key in values and type(values[key]) is not bool:
            fail(key)
    numeric = {"input_number": ("min", "max", "step", "initial"), "counter": ("minimum", "maximum", "step", "initial"), "zone": ("latitude", "longitude", "radius"), "input_text": ("min", "max")}
    for key in numeric.get(domain, ()):
        if key in values and (type(values[key]) not in (int, float) or (type(values[key]) is float and not math.isfinite(values[key])) or (domain in {"counter", "input_text"} and type(values[key]) is not int)):
            fail(key)
    if "step" in values and domain in {"input_number", "counter"} and values["step"] <= 0:
        fail("step")
    lo, hi = ("minimum", "maximum") if domain == "counter" else ("min", "max")
    if domain in {"counter", "input_number", "input_text"} and lo in values and hi in values and values[lo] > values[hi]:
        fail(lo)
    if domain in {"counter", "input_number"} and "initial" in values:
        if (lo in values and values["initial"] < values[lo]) or (hi in values and values["initial"] > values[hi]):
            fail("initial")
    if domain == "input_number" and "mode" in values and values["mode"] not in ("box", "slider"):
        fail("mode")
    if domain == "input_text":
        if any(values.get(k, 0) < 0 or values.get(k, 0) > 255 for k in ("min", "max")):
            fail("min/max")
        if "mode" in values and values["mode"] not in ("text", "password"):
            fail("mode")
        if "initial" in values and (not isinstance(values["initial"], str) or len(values["initial"]) < values.get("min", 0) or len(values["initial"]) > values.get("max", 255)):
            fail("initial")
    if domain == "zone":
        for k, low, high in (("latitude", -90, 90), ("longitude", -180, 180)):
            if k in values and not low <= values[k] <= high:
                fail(k)
        if "radius" in values and values["radius"] <= 0:
            fail("radius")
    if domain == "timer" and "duration" in values:
        # StorageCollection expects the duration string; do not constrain HA's
        # supported time-period syntax beyond obviously invalid values.
        if not isinstance(values["duration"], str) or not values["duration"].strip():
            fail("duration")
    if domain == "input_boolean" and "initial" in values and type(values["initial"]) is not bool:
        fail("initial")
    if domain == "input_select":
        if "options" in values and (not isinstance(values["options"], list) or not values["options"] or any(not isinstance(v, str) or not v for v in values["options"]) or len(set(values["options"])) != len(values["options"])):
            fail("options")
        if "initial" in values and (not isinstance(values["initial"], str) or ("options" in values and values["initial"] not in values["options"])):
            fail("initial")
    if domain == "input_datetime":
        if values.get("has_date") is False and values.get("has_time") is False:
            fail("has_date/has_time")
        if "initial" in values:
            v = values["initial"]
            try:
                if not isinstance(v, str):
                    raise ValueError()
                if values.get("has_date") and values.get("has_time"):
                    datetime.fromisoformat(v)
                elif values.get("has_date"):
                    date.fromisoformat(v)
                elif values.get("has_time"):
                    wall_time.fromisoformat(v)
            except ValueError:
                fail("initial")


def _native_helper_create(domain: str, changes: dict[str, Any]) -> dict[str, Any]:
    if not _native_helper_supported(domain):
        raise HTTPException(400, "Unsupported native helper domain")
    if not changes:
        raise HTTPException(400, "changes is required")

    _validate_native_helper_fields(domain, changes)
    _validate_native_known_values(domain, changes)
    if not isinstance(changes.get("name"), str) or not changes["name"].strip():
        raise HTTPException(400, "A non-empty name is required")

    before_items = _native_helper_list(domain)
    before_ids = {_native_helper_id(item) for item in before_items}
    backup = _plugin_backup("native_helper", f"{domain}-collection-before-create", before_items)
    created_item_id: str | None = None
    committed = False

    try:
        created = ha_ws_command({"type": f"{domain}/create", **copy.deepcopy(changes)})
        committed = True
        if not isinstance(created, dict):
            raise RuntimeError(f"Unexpected {domain}/create response")

        created_item_id = _native_helper_id(created)
        if created_item_id in before_ids:
            created_item_id = None
            raise RuntimeError("Native helper create returned a pre-existing identity")
        if not created_item_id:
            after_items = _native_helper_list(domain)
            new_ids = [
                item_id
                for item in after_items
                if (item_id := _native_helper_id(item)) is not None and item_id not in before_ids
            ]
            if len(new_ids) != 1:
                raise RuntimeError("Unable to identify the created helper uniquely")
            candidate = _native_helper_get(domain, new_ids[0])
            if any(key not in candidate or candidate[key] != value for key, value in changes.items()):
                raise RuntimeError("Unidentified native helper does not match submitted values")
            created_item_id = new_ids[0]

        after = _native_helper_get(domain, created_item_id)
        if _native_helper_id(after) != created_item_id:
            raise RuntimeError("Native helper create verification failed")
        for key in changes:
            if key not in after or after[key] != changes[key]:
                raise RuntimeError(f"Created helper verification mismatch for field {key}")
    except Exception as exc:
        if not committed and _native_helper_rejection(exc, domain, "create"):
            raise HTTPException(422, {"message": "HA rejected native helper creation", "outcome": "rejected", "backup": backup}) from exc
        rollback = "not_needed"
        rollback_error = None
        if committed and created_item_id:
            try:
                ha_ws_command({"type": f"{domain}/delete", f"{domain}_id": created_item_id})
                try:
                    _native_helper_get(domain, created_item_id)
                except HTTPException as verify_exc:
                    if verify_exc.status_code != 404:
                        raise
                else:
                    raise RuntimeError("create rollback verification failed")
                rollback = "completed"
            except Exception as rb_exc:
                rollback = "failed"
                rollback_error = type(rb_exc).__name__
        raise HTTPException(
            502,
            {
                "message": "Native helper create failed",
                "error": type(exc).__name__,
                "rollback": rollback,
                "rollback_error": rollback_error,
                "backup": backup,
            },
        )

    return {
        "status": "created",
        "plugin": "native_helper",
        "domain": domain,
        "item_id": created_item_id,
        "entity_id": f"{domain}.{created_item_id}",
        "config": after,
        "hash": config_hash(after),
        "backup": backup,
        "verified": True,
    }


def _native_helper_patch(domain: str, item_id: str, expected_hash: str, changes: dict[str, Any]) -> dict[str, Any]:
    _validate_native_helper_fields(domain, changes)
    if not changes:
        raise HTTPException(400, "changes is required")
    before = _native_helper_get(domain, item_id)
    before_hash = config_hash(before)
    if expected_hash != before_hash:
        raise HTTPException(409, {"message": "Helper changed since it was read", "current_hash": before_hash})
    if any(value is None for value in changes.values()):
        if domain == "input_datetime" and changes == {"initial": None}:
            detail = {"code": "native_helper_unset_requires_local_maintenance",
                "message": "HA native input_datetime update cannot remove initial with null; no changes made."}
            if instance_settings.get("FORGE_DEPLOYMENT_KIND") == "native":
                detail["message"] += " This operation is not available through the supported Home Assistant interface."
            else:
                detail["local_command"] = f"ha-gpt helper-unset-initial {item_id} --expected-hash {before_hash} --confirm-restart"
            raise HTTPException(422, detail)
        raise HTTPException(422, "Native HA helper update cannot reliably remove optional fields with null. No changes made.")
    _validate_native_known_values(domain, {**{k: v for k, v in before.items() if v is not None}, **changes})
    backup = _plugin_backup("native_helper", f"{domain}-{item_id}", before)
    update_key = f"{domain}_id"
    desired = copy.deepcopy(before)
    desired.update(changes)
    desired.pop("id", None)
    # StorageCollection update schemas are integration-specific and may require
    # the complete item. Send the current official item merged with the explicit
    # changes rather than guessing a partial schema.
    payload = {key: value for key, value in desired.items() if key != update_key}
    committed = False
    try:
        ha_ws_command({"type": f"{domain}/update", update_key: item_id, **payload})
        committed = True
        after = _native_helper_get(domain, item_id)
        for key, value in changes.items():
            if after.get(key) != value:
                raise RuntimeError(f"Native helper verification mismatch for field {key}")
    except Exception as exc:
        if not committed and _native_helper_rejection(exc, domain, "update"):
            raise HTTPException(422, {"message": "HA rejected native helper update", "outcome": "rejected", "backup": backup}) from exc
        rollback = "not_needed"
        rollback_error = None
        if committed:
            try:
                rollback_payload = {key: value for key, value in before.items() if key not in {"id", update_key}}
                ha_ws_command({"type": f"{domain}/update", update_key: item_id, **rollback_payload})
                rolled = _native_helper_get(domain, item_id)
                if any(rolled.get(key) != before.get(key) for key in changes):
                    raise RuntimeError("rollback verification mismatch")
                rollback = "completed"
            except Exception as rb_exc:
                rollback = "failed"
                rollback_error = type(rb_exc).__name__
        raise HTTPException(502, {"message": "Native helper patch failed", "error": type(exc).__name__, "rollback": rollback, "rollback_error": rollback_error, "backup": backup})
    return {"status": "changed", "plugin": "native_helper", "domain": domain, "item_id": item_id, "before": before, "after": after, "old_hash": before_hash, "new_hash": config_hash(after), "backup": backup, "verified": True}





# Known list fields retain strict response validation; new native list fields
# are discovered from the installed HA version, not a static write catalog.
_ENERGY_WRITE_LOCK = threading.RLock()
ENERGY_PREF_KEYS = {
    "energy_sources", "device_consumption", "device_consumption_water",
    "device_consumption_gas", "device_consumption_heat", "fixed_costs",
}


def _energy_writable_fields(prefs: dict[str, Any]) -> set[str]:
    # The native save_prefs schema remains authoritative. Never forward protocol
    # fields, secrets, or unknown non-list values as preferences.
    return {key for key, value in prefs.items()
            if isinstance(key, str) and re.fullmatch(r"[a-z][a-z0-9_]*", key)
            and key not in {"id", "type", "target_server", "operation", "expected_hash", "operation_id"}
            and not _SENSITIVE_TEXT_RE.search(key) and isinstance(value, list)}


def _energy_preferences() -> dict[str, Any]:
    prefs = ha_ws_command({"type": "energy/get_prefs"})
    if not isinstance(prefs, dict):
        raise HTTPException(502, "Home Assistant returned invalid Energy preferences")
    for key in ENERGY_PREF_KEYS.intersection(prefs):
        if not isinstance(prefs[key], list):
            raise HTTPException(502, f"Home Assistant Energy preference {key} is not a list")
    if "energy_sources" not in prefs:
        raise HTTPException(502, "Home Assistant Energy preferences lack energy_sources")
    return copy.deepcopy(prefs)


def _energy_validation(timeout: float = 60) -> dict[str, Any]:
    result = ha_ws_command({"type": "energy/validate"}, timeout=timeout)
    if not isinstance(result, dict):
        raise HTTPException(502, "Home Assistant returned invalid Energy validation data")
    return result


def _energy_info(timeout: float = 60) -> dict[str, Any]:
    result = ha_ws_command({"type": "energy/info"}, timeout=timeout)
    if not isinstance(result, dict):
        raise HTTPException(502, "Home Assistant returned invalid Energy info")
    return result


def _energy_validation_signatures(value: Any) -> set[str]:
    signatures: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("type"), str) and "affected_entities" in node:
                signatures.add(json.dumps(node, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
                return
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return signatures


def _energy_search(preferences: dict[str, Any], query: str, limit: int = 100) -> list[dict[str, Any]]:
    needle = query.casefold()
    matches: list[dict[str, Any]] = []

    def esc(part: str) -> str:
        return part.replace("~", "~0").replace("/", "~1")

    def walk(node: Any, pointer: str = "") -> None:
        if len(matches) >= limit:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{pointer}/{esc(str(key))}")
        elif isinstance(node, list):
            for idx, value in enumerate(node):
                walk(value, f"{pointer}/{idx}")
        elif needle in str(node).casefold():
            matches.append({"pointer": pointer or "/", "value": node})

    walk(preferences)
    return matches


def _energy_get() -> dict[str, Any]:
    prefs = _energy_preferences()
    result = {
        "plugin": "energy",
        "preferences": prefs,
        "hash": config_hash(prefs),
        "validation": None,
        "validation_issue_count": None,
        "info": None,
        "diagnostic_errors": {},
        "supported_change_fields": sorted(_energy_writable_fields(prefs)),
    }
    # Diagnostic endpoints are optional for reads, not for validated writes.
    # A failed validation/info call must not hide valid dashboard preferences.
    for key, reader in (("validation", _energy_validation), ("info", _energy_info)):
        try:
            result[key] = reader(timeout=5)
        except HTTPException as exc:
            result["diagnostic_errors"][key] = {"status_code": exc.status_code}
    if result["validation"] is not None:
        result["validation_issue_count"] = len(_energy_validation_signatures(result["validation"]))
    return result


def _energy_restore(before: dict[str, Any], candidate: dict[str, Any], keys: set[str]) -> None:
    # Restore only submitted fields; refuse detected conflicting external edits.
    current = _energy_preferences()
    if any(key not in current or current[key] not in (before[key], candidate[key]) for key in keys):
        raise HTTPException(409, "Energy preferences changed concurrently or were normalized; rollback refused")
    restore = {key: copy.deepcopy(before[key]) for key in keys if current[key] != before[key]}
    if restore:
        ha_ws_command({"type": "energy/save_prefs", **restore})
    verified = _energy_preferences()
    if any(verified.get(key) != before[key] for key in keys):
        raise HTTPException(500, "Energy preferences rollback verification failed")


def _energy_patch(expected_hash: str, changes: dict[str, Any]) -> dict[str, Any]:
    with _ENERGY_WRITE_LOCK:
        return _energy_patch_locked(expected_hash, changes)


def _energy_patch_locked(expected_hash: str, changes: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(changes, dict) or not changes:
        raise HTTPException(400, "changes must be a non-empty object")
    for key, value in changes.items():
        if not isinstance(value, list):
            raise HTTPException(400, f"Energy preference {key} must be a list")

    before = _energy_preferences()
    before_hash = config_hash(before)
    if before_hash != expected_hash:
        raise HTTPException(409, "Energy preferences changed since get; read current preferences and retry")

    unsupported = sorted(set(changes) - set(before))
    if unsupported:
        raise HTTPException(422, f"Energy preference fields not exposed by this HA version: {unsupported}")
    blocked = sorted(set(changes) - _energy_writable_fields(before))
    if blocked:
        raise HTTPException(403, f"Energy preference fields are not safe native lists: {blocked}")
    candidate = copy.deepcopy(before)
    for key, value in changes.items():
        candidate[key] = copy.deepcopy(value)

    before_validation = _energy_validation()
    before_issues = _energy_validation_signatures(before_validation)
    backup = _plugin_backup("energy", "preferences", before)

    # Check again after validation/backup; HA does not offer a CAS write.
    if _energy_preferences() != before:
        raise HTTPException(409, "Energy preferences changed before save; read current preferences and retry")
    save_confirmed = False
    try:
        ha_ws_command({"type": "energy/save_prefs", **copy.deepcopy(changes)})
        save_confirmed = True
        after = _energy_preferences()
        if after != candidate:
            raise HTTPException(422, "Energy preferences verification failed")

        after_validation = _energy_validation()
        after_issues = _energy_validation_signatures(after_validation)
        new_issues = sorted(after_issues - before_issues)
        if new_issues:
            raise HTTPException(
                422,
                {
                    "message": "Energy validation found new issues",
                    "new_validation_issues": [json.loads(item) for item in new_issues],
                },
            )

        return {
            "status": "changed" if after != before else "unchanged",
            "plugin": "energy",
            "before": before,
            "after": after,
            "old_hash": before_hash,
            "new_hash": config_hash(after),
            "backup": backup,
            "validation_before": before_validation,
            "validation_after": after_validation,
            "validation_issue_count": len(after_issues),
            "verified": True,
        }
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        if not save_confirmed and isinstance(detail, dict) and detail.get("code") == "upstream_outcome_unknown":
            # The original command may still be in flight. Do not retry it or
            # claim a rollback based on a snapshot taken before it completes.
            raise HTTPException(502, {"message": "Energy write outcome unknown; inspect current preferences before retrying",
                                      "code": "upstream_outcome_unknown", "backup": backup}) from exc
        try:
            _energy_restore(before, candidate, set(changes))
        except Exception as rollback_exc:
            raise HTTPException(500, {"message": "Energy patch failed; rollback not verified", "backup": backup,
                                      "rollback_status": getattr(rollback_exc, "status_code", 500)}) from exc
        raise HTTPException(getattr(exc, "status_code", 502), {
            "message": "Energy patch failed; submitted fields restored",
            "error": getattr(exc, "detail", "Energy write or verification failed"), "backup": backup,
            "rollback": "verified",
        }) from exc












def _count_entity_tokens(value: Any, entity_id: str) -> int:
    pattern = _entity_token_pattern(entity_id)
    if isinstance(value, str):
        return len(pattern.findall(value))
    if isinstance(value, list):
        return sum(_count_entity_tokens(item, entity_id) for item in value)
    if isinstance(value, dict):
        return sum(_count_entity_tokens(item, entity_id) for item in value.values())
    return 0


def _replace_entity_tokens(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return _entity_token_pattern(old).sub(new, value)
    if isinstance(value, list):
        return [_replace_entity_tokens(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_entity_tokens(item, old, new) for key, item in value.items()}
    return value









# -----------------------------------------------------------------------------
# ALLOWLISTED HOME ASSISTANT CONFIG-ENTRY FLOWS
# -----------------------------------------------------------------------------


def _invalidate_config_entry_cache() -> None:
    global _CONFIG_ENTRY_CACHE
    with _CONFIG_ENTRY_CACHE_LOCK:
        _CONFIG_ENTRY_CACHE = None


def _all_config_entries(*, refresh: bool = False) -> tuple[list[dict[str, Any]], bool]:
    global _CONFIG_ENTRY_CACHE
    now = time.monotonic()
    if CONFIG_ENTRY_CACHE_TTL > 0 and not refresh:
        with _CONFIG_ENTRY_CACHE_LOCK:
            cached = _CONFIG_ENTRY_CACHE
            if cached and now - cached[0] < CONFIG_ENTRY_CACHE_TTL:
                return copy.deepcopy(cached[1]), True

    result = ha_ws_command({"type": "config_entries/get"}) or []
    entries = [item for item in result if isinstance(item, dict)] if isinstance(result, list) else []
    if CONFIG_ENTRY_CACHE_TTL > 0:
        with _CONFIG_ENTRY_CACHE_LOCK:
            _CONFIG_ENTRY_CACHE = (now, copy.deepcopy(entries))
    return entries, False


def _config_entries_for_domain(domain: str, *, refresh: bool = False) -> list[dict[str, Any]]:
    if refresh:
        _invalidate_config_entry_cache()
    result = ha_ws_command({"type": "config_entries/get", "domain": domain}) or []
    return [item for item in result if isinstance(item, dict) and item.get("domain") == domain]


def _safe_config_entry(item: dict[str, Any]) -> dict[str, Any]:
    """Return only non-sensitive Config Entry metadata to API clients/audit."""
    return {
        key: item.get(key)
        for key in (
            "entry_id",
            "domain",
            "title",
            "source",
            "state",
            "disabled_by",
            "supports_options",
            "supports_reconfigure",
            "supported_subentry_types",
        )
        if key in item
    }


def _schema_top_names(schema: Any) -> set[str]:
    if not isinstance(schema, list):
        return set()
    return {
        field.get("name")
        for field in schema
        if isinstance(field, dict) and isinstance(field.get("name"), str)
    }


def _schema_leaf_names(schema: Any) -> set[str]:
    names: set[str] = set()
    if not isinstance(schema, list):
        return names
    for field in schema:
        if not isinstance(field, dict):
            continue
        nested = field.get("schema")
        if isinstance(nested, list):
            names.update(_schema_leaf_names(nested))
            continue
        name = field.get("name")
        if isinstance(name, str):
            names.add(name)
    return names


def _scrub_sensitive_schema_values(schema: Any) -> Any:
    """Never expose suggested/default values of credential fields."""
    if not isinstance(schema, list):
        return schema
    result = copy.deepcopy(schema)
    for field in result:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", "")).casefold()
        nested = field.get("schema")
        if isinstance(nested, list):
            field["schema"] = _scrub_sensitive_schema_values(nested)
        if any(word in name for word in SENSITIVE_KEYWORDS):
            for key in ("value", "default", "suggested_value"):
                if key in field:
                    field[key] = "***REDACTED***"
    return result


def _validate_flow_user_input(
    domain: str,
    step_id: str,
    current_schema: Any,
    user_input: dict[str, Any],
) -> None:
    """Accept fields exposed by the current Home Assistant flow schema."""
    schema_top = _schema_top_names(current_schema)
    not_in_form = set(user_input) - schema_top
    if not_in_form:
        raise HTTPException(
            400,
            f"Fields are not present in the current HA form step: {sorted(not_in_form)}",
        )

    schema_by_name = {
        field.get("name"): field
        for field in current_schema
        if isinstance(field, dict) and isinstance(field.get("name"), str)
    } if isinstance(current_schema, list) else {}

    for name, value in user_input.items():
        raw = schema_by_name.get(name)
        if name == "icon" and isinstance(raw, dict):
            _validate_mdi_icon(value)
        if domain == "template" and isinstance(raw, dict) and raw.get("selector") and not _template_field_writable(raw):
            raise HTTPException(403, f"Unsafe template form field: {name}")
        if isinstance(raw, dict) and _flow_selector_read_only(raw):
            raise HTTPException(403, f"Read-only form field: {name}")
        nested_schema = raw.get("schema") if isinstance(raw, dict) else None
        if not isinstance(nested_schema, list):
            continue
        if not isinstance(value, dict):
            raise HTTPException(400, f"{name} must be an object")
        _validate_flow_user_input(domain, step_id, nested_schema, value)


def _config_flow_resource_path(flow_kind: str, flow_id: str | None = None) -> str:
    if flow_kind == "options":
        base = "/api/config/config_entries/options/flow"
    elif flow_kind in {"create", "reconfigure"}:
        base = "/api/config/config_entries/flow"
    else:
        raise HTTPException(400, f"Unsupported flow_kind: {flow_kind}")
    return base if flow_id is None else f"{base}/{quote(flow_id, safe='')}"


def _flow_context_entry_id(flow: dict[str, Any]) -> str | None:
    context = flow.get("context")
    if isinstance(context, dict) and context.get("entry_id"):
        return str(context["entry_id"])
    return None


def _assert_flow_owner(
    flow: dict[str, Any],
    domain: str,
    flow_kind: str,
    item_id: str | None = None,
) -> None:
    if flow_kind != "options":
        actual = flow.get("handler")
        if actual != domain:
            raise HTTPException(403, f"Flow does not belong to requested integration {domain}")
        return

    entries = _config_entries_for_domain(domain)
    allowed_ids = {str(item.get("entry_id")) for item in entries if item.get("entry_id")}
    if item_id and item_id not in allowed_ids:
        raise HTTPException(404, f"Config Entry not found for {domain}: {item_id}")

    candidates = {
        str(value)
        for value in (flow.get("handler"), _flow_context_entry_id(flow))
        if value
    }
    matching = candidates & allowed_ids
    if not matching:
        raise HTTPException(403, f"Options flow does not belong to requested integration {domain}")
    if item_id and item_id not in matching:
        raise HTTPException(403, "Options flow does not belong to requested Config Entry")


def _sanitize_config_flow_result(
    domain: str,
    flow: Any,
    flow_kind: str = "create",
    item_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(flow, dict):
        raise HTTPException(502, "Home Assistant returned an invalid config-flow result")
    _assert_flow_owner(flow, domain, flow_kind, item_id)
    result = copy.deepcopy(flow)

    if "data_schema" in result:
        result["data_schema"] = _scrub_sensitive_schema_values(
            result.get("data_schema")
        )

    # Never expose arbitrary config-entry/options payloads.
    if result.get("type") == "create_entry" and isinstance(result.get("result"), dict):
        result["result"] = _safe_config_entry(result["result"])

    result["flow_kind"] = flow_kind
    if item_id:
        result["item_id"] = item_id
    return _redact_sensitive(result)


def _get_allowed_config_flow(
    domain: str,
    flow_id: str,
    flow_kind: str = "create",
    item_id: str | None = None,
) -> dict[str, Any]:
    flow = ha_request(
        "GET",
        _config_flow_resource_path(flow_kind, flow_id),
    )
    if not isinstance(flow, dict):
        raise HTTPException(502, "Home Assistant returned an invalid config-flow result")
    _assert_flow_owner(flow, domain, flow_kind, item_id)
    return flow


def _verify_options_config_entry(domain: str, item_id: str) -> dict[str, Any]:
    verified = next(
        (item for item in _config_entries_for_domain(domain, refresh=True) if str(item.get("entry_id")) == item_id),
        None,
    )
    if verified is None:
        raise HTTPException(502, "Options flow completed but the Config Entry could not be verified")
    return _safe_config_entry(verified)


def _verify_created_config_entry(
    domain: str,
    flow_result: dict[str, Any],
    before_ids: set[str],
) -> dict[str, Any]:
    entries = _config_entries_for_domain(domain, refresh=True)
    by_id = {str(item.get("entry_id")): item for item in entries if item.get("entry_id")}

    result_entry = flow_result.get("result")
    result_entry_id = result_entry.get("entry_id") if isinstance(result_entry, dict) else None
    if result_entry_id:
        verified = by_id.get(str(result_entry_id))
        if verified is None:
            raise HTTPException(502, "Config flow reported create_entry but the Config Entry could not be verified")
        return _safe_config_entry(verified)

    new_entries = [item for entry_id, item in by_id.items() if entry_id not in before_ids]
    if len(new_entries) != 1:
        raise HTTPException(
            502,
            f"Config flow completed but created Config Entry could not be identified uniquely ({len(new_entries)} candidates)",
        )
    return _safe_config_entry(new_entries[0])

def _verify_reconfigured_config_entry(
    domain: str,
    current_flow: dict[str, Any],
    flow_result: dict[str, Any],
) -> dict[str, Any] | None:
    context = current_flow.get("context")
    entry_id = context.get("entry_id") if isinstance(context, dict) else None
    if not entry_id:
        return None
    # Home Assistant reconfigure flows normally finish with this abort reason
    # after applying the entry update. Do not treat arbitrary aborts as success.
    if flow_result.get("type") != "abort" or flow_result.get("reason") != "reconfigure_successful":
        return None
    entries = _config_entries_for_domain(domain, refresh=True)
    verified = next((item for item in entries if str(item.get("entry_id")) == str(entry_id)), None)
    if verified is None:
        raise HTTPException(502, "Config flow reported successful reconfigure but the Config Entry could not be verified")
    return _safe_config_entry(verified)













_DEVICE_TOOLS_ASSIGN_STEPS = {"user", "select_entity", "modify_entity"}
_DEVICE_TOOLS_METADATA_MAX = 128










def _flow_field_suggested_value(field: dict[str, Any]) -> Any:
    description = field.get("description")
    if isinstance(description, dict) and "suggested_value" in description:
        value = description.get("suggested_value")
        if value is not None:
            return value
    for key in ("suggested_value", "default", "value"):
        if key in field and field.get(key) is not None:
            return field.get(key)
    return None


def _flow_select_values(field: dict[str, Any]) -> list[Any]:
    selector_data = field.get("selector")
    if not isinstance(selector_data, dict):
        return []
    select_data = selector_data.get("select")
    if not isinstance(select_data, dict):
        return []
    options = select_data.get("options")
    if not isinstance(options, list):
        return []
    result: list[Any] = []
    for option in options:
        result.append(option.get("value") if isinstance(option, dict) else option)
    return result


def _flow_selector_read_only(field: dict[str, Any]) -> bool:
    selector_data = field.get("selector")
    if not isinstance(selector_data, dict):
        return False
    for value in selector_data.values():
        if isinstance(value, dict) and value.get("read_only") is True:
            return True
    return False












































def _config_flow_recommended_request(entry: dict[str, Any]) -> dict[str, Any]:
    flow_kind = "options" if entry.get("supports_options") else (
        "reconfigure" if entry.get("supports_reconfigure") else "auto"
    )
    return {
        "operation": "execute",
        "payload": {
            "integration_domain": entry.get("domain"),
            "item_id": entry.get("entry_id"),
            "flow_kind": flow_kind,
            "changes": {},
        },
    }


def _config_flow_entry_descriptor(entry: dict[str, Any]) -> dict[str, Any]:
    safe = _safe_config_entry(entry)
    safe["entry_hash"] = config_hash(safe)
    safe["recommended_write"] = _config_flow_recommended_request(entry)
    return safe


def _config_flow_capabilities() -> dict[str, Any]:
    return {
        "plugin": "config_flow",
        "operations": ["capabilities", "list", "execute", "start", "get", "submit", "abort", "enable", "disable", "delete"],
        "flow_kinds": ["create", "reconfigure", "options", "auto"],
        "transport": "official Home Assistant config-entry/config-options flow REST API; Config Entry verification via config_entries/get",
        "generic_passthrough": False,
        "enable_disable": {"requires": ["integration_domain", "item_id", "expected_hash"], "hash_source":"fresh config_flow list", "semantics":"Reversible native config-entry enable/disable; no deletion or automatic restart. Never infer non-use from offline state."},
        "policy": "default allow; current Home Assistant flow schema controls accepted fields",
        "recommended_existing_entry_write": {
            "operation": "execute",
            "payload": {
                "integration_domain": "<domain when known>",
                "item_id": "<entry_id from list; preferred>",
                "selector": {"title": "<exact title; optional alternative to item_id>"},
                "flow_kind": "auto",
                "changes": {"<field from live HA form>": "<new value>"},
            },
            "behavior": "Server resolves the Config Entry, selects options/reconfigure, preserves recoverable current form values, follows safe form steps, submits requested changes, audits and verifies the Config Entry. If HA requires unrecoverable input the response is status=needs_input with the live schema instead of guessing.",
        },
        "delete_requires": ["integration_domain", "item_id", "expected_hash", "confirm_delete"],
        "delete_hash_source": "entry_hash from a fresh config_flow list (visible entry metadata)",
        "list_filters": ["integration_domain", "q"],
        "list_behavior": "Every existing entry includes recommended_write so clients do not need integration-specific instructions.",
    }


def _resolve_config_flow_entry(request: PluginConfigRequest) -> dict[str, Any]:
    entries, _cache_hit = _all_config_entries()
    domain = (request.integration_domain or "").strip() or None
    candidates = [item for item in entries if not domain or item.get("domain") == domain]

    entry_id = (request.item_id or "").strip()
    selector = request.selector or {}
    if not isinstance(selector, dict):
        raise HTTPException(422, "selector must be an object")
    allowed_selector_keys = {"entry_id", "title", "q", "domain"}
    unknown_selector_keys = set(selector) - allowed_selector_keys
    if unknown_selector_keys:
        raise HTTPException(422, {
            "message": "Unsupported config-flow selector fields",
            "unsupported": sorted(unknown_selector_keys),
            "supported": sorted(allowed_selector_keys),
        })

    selector_domain = selector.get("domain")
    if selector_domain:
        candidates = [item for item in candidates if item.get("domain") == selector_domain]
        domain = str(selector_domain)

    selector_entry_id = selector.get("entry_id")
    effective_entry_id = entry_id or (str(selector_entry_id).strip() if selector_entry_id else "")
    if effective_entry_id:
        matches = [item for item in candidates if str(item.get("entry_id")) == effective_entry_id]
    else:
        title = selector.get("title")
        q = selector.get("q")
        if title is not None:
            wanted = str(title).strip().casefold()
            matches = [item for item in candidates if str(item.get("title", "")).strip().casefold() == wanted]
        elif q is not None:
            needle = str(q).strip().casefold()
            matches = [
                item for item in candidates
                if needle and needle in " ".join(
                    str(item.get(key, "")) for key in ("title", "entry_id", "domain")
                ).casefold()
            ]
        elif len(candidates) == 1:
            matches = candidates
        else:
            matches = []

    if len(matches) == 1:
        return matches[0]

    safe_candidates = [_config_flow_entry_descriptor(item) for item in candidates[:25]]
    if not matches:
        raise HTTPException(404, {
            "message": "Config Entry could not be resolved uniquely",
            "integration_domain": domain,
            "selector": _redact_sensitive(selector),
            "candidates": safe_candidates, "candidate_count": len(candidates),
            "candidates_truncated": len(candidates) > len(safe_candidates),
            "hint": "Use item_id from config_flow list or an exact selector.title.",
        })
    raise HTTPException(409, {
        "message": "Config Entry selector is ambiguous",
        "integration_domain": domain,
        "matches": [_config_flow_entry_descriptor(item) for item in matches[:25]],
        "match_count": len(matches), "matches_truncated": len(matches) > 25,
        "hint": "Retry execute with item_id from the matching entry.",
    })


def _recover_flow_field_value(field: dict[str, Any]) -> tuple[bool, Any]:
    if "default" in field:
        return True, field.get("default")
    if "value" in field:
        return True, field.get("value")
    description = field.get("description")
    if isinstance(description, dict) and "suggested_value" in description:
        return True, description.get("suggested_value")
    if "suggested_value" in field:
        return True, field.get("suggested_value")
    return False, None


def _prepare_config_flow_form(schema: Any, changes: dict[str, Any]) -> tuple[dict[str, Any], set[str], list[str]]:
    if not isinstance(schema, list):
        raise HTTPException(502, "Home Assistant returned an invalid config-flow schema")
    payload: dict[str, Any] = {}
    applied: set[str] = set()
    missing_required: list[str] = []

    for field in schema:
        if not isinstance(field, dict):
            continue
        name = field.get("name")
        if not isinstance(name, str) or not name:
            continue
        nested = field.get("schema")
        if isinstance(nested, list):
            requested = changes.get(name)
            nested_changes = requested if isinstance(requested, dict) else {}
            nested_payload, nested_applied, nested_missing = _prepare_config_flow_form(nested, nested_changes)
            if nested_missing:
                missing_required.extend(f"{name}.{item}" for item in nested_missing)
            if nested_payload or field.get("required") or isinstance(requested, dict):
                payload[name] = nested_payload
            if isinstance(requested, dict) and nested_applied == set(requested):
                applied.add(name)
            continue

        if name in changes:
            payload[name] = changes[name]
            applied.add(name)
            continue

        has_value, current_value = _recover_flow_field_value(field)
        if has_value and (current_value is not None or not field.get("required")):
            payload[name] = current_value
        elif field.get("required"):
            missing_required.append(name)

    return payload, applied, missing_required



def _compare_config_flow_schema_values(
    schema: Any,
    expected: dict[str, Any],
    prefix: str = "",
) -> tuple[list[str], list[str], list[str]]:
    if not isinstance(schema, list):
        return [], [], [f"{prefix}{key}" for key in expected]
    by_name = {
        field.get("name"): field
        for field in schema
        if isinstance(field, dict) and isinstance(field.get("name"), str)
    }
    verified: list[str] = []
    mismatched: list[str] = []
    unavailable: list[str] = []
    for name, wanted in expected.items():
        path = f"{prefix}{name}"
        field = by_name.get(name)
        if not isinstance(field, dict):
            unavailable.append(path)
            continue
        nested = field.get("schema")
        if isinstance(wanted, dict) and isinstance(nested, list):
            v, m, u = _compare_config_flow_schema_values(nested, wanted, prefix=f"{path}.")
            verified.extend(v); mismatched.extend(m); unavailable.extend(u)
            continue
        has_value, current = _recover_flow_field_value(field)
        if not has_value:
            unavailable.append(path)
        elif current == wanted:
            verified.append(path)
        else:
            mismatched.append(path)
    return verified, mismatched, unavailable


def _verify_config_flow_values(
    entry: dict[str, Any],
    flow_kind: str,
    changes: dict[str, Any],
) -> dict[str, Any]:
    domain = str(entry.get("domain"))
    entry_id = str(entry.get("entry_id"))
    start_payload = {"handler": entry_id} if flow_kind == "options" else {
        "handler": domain,
        "entry_id": entry_id,
    }
    flow_id = None
    try:
        flow = ha_request("POST", _config_flow_resource_path(flow_kind), start_payload)
        if not isinstance(flow, dict):
            return {"status": "unavailable", "verified_fields": [], "mismatched_fields": [], "unavailable_fields": sorted(changes)}
        flow_id = flow.get("flow_id") if isinstance(flow.get("flow_id"), str) else None
        _assert_flow_owner(flow, domain, flow_kind, entry_id)
        if flow.get("type") == "menu" and flow_id:
            branch = _config_flow_select_menu_branch(flow_kind, start_payload, flow, changes, domain, entry_id)
            if branch:
                flow = ha_request("POST", _config_flow_resource_path(flow_kind, flow_id), {"next_step_id": branch})
                _assert_flow_owner(flow, domain, flow_kind, entry_id)
        if flow.get("type") != "form":
            return {"status": "unavailable", "verified_fields": [], "mismatched_fields": [], "unavailable_fields": sorted(changes)}
        verified, mismatched, unavailable = _compare_config_flow_schema_values(flow.get("data_schema"), changes)
        status = "verified" if len(verified) == len(changes) and not mismatched and not unavailable else (
            "mismatch" if mismatched else "partial"
        )
        return {
            "status": status,
            "verified_fields": sorted(verified),
            "mismatched_fields": sorted(mismatched),
            "unavailable_fields": sorted(unavailable),
        }
    except Exception as exc:
        return {
            "status": "unavailable",
            "verified_fields": [],
            "mismatched_fields": [],
            "unavailable_fields": sorted(changes),
            "error_type": type(exc).__name__,
        }
    finally:
        if flow_id:
            try:
                ha_request("DELETE", _config_flow_resource_path(flow_kind, flow_id))
            except Exception:
                pass


def _config_flow_needs_input(
    *,
    entry: dict[str, Any],
    flow_kind: str,
    flow: dict[str, Any],
    remaining_changes: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    safe = _sanitize_config_flow_result(
        str(entry.get("domain")),
        flow,
        flow_kind,
        str(entry.get("entry_id")),
    )
    return {
        "status": "needs_input",
        "reason": reason,
        "entry": _config_flow_entry_descriptor(entry),
        "flow_kind": flow_kind,
        "remaining_changes": _redact_sensitive(remaining_changes),
        "current_step": safe,
        "recommended_next_request": {
            "operation": "execute",
            "payload": {
                "integration_domain": entry.get("domain"),
                "item_id": entry.get("entry_id"),
                "flow_kind": flow_kind,
                "changes": _redact_sensitive(remaining_changes),
            },
        },
    }


def _config_flow_continuation(entry, flow_kind, flow, remaining, applied, steps, reason):
    result = _config_flow_needs_input(entry=entry, flow_kind=flow_kind, flow=flow,
                                      remaining_changes=remaining, reason=reason)
    flow_id = flow.get("flow_id")
    if not isinstance(flow_id, str) or not flow_id:
        return result
    identity = {"integration_domain": entry["domain"], "item_id": entry["entry_id"],
                "flow_kind": flow_kind, "flow_id": flow_id}
    result.update({"continuation_available": True, "submitted_fields": list(applied),
                   "steps": steps, "verified": False,
                   "recommended_next_request": {"operation": "get", "payload": identity},
                   "continue_with": {"operation": "submit", "payload": identity},
                   "cancel_with": {"operation": "abort", "payload": identity}})
    # No automatic replay of fields or unredacted input in a continuation.
    audit_event("config_flow_execute", f"{entry['domain']}:{entry['entry_id']}", "partial",
                {"flow_kind": flow_kind, "reason": reason, "submitted_fields": list(applied)})
    return result


def _config_flow_menu_choices(menu: dict[str, Any]) -> set[str]:
    raw = menu.get("menu_options") or []
    if isinstance(raw, dict):
        raw = list(raw)
    options = list(raw) if isinstance(raw, list) else []
    for field in menu.get("data_schema") or []:
        if isinstance(field, dict) and field.get("name") == "next_step_id":
            options.extend(field.get("options") or [])
    choices = set()
    for option in options:
        key = option.get("value") if isinstance(option, dict) else (option[0] if isinstance(option, (list, tuple)) and option else option)
        if isinstance(key, str) and key and not re.search(r"delete|remove|reset|purge|destroy", key, re.I):
            choices.add(key)
    return choices


def _config_flow_select_menu_branch(flow_kind: str, start_payload: dict[str, Any],
                                    menu: dict[str, Any], changes: dict[str, Any],
                                    domain: str, entry_id: str) -> str | None:
    # Probe candidates in ephemeral flows, never submit a field-bearing form.
    # The only accepted branch uniquely exposes requested field names.
    choices = sorted(_config_flow_menu_choices(menu))
    # Never select from a partial inventory. A failed probe is unknown, not
    # evidence that a branch lacks the requested fields. Manual native
    # continuation is available through get/submit/abort on the original flow.
    matched = []
    deadline = time.monotonic() + 20.0
    for choice in choices:
        if time.monotonic() >= deadline:
            return None
        probe_id = None
        cleanup_failed = False
        try:
            probe = ha_request("POST", _config_flow_resource_path(flow_kind), start_payload,
                               timeout=min(10, max(0.1, deadline-time.monotonic())))
            if not isinstance(probe, dict):
                return None
            _assert_flow_owner(probe, domain, flow_kind, entry_id)
            probe_id = probe.get("flow_id")
            if probe.get("type") != "menu" or not isinstance(probe_id, str) or probe_id == menu.get("flow_id"):
                probe_id = None
                return None
            if choice not in _config_flow_menu_choices(probe):
                return None
            result = ha_request("POST", _config_flow_resource_path(flow_kind, probe_id), {"next_step_id": choice},
                                timeout=min(10, max(0.1, deadline-time.monotonic())))
            _assert_flow_owner(result, domain, flow_kind, entry_id)
            if result.get("type") != "form":
                return None
            names = {f.get("name") for f in result.get("data_schema") or [] if isinstance(f, dict)}
            if names.intersection(changes):
                matched.append(choice)
                if len(matched) > 1:
                    return None
        except Exception:
            return None
        finally:
            if probe_id:
                try:
                    ha_request("DELETE", _config_flow_resource_path(flow_kind, probe_id), timeout=5)
                except Exception:
                    # No branch selection if probe cleanup cannot be verified.
                    cleanup_failed = True
        if cleanup_failed:
            return None
    return matched[0] if len(matched) == 1 else None



def _execute_config_flow(request: PluginConfigRequest) -> dict[str, Any]:
    started = time.perf_counter()
    entry = _resolve_config_flow_entry(request)
    domain = str(entry.get("domain"))
    if domain.strip().casefold() == "ha_mcp_forge":
        raise HTTPException(403, "Forge connection management is local only")
    entry_id = str(entry.get("entry_id"))
    changes = request.changes or {}
    if not isinstance(changes, dict) or not changes:
        raise HTTPException(422, {
            "message": "changes must contain at least one field",
            "recommended_request": _config_flow_recommended_request(entry),
        })

    requested_kind = (request.flow_kind or "auto").strip()
    if requested_kind == "auto":
        if entry.get("supports_options") is True:
            flow_kind = "options"
        elif entry.get("supports_reconfigure") is True:
            flow_kind = "reconfigure"
        else:
            raise HTTPException(409, {
                "message": "Config Entry does not advertise an editable options/reconfigure flow",
                "entry": _config_flow_entry_descriptor(entry),
            })
    elif requested_kind in {"options", "reconfigure"}:
        flow_kind = requested_kind
    else:
        raise HTTPException(400, {
            "message": "execute supports flow_kind auto/options/reconfigure only",
            "flow_kind": requested_kind,
        })

    if flow_kind == "options" and entry.get("supports_options") is False:
        raise HTTPException(409, "Config Entry does not advertise options support")
    if flow_kind == "reconfigure" and entry.get("supports_reconfigure") is False:
        raise HTTPException(409, "Config Entry does not advertise reconfigure support")

    if flow_kind == "options":
        start_payload: dict[str, Any] = {"handler": entry_id}
    else:
        start_payload = {"handler": domain, "entry_id": entry_id}

    flow: dict[str, Any] | None = None
    flow_id: str | None = None
    remaining = copy.deepcopy(changes)
    applied_fields: list[str] = []
    steps: list[dict[str, Any]] = []

    try:
        flow = ha_request("POST", _config_flow_resource_path(flow_kind), start_payload)
        if not isinstance(flow, dict):
            raise HTTPException(502, "Home Assistant returned an invalid config-flow result")
        _assert_flow_owner(flow, domain, flow_kind, entry_id)
        flow_id = flow.get("flow_id") if isinstance(flow.get("flow_id"), str) else None

        seen_states: set[tuple[str, tuple[str, ...]]] = set()
        deadline = time.monotonic() + 30.0
        while True:
            flow_type = flow.get("type")
            if flow_type in {"form", "menu"} and time.monotonic() >= deadline:
                return _config_flow_continuation(entry, flow_kind, flow, remaining, applied_fields, steps,
                                                 "Automatic processing time budget reached")
            if flow_type == "menu":
                menu_state = ("menu:" + str(flow.get("step_id") or ""), tuple(sorted(remaining)))
                if menu_state in seen_states:
                    return _config_flow_continuation(entry, flow_kind, flow, remaining, applied_fields, steps,
                                                     "Repeated menu; explicit selection required")
                seen_states.add(menu_state)
                branch = _config_flow_select_menu_branch(flow_kind, start_payload, flow, remaining, domain, entry_id)
                if not branch or not flow_id:
                    return _config_flow_continuation(entry, flow_kind, flow, remaining, applied_fields, steps,
                                                     "Menu branch cannot be resolved uniquely from requested fields")
                steps.append({"step_id": str(flow.get("step_id") or ""),
                    "selected_menu_branch": branch})
                flow = ha_request("POST", _config_flow_resource_path(flow_kind, flow_id), {"next_step_id": branch})
                _assert_flow_owner(flow, domain, flow_kind, entry_id)
                continue
            if flow_type != "form":
                break
            step_id = str(flow.get("step_id") or "")
            state_key = (step_id, tuple(sorted(remaining)))
            if state_key in seen_states:
                result = _config_flow_needs_input(
                    entry=entry,
                    flow_kind=flow_kind,
                    flow=flow,
                    remaining_changes=remaining,
                    reason="Home Assistant returned the same form step without consuming the requested changes",
                )
                if flow_id:
                    try:
                        ha_request("DELETE", _config_flow_resource_path(flow_kind, flow_id))
                    except Exception:
                        pass
                return result
            seen_states.add(state_key)

            payload, applied, missing_required = _prepare_config_flow_form(flow.get("data_schema"), remaining)
            if domain == "template":
                _validate_flow_user_input(domain, step_id, flow.get("data_schema"), {key: payload[key] for key in applied})
            if missing_required:
                result = _config_flow_needs_input(
                    entry=entry,
                    flow_kind=flow_kind,
                    flow=flow,
                    remaining_changes=remaining,
                    reason=f"Required HA fields have no recoverable current value: {sorted(missing_required)}",
                )
                if flow_id:
                    try:
                        ha_request("DELETE", _config_flow_resource_path(flow_kind, flow_id))
                    except Exception:
                        pass
                return result

            if applied:
                for key in sorted(applied):
                    remaining.pop(key, None)
                    applied_fields.append(key)

            steps.append({
                "step_id": step_id,
                "submitted_fields": sorted(payload),
                "changed_fields": sorted(applied),
            })

            if not flow_id:
                raise HTTPException(502, "Home Assistant config flow has no flow_id")
            flow = ha_request("POST", _config_flow_resource_path(flow_kind, flow_id), payload)
            if not isinstance(flow, dict):
                raise HTTPException(502, "Home Assistant returned an invalid config-flow result")
            _assert_flow_owner(flow, domain, flow_kind, entry_id)
            if isinstance(flow.get("flow_id"), str):
                flow_id = flow.get("flow_id")

        completed = False
        verified_entry = None
        if flow.get("type") == "create_entry" and flow_kind == "options":
            _invalidate_config_entry_cache()
            verified_entry = _verify_options_config_entry(domain, entry_id)
            completed = True
        elif flow_kind == "reconfigure" and flow.get("type") == "abort" and flow.get("reason") == "reconfigure_successful":
            _invalidate_config_entry_cache()
            current_context = {"context": {"entry_id": entry_id}}
            verified_entry = _verify_reconfigured_config_entry(domain, current_context, flow)
            completed = verified_entry is not None

        if remaining:
            result = {
                "status": "partial" if completed and applied_fields else "needs_input",
                "reason": "Requested fields were not offered by the completed HA flow" if completed else "Requested fields have not yet been offered by the HA flow",
                "entry": _config_flow_entry_descriptor(entry),
                "flow_kind": flow_kind,
                "applied_fields": applied_fields,
                "remaining_changes": _redact_sensitive(remaining),
                "steps": steps,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            }
            if flow.get("type") == "form":
                result["current_step"] = _sanitize_config_flow_result(domain, flow, flow_kind, entry_id)
            if flow_id and not completed:
                try:
                    ha_request("DELETE", _config_flow_resource_path(flow_kind, flow_id))
                except Exception:
                    pass
            audit_event("config_flow_execute", f"{domain}:{entry_id}", "partial" if applied_fields else "failed", _redact_sensitive(result))
            return result

        if not completed:
            result = _config_flow_needs_input(
                entry=entry,
                flow_kind=flow_kind,
                flow=flow,
                remaining_changes=remaining,
                reason=f"HA flow ended with type={flow.get('type')} reason={flow.get('reason')}",
            )
            if flow_id:
                try:
                    ha_request("DELETE", _config_flow_resource_path(flow_kind, flow_id))
                except Exception:
                    pass
            return result

        value_verification = _verify_config_flow_values(entry, flow_kind, changes)
        value_status = value_verification.get("status")
        fully_verified = value_status == "verified"
        result_status = "changed" if fully_verified else (
            "verification_failed" if value_status == "mismatch" else "changed_unverified"
        )
        result = {
            "status": result_status,
            "integration_domain": domain,
            "item_id": entry_id,
            "flow_kind": flow_kind,
            "entry": _config_flow_entry_descriptor(entry),
            "applied_fields": applied_fields,
            "verified_config_entry": verified_entry,
            "entry_verified": verified_entry is not None,
            "value_verification": value_verification,
            "verified": fully_verified,
            "steps": steps,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        }
        audit = audit_event(
            "config_flow_execute",
            f"{domain}:{entry_id}",
            "success" if fully_verified else ("failed" if value_status == "mismatch" else "partial"),
            _redact_sensitive(result),
        )
        result["audit_event_id"] = audit["event_id"]
        return result
    except Exception as exc:
        if flow_id:
            try:
                ha_request("DELETE", _config_flow_resource_path(flow_kind, flow_id))
            except Exception:
                pass
        audit_event(
            "config_flow_execute",
            f"{domain}:{entry_id}",
            "failed",
            {"flow_kind": flow_kind, "requested_fields": sorted(changes)},
            error=exc,
        )
        raise





def _config_flow_adapter(request: PluginConfigRequest):
    if request.operation == "capabilities":
        return _config_flow_capabilities()

    if request.operation == "list":
        started = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            handlers_future = executor.submit(ha_request, "GET", "/api/config/config_entries/flow_handlers")
            entries_future = executor.submit(_all_config_entries)
            handlers = handlers_future.result() or []
            all_entries, cache_hit = entries_future.result()
        handler_domains: set[str] = set()
        if isinstance(handlers, list):
            for item in handlers:
                if isinstance(item, str):
                    handler_domains.add(item)
                elif isinstance(item, dict):
                    candidate = item.get("handler") or item.get("domain")
                    if isinstance(candidate, str):
                        handler_domains.add(candidate)

        domain_filter = (request.integration_domain or "").strip() or None
        q = (request.q or "").strip().casefold()

        entries_by_domain: dict[str, list[dict[str, Any]]] = {}
        for item in all_entries:
            domain = item.get("domain")
            if isinstance(domain, str):
                entries_by_domain.setdefault(domain, []).append(item)

        domains = set(entries_by_domain) | handler_domains
        if domain_filter:
            domains = {domain for domain in domains if domain == domain_filter}

        integrations: list[dict[str, Any]] = []
        entry_count = 0
        for domain in sorted(domains):
            raw_entries = entries_by_domain.get(domain, [])
            if q:
                domain_matches = q in domain.casefold()
                matched_entries = [
                    item for item in raw_entries
                    if q in " ".join(str(item.get(key, "")) for key in ("title", "entry_id", "domain")).casefold()
                ]
                if not domain_matches and not matched_entries:
                    continue
                visible_entries = raw_entries if domain_matches else matched_entries
            else:
                visible_entries = raw_entries

            described = [_config_flow_entry_descriptor(item) for item in visible_entries]
            entry_count += len(described)
            integrations.append({
                "domain": domain,
                "create_supported": domain in handler_domains,
                "entries_total": len(described),
                "entries_truncated": False,
                "existing_entries": described,
            })

        # Bound expensive discovery responses. Domain filtering happens above.
        # Page by integration; the last page may contain multiple config entries.
        page_offset = max(0, int((request.payload or {}).get("offset", 0)))
        page_limit = max(1, int((request.payload or {}).get("limit", len(integrations) or 1)))
        total_integrations = len(integrations)
        integrations = integrations[page_offset:page_offset + page_limit]
        return {
            "plugin": "config_flow",
            "page_offset": page_offset,
            "page_limit": page_limit,
            "total_integrations": total_integrations,
            "next_offset": page_offset + page_limit if page_offset + page_limit < total_integrations else None,
            "policy": "default_allow",
            "flow_kinds": ["create", "reconfigure", "options", "auto"],
            "recommended_operation": "execute",
            "integrations": integrations,
            "entry_count": entry_count,
            "count": len(integrations),
            "cache": "hit" if cache_hit else "miss",
            "cache_ttl_seconds": CONFIG_ENTRY_CACHE_TTL,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            "guidance": "For an existing entry use its recommended_write request and fill only changes. No integration-specific GPT instructions are required.",
        }

    if request.operation == "execute":
        return _execute_config_flow(request)

    domain = request.integration_domain
    if not domain:
        raise HTTPException(400, "integration_domain is required")

    if domain.strip().casefold() == "ha_mcp_forge":
        raise HTTPException(403, "Forge connection management is local only")

    if request.operation in {"enable", "disable"}:
        entry_id = (request.item_id or "").strip()
        if (domain in _PROTECTED_INTEGRATION_DISPATCH_DOMAINS | {"api", "http", "recorder", "frontend", "websocket_api"}
                or not entry_id or not isinstance(request.expected_hash, str)
                or not re.fullmatch(r"[a-f0-9]{64}", request.expected_hash)):
            raise HTTPException(422, "Exact non-protected config entry, domain and current entry_hash required")
        if request.changes is not None or request.selector is not None or request.confirm_delete:
            raise HTTPException(422, "Enable/disable accepts only the exact existing entry and hash")
        def read_entry():
            rows = _config_entries_for_domain(domain, refresh=True)
            matches = [r for r in rows if r.get("entry_id") == entry_id]
            if len(matches) != 1:
                raise HTTPException(404, "Exact config entry not found")
            return _safe_config_entry(matches[0])
        before = read_entry()
        if config_hash(before) != request.expected_hash:
            raise HTTPException(409, "Config entry changed; list again")
        if before.get("source") in {"ignore", "system"} or "disabled_by" not in before or before["disabled_by"] not in (None, "user"):
            raise HTTPException(403, "Ignored, system-managed or integration-disabled entries cannot be changed here")
        desired = "user" if request.operation == "disable" else None
        if before["disabled_by"] == desired:
            return {"status":"unchanged", "entry":before, "verified":True, "require_restart":False}
        saved = backup_json("config_entry_state", entry_id, before)
        details = {"operation":request.operation,"before":before,"backup":str(saved.relative_to(BACKUP_ROOT))}
        if read_entry() != before:
            raise HTTPException(409, "Config entry changed during preparation")
        intent = audit_event("config_entry_"+request.operation, f"{domain}:{entry_id}", "dispatching", details, durable=True)
        try:
            result = ha_ws_command({"type":"config_entries/disable", "entry_id":entry_id, "disabled_by":desired}, timeout=30)
            after = read_entry()
            if not isinstance(result,dict) or type(result.get("require_restart")) is not bool or after.get("disabled_by") != desired:
                raise HTTPException(502, "Config entry state not verified; inspect before retrying")
            report = {"status":"changed", "entry":after, "verified":True,"require_restart":result["require_restart"],"backup":details["backup"]}
            audit = audit_event("config_entry_"+request.operation, f"{domain}:{entry_id}", "verified", {**report,"dispatch_event_id":intent["event_id"]}, durable=True)
            return {**report,"audit_event_id":audit["event_id"]}
        except Exception as exc:
            audit_event("config_entry_"+request.operation,f"{domain}:{entry_id}","uncertain",details,error=exc,durable=True)
            raise HTTPException(502,{"code":"upstream_outcome_unknown","message":"Inspect config entry before retrying","backup":details["backup"]}) from exc

    if request.operation == "delete":
        if request.confirm_delete is not True or not request.expected_hash:
            raise HTTPException(403, "Config entry deletion requires confirm_delete=true and expected_hash from list")
        entry_id = (request.item_id or "").strip()
        if not entry_id:
            raise HTTPException(400, "item_id is required for config_flow delete")

        entries = _config_entries_for_domain(domain)
        before = next(
            (
                item
                for item in entries
                if str(item.get("entry_id")) == entry_id
            ),
            None,
        )
        if before is None:
            raise HTTPException(
                404,
                f"Config Entry not found for {domain}: {entry_id}",
            )

        safe_before = _safe_config_entry(before)
        actual_hash = config_hash(safe_before)
        if request.expected_hash != actual_hash:
            raise HTTPException(409, {"code": "stale_config_entry", "current_hash": actual_hash})

        try:
            result = ha_request(
                "DELETE",
                f"/api/config/config_entries/entry/{quote(entry_id, safe='')}",
            )

            remaining = next(
                (
                    item
                    for item in _config_entries_for_domain(domain)
                    if str(item.get("entry_id")) == entry_id
                ),
                None,
            )

            if remaining is not None:
                raise HTTPException(
                    502,
                    "Config Entry still exists after delete",
                )

            audit = audit_event(
                "config_entry_delete",
                f"{domain}:{entry_id}",
                "success",
                {
                    "before": safe_before,
                    "home_assistant_result": result,
                },
            )

            return {
                "status": "deleted",
                "integration_domain": domain,
                "item_id": entry_id,
                "entry": safe_before,
                "verified": True,
                "home_assistant_result": result,
                "audit_event_id": audit["event_id"],
            }

        except Exception as exc:
            audit_event(
                "config_entry_delete",
                f"{domain}:{entry_id}",
                "failed",
                {"before": safe_before},
                error=exc,
            )
            raise

    def resolve_flow_kind() -> str:
        explicit = request.flow_kind
        if explicit is not None:
            if explicit not in {"create", "reconfigure", "options"}:
                raise HTTPException(400, {
                    "message": "Unsupported config_flow kind",
                    "flow_kind": explicit,
                    "supported": ["create", "reconfigure", "options"],
                })
            if explicit == "create" and request.item_id:
                raise HTTPException(400, "flow_kind=create must not include item_id")
            if explicit in {"reconfigure", "options"} and not request.item_id:
                raise HTTPException(400, f"item_id is required for flow_kind={explicit}")
            return explicit
        # Backwards compatibility: the old API used item_id to mean reconfigure.
        return "reconfigure" if request.item_id else "create"

    flow_kind = resolve_flow_kind()
    entry_id = (request.item_id or "").strip() or None

    if flow_kind in {"reconfigure", "options"}:
        target_entry = next(
            (item for item in _config_entries_for_domain(domain) if str(item.get("entry_id")) == entry_id),
            None,
        )
        if target_entry is None:
            raise HTTPException(404, f"Config Entry not found for {domain}: {entry_id}")
        if flow_kind == "options" and target_entry.get("supports_options") is False:
            raise HTTPException(409, f"Config Entry does not advertise options support: {entry_id}")

    if request.operation == "start":
        before_entries = _config_entries_for_domain(domain)
        before_ids = {str(item.get("entry_id")) for item in before_entries if item.get("entry_id")}
        try:
            if flow_kind == "options":
                start_payload: dict[str, Any] = {"handler": entry_id}
            else:
                start_payload = {"handler": domain}
                if flow_kind == "reconfigure":
                    start_payload["entry_id"] = entry_id

            result = ha_request(
                "POST",
                _config_flow_resource_path(flow_kind),
                start_payload,
            )

            verified_entry = None
            if isinstance(result, dict) and result.get("type") == "create_entry":
                if flow_kind == "create":
                    verified_entry = _verify_created_config_entry(domain, result, before_ids)
                elif flow_kind == "options" and entry_id:
                    verified_entry = _verify_options_config_entry(domain, entry_id)

            safe = _sanitize_config_flow_result(domain, result, flow_kind, entry_id)
            details: dict[str, Any] = {
                "flow_id": result.get("flow_id") if isinstance(result, dict) else None,
                "result_type": result.get("type") if isinstance(result, dict) else None,
                "step_id": result.get("step_id") if isinstance(result, dict) else None,
                "flow_kind": flow_kind,
                "entry_id": entry_id,
            }
            if verified_entry is not None:
                details["verified_config_entry"] = verified_entry
                safe["verified_config_entry"] = verified_entry
                safe["verified"] = True
            audit = audit_event("config_flow_start", domain, "success", details)
            safe["audit_event_id"] = audit["event_id"]
            return safe
        except Exception as exc:
            audit_event(
                "config_flow_start",
                domain,
                "failed",
                {"flow_kind": flow_kind, "entry_id": entry_id},
                error=exc,
            )
            raise

    flow_id = request.flow_id
    if not flow_id:
        raise HTTPException(400, "flow_id is required")

    if request.operation == "get":
        current = _get_allowed_config_flow(domain, flow_id, flow_kind, entry_id)
        return _sanitize_config_flow_result(domain, current, flow_kind, entry_id)

    if request.operation == "abort":
        try:
            current = _get_allowed_config_flow(domain, flow_id, flow_kind, entry_id)
            ha_request("DELETE", _config_flow_resource_path(flow_kind, flow_id))
            audit = audit_event(
                "config_flow_abort",
                f"{domain}:{flow_id}",
                "success",
                {
                    "step_id": current.get("step_id"),
                    "result_type": current.get("type"),
                    "flow_kind": flow_kind,
                    "entry_id": entry_id,
                },
            )
            return {
                "status": "aborted",
                "integration_domain": domain,
                "flow_id": flow_id,
                "flow_kind": flow_kind,
                "item_id": entry_id,
                "audit_event_id": audit["event_id"],
            }
        except Exception as exc:
            audit_event(
                "config_flow_abort",
                f"{domain}:{flow_id}",
                "failed",
                {"flow_kind": flow_kind, "entry_id": entry_id},
                error=exc,
            )
            raise

    if request.operation == "submit":
        current = _get_allowed_config_flow(domain, flow_id, flow_kind, entry_id)
        if current.get("type") not in {"form", "menu"}:
            raise HTTPException(400, f"Only form or menu steps can be submitted; current type={current.get('type')}")
        step_id = current.get("step_id")
        if not isinstance(step_id, str):
            raise HTTPException(502, "Home Assistant form step has no valid step_id")
        user_input = request.user_input or {}
        if current.get("type") == "menu":
            choice = user_input.get("next_step_id")
            if set(user_input) != {"next_step_id"} or not isinstance(choice, str) or choice not in _config_flow_menu_choices(current):
                raise HTTPException(400, "Menu selection must be one advertised non-destructive next_step_id")
        else:
            _validate_flow_user_input(domain, step_id, current.get("data_schema"), user_input)
        before_entries = _config_entries_for_domain(domain)
        before_ids = {str(item.get("entry_id")) for item in before_entries if item.get("entry_id")}
        try:
            result = ha_request(
                "POST",
                _config_flow_resource_path(flow_kind, flow_id),
                user_input,
            )
            verified_entry = None
            if isinstance(result, dict) and result.get("type") == "create_entry":
                if flow_kind == "create":
                    verified_entry = _verify_created_config_entry(domain, result, before_ids)
                elif flow_kind == "options" and entry_id:
                    verified_entry = _verify_options_config_entry(domain, entry_id)
            elif isinstance(result, dict) and flow_kind == "reconfigure":
                verified_entry = _verify_reconfigured_config_entry(domain, current, result)

            safe = _sanitize_config_flow_result(domain, result, flow_kind, entry_id)
            details: dict[str, Any] = {
                "flow_id": flow_id,
                "step_id": step_id,
                "submitted_fields": sorted(user_input),
                "result_type": result.get("type") if isinstance(result, dict) else None,
                "next_step_id": result.get("step_id") if isinstance(result, dict) else None,
                "flow_kind": flow_kind,
                "entry_id": entry_id,
            }
            if verified_entry is not None:
                details["verified_config_entry"] = verified_entry
                safe["verified_config_entry"] = verified_entry
                safe["verified"] = True
            audit = audit_event("config_flow_submit", f"{domain}:{flow_id}", "success", details)
            safe["audit_event_id"] = audit["event_id"]
            return safe
        except Exception as exc:
            audit_event(
                "config_flow_submit",
                f"{domain}:{flow_id}",
                "failed",
                {
                    "step_id": step_id,
                    "submitted_fields": sorted(user_input),
                    "flow_kind": flow_kind,
                    "entry_id": entry_id,
                },
                error=exc,
            )
            raise

    raise HTTPException(400, "config_flow supports capabilities/list/execute/start/get/submit/abort/enable/disable/delete only")


def _finish_recorder_clear(ids, upstream_error=None):
    if __package__:
        from .recorder_clear_verify import verify_absent
    else:
        from recorder_clear_verify import verify_absent
    evidence=verify_absent(ids,_ha_ws_command_uncached,time.sleep)
    event_id=None
    # Keep the original timeout in a separate audit event; do not silently
    # convert transport uncertainty into success without database evidence.
    if upstream_error:
        try:audit_event("recorder_clear_statistics",",".join(ids),"uncertain",{"statistic_ids":ids,"upstream_error":upstream_error})
        except Exception:pass
    try:
        event_id=audit_event("recorder_clear_statistics",",".join(ids),"success" if evidence["verified"] else "uncertain",{"statistic_ids":ids,"verification":evidence}).get("event_id")
    except Exception:pass
    return {"status":"clear_statistics_completed" if evidence["verified"] else "outcome_unknown","phase":"done" if evidence["verified"] else "readback",
            "verified":evidence["verified"],"verification_required":not evidence["verified"],"outcome_unknown":not evidence["verified"],"readback":evidence,
            "statistic_ids":ids,"audit_event_id":event_id,**({"home_assistant_error":upstream_error} if upstream_error else {})}


_RECORDER_METADATA_LOCK = threading.RLock()


def _recorder_metadata_get(statistic_id: str | None) -> dict[str, Any]:
    if not isinstance(statistic_id, str) or not re.fullmatch(r"[a-zA-Z0-9_]+[.:][a-zA-Z0-9_]+", statistic_id):
        raise HTTPException(422, "A valid statistic ID is required")
    rows = ha_ws_command({"type": "recorder/get_statistics_metadata", "statistic_ids": [statistic_id]}, timeout=30)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(502, "Invalid recorder metadata response")
    matches = [row for row in rows if row.get("statistic_id") == statistic_id]
    if len(matches) != 1:
        raise HTTPException(404 if not matches else 502, "Statistic metadata must exist uniquely")
    metadata = matches[0]
    if not {"statistics_unit_of_measurement", "unit_class"} <= metadata.keys():
        raise HTTPException(501, "Native metadata does not expose the stored unit and unit class")
    return {"plugin": "recorder", "metadata": metadata, "hash": config_hash(metadata)}


def _recorder_metadata_patch(request: PluginConfigRequest) -> dict[str, Any]:
    # This is a metadata correction, not a numerical conversion or merge.
    changes = request.changes
    if not isinstance(changes, dict) or set(changes) != {"unit_of_measurement", "unit_class"}:
        raise HTTPException(422, "Specify exactly unit_of_measurement and unit_class (nullable)")
    if any(v is not None and (not isinstance(v, str) or not v.strip() or len(v) > 100 or any(ord(c) < 32 for c in v)) for v in changes.values()):
        raise HTTPException(422, "Invalid unit metadata")
    if (request.payload or {}).get("confirm_metadata_only") is not True or not request.expected_hash:
        raise HTTPException(422, "expected_hash and confirm_metadata_only=true required; values will not be converted")
    with _RECORDER_METADATA_LOCK:
        before = _recorder_metadata_get(request.item_id)
        if before["hash"] != request.expected_hash:
            raise HTTPException(409, "Recorder metadata changed; read again")
        old = before["metadata"]
        wanted = {"statistics_unit_of_measurement": changes["unit_of_measurement"], "unit_class": changes["unit_class"]}
        if all(old[k] == v for k, v in wanted.items()):
            return {**before, "status": "unchanged", "verified": True}
        backup = _plugin_backup("recorder", request.item_id, old)
        audit_event("recorder_metadata_patch", request.item_id, "intent", {"backup": backup, "old_hash": before["hash"], "changes": changes}, durable=True)
        if _recorder_metadata_get(request.item_id)["hash"] != before["hash"]:
            raise HTTPException(409, "Recorder metadata changed before write")
        try:
            ha_ws_command({"type": "recorder/update_statistics_metadata", "statistic_id": request.item_id, **changes}, timeout=60)
            after = _recorder_metadata_get(request.item_id)
            if any(after["metadata"].get(k) != v for k, v in wanted.items()):
                raise HTTPException(502, "Recorder metadata readback differs")
            event = audit_event("recorder_metadata_patch", request.item_id, "success", {"backup": backup, "new_hash": after["hash"]}, durable=True)
        except Exception as exc:
            # Never repeat a possibly applied write or overwrite concurrent HA changes.
            audit_event("recorder_metadata_patch", request.item_id, "uncertain", {"backup": backup}, error=exc, durable=True)
            raise HTTPException(502, {"code": "upstream_outcome_unknown", "message": "Metadata write not verified; inspect before retry or restoration", "backup": backup}) from exc
        return {**after, "status": "changed", "verified": True, "backup": backup, "old_hash": before["hash"], "audit_event_id": event["event_id"], "numeric_values_converted": False}


def manage_plugin_config(request: PluginConfigRequest):
    try:



        if request.plugin == "recorder":
            try:
                if request.operation == "capabilities":
                    return {
                        "status": "ok",
                        "plugin": "recorder",
                        "operations": ["capabilities", "get", "patch", "clear_statistics", "merge_import", "native_prepend", "native_prepend_rollback"],
                        "native_prepend": {"preview": "@statistics_native_prepend_plan", "confirmed_plan_and_full_backup_required": True, "minimum_ha_version": "2026.12.3", "no_existing_row_overwrite": True, "zero_recorded_delta_boundary_gap_supported": True,
                                           "rollback": "native_prepend_rollback; verified persisted range only"},
                        "metadata_write": {"operation": "patch", "confirmation": "confirm_metadata_only", "converts_values": False},
                        "native_read_commands": sorted(_NATIVE_INTEGRATION_READS["recorder"]),
                        "read_transport": {"type": "integration", "domain": "recorder"},
                        "admin_required": True,
                        "transport": "direct Home Assistant WebSocket recorder/clear_statistics",
                        "generic_ws_helper_used": False,
                        "response_policy": "JSON-safe primitives only; no raw WebSocket frames",
                    }

                if request.operation == "get":
                    return _recorder_metadata_get(request.item_id)
                if request.operation == "patch":
                    return _recorder_metadata_patch(request)
                if request.operation == "merge_import":
                    return _statistics_merge_import(request)
                if request.operation == "native_prepend":
                    return _native_prepend_import(request)
                if request.operation == "native_prepend_rollback":
                    return _native_prepend_rollback(request)
                if request.operation != "clear_statistics":
                    return {
                        "status": "failed",
                        "phase": "validation",
                        "message": "recorder plugin only supports capabilities/get/patch/clear_statistics/merge_import/native_prepend/native_prepend_rollback",
                    }

                ids = request.statistic_ids
                if not isinstance(ids, list) or not ids:
                    return {
                        "status": "failed",
                        "phase": "validation",
                        "message": "statistic_ids must contain at least one statistic ID",
                    }

                unique_ids: list[str] = []
                for value in ids:
                    if not isinstance(value, str) or not value.strip():
                        return {
                            "status": "failed",
                            "phase": "validation",
                            "message": "Every statistic_ids item must be a non-empty string",
                        }
                    value = value.strip()
                    if value not in unique_ids:
                        unique_ids.append(value)

                if len(unique_ids) > 100:
                    return {
                        "status": "failed",
                        "phase": "validation",
                        "message": "statistic_ids may contain at most 100 statistic IDs",
                    }

                def _safe_ws_text(value: Any) -> str:
                    if isinstance(value, bytes):
                        return value.decode("utf-8", errors="replace")
                    if isinstance(value, str):
                        return value
                    return str(value)

                ws = None
                dispatched = False

                try:
                    ws = websocket.create_connection(
                        _ha_ws_url(),
                        timeout=30,
                    )

                    hello_text = _safe_ws_text(ws.recv())
                    hello = json.loads(hello_text)

                    if hello.get("type") != "auth_required":
                        return {
                            "status": "failed",
                            "phase": "ws_greeting",
                            "message": "Unexpected Home Assistant WebSocket greeting",
                            "hello_type": str(hello.get("type")),
                        }

                    ws.send(json.dumps({
                        "type": "auth",
                        "access_token": _ha_token(),
                    }))

                    auth_text = _safe_ws_text(ws.recv())
                    auth = json.loads(auth_text)

                    if auth.get("type") != "auth_ok":
                        return {
                            "status": "failed",
                            "phase": "ws_auth",
                            "auth_type": str(auth.get("type")),
                            "home_assistant_message": str(auth.get("message", "")),
                        }

                    command = {
                        "id": 1,
                        "type": "recorder/clear_statistics",
                        "statistic_ids": unique_ids,
                    }
                    dispatched = True  # a partial socket send can already reach HA
                    ws.send(json.dumps(command, ensure_ascii=False))

                    while True:
                        response_text = _safe_ws_text(ws.recv())
                        response = json.loads(response_text)

                        if response.get("id") != 1:
                            continue

                        if response.get("type") != "result":
                            return _finish_recorder_clear(unique_ids,{"code":"unexpected_response","message":"Unexpected response after dispatch"})

                        if not response.get("success", False):
                            error = response.get("error")
                            if isinstance(error, dict):
                                error_safe = {
                                    "code": str(error.get("code", "")),
                                    "message": str(error.get("message", "")),
                                }
                            else:
                                error_safe = {
                                    "code": "",
                                    "message": str(error),
                                }

                            if error_safe["code"] in {"timeout","outcome_unknown"} or "timed out" in error_safe["message"].lower():
                                return _finish_recorder_clear(unique_ids,error_safe)
                            audit_id = None
                            try:
                                audit_id=audit_event("recorder_clear_statistics",",".join(unique_ids),"failed",{"statistic_ids":unique_ids},error=RuntimeError(json.dumps(error_safe,ensure_ascii=False))).get("event_id")
                            except Exception:pass
                            return {"status":"failed","phase":"home_assistant_result","statistic_ids":unique_ids,"home_assistant_error":error_safe,"audit_event_id":audit_id}

                        return _finish_recorder_clear(unique_ids)

                except Exception as exc:
                    if dispatched:
                        return _finish_recorder_clear(unique_ids,{"code":"transport_uncertain","message":type(exc).__name__})
                    return {"status":"failed","phase":"raw_websocket_exception","statistic_ids":unique_ids,"error_type":type(exc).__name__,"error":type(exc).__name__}

                finally:
                    if ws is not None:
                        try:
                            ws.close()
                        except Exception:
                            pass

            except HTTPException:
                raise
            except Exception as exc:
                return {
                    "status": "failed",
                    "phase": "recorder_branch_exception",
                    "error_type": type(exc).__name__,
                    "error": type(exc).__name__,
                }


        if request.plugin == "config_flow":
            return _config_flow_adapter(request)



        if request.plugin == "native_helper":
            if request.operation == "capabilities":
                return {
                    "plugin": "native_helper",
                    "domains": sorted(_native_helper_capability_fields()),
                    "local_extension_policy": "Explicitly reviewed standard StorageCollection contracts; direct deletion remains limited to built-in domains",
                    "delete_domains": sorted(NATIVE_HELPER_DOMAINS),
                    "operations": ["list", "get", "search", "create", "patch", "delete"],
                    "delete_requires": ["domain", "item_id", "expected_hash", "confirm_delete"],
                    "create_fields": {key: sorted(value) for key, value in _native_helper_capability_fields().items()},
                    "create_fields_policy": "Known examples, not exhaustive; HA validates additional configuration fields; transport and identity fields blocked",
                    "write_path": "official Home Assistant StorageCollectionWebsocket",
                }
            if not request.domain:
                raise HTTPException(400, "domain is required for native_helper operations except capabilities")
            domain = request.domain
            if request.operation == "list":
                items = _native_helper_list(domain)
                return {"plugin": "native_helper", "domain": domain,
                        "store_hash": config_hash(items),
                        **_native_helper_page(items, request.offset, request.limit)}
            if request.operation == "get":
                if not request.item_id:
                    raise HTTPException(400, "item_id is required")
                item = _native_helper_get(domain, request.item_id)
                return {"plugin": "native_helper", "domain": domain, "item_id": request.item_id, "hash": config_hash(item), "config": item}
            if request.operation == "search":
                if not request.q:
                    raise HTTPException(400, "q is required")
                needle = request.q.casefold()
                matches = [item for item in _native_helper_list(domain) if needle in json.dumps(item, ensure_ascii=False).casefold()]
                page = _native_helper_page(matches, request.offset, request.limit)
                return {"plugin": "native_helper", "domain": domain, "query": request.q,
                        "matches": page.pop("items"), **page}
            if request.operation == "create":
                if request.changes is None:
                    raise HTTPException(400, "changes is required")
                try:
                    result = _native_helper_create(domain, request.changes)
                    audit = audit_event(
                        "plugin_config_create",
                        f"native_helper:{domain}:{result['item_id']}",
                        "success",
                        {
                            "submitted_fields": sorted(request.changes),
                            "created_item_id": result["item_id"],
                            "entity_id": result["entity_id"],
                            "backup": result["backup"],
                            "new_hash": result["hash"],
                        },
                    )
                    result["audit_event_id"] = audit["event_id"]
                    return result
                except Exception as exc:
                    if isinstance(exc, HTTPException):
                        audit_event(
                            "plugin_config_create",
                            f"native_helper:{domain}",
                            "failed",
                            {"submitted_fields": sorted(request.changes)},
                            error=exc,
                        )
                    raise
            if request.operation == "patch":
                if not request.item_id or not request.expected_hash or request.changes is None:
                    raise HTTPException(400, "item_id, expected_hash and changes are required")
                result = _native_helper_patch(domain, request.item_id, request.expected_hash, request.changes)
                audit = audit_event("plugin_config_patch", f"native_helper:{domain}:{request.item_id}", "success", {"changes": request.changes, "backup": result["backup"], "old_hash": result["old_hash"], "new_hash": result["new_hash"]}, diff=_json_diff(result["before"], result["after"], f"native_helper:{domain}:{request.item_id}"))
                result["audit_event_id"] = audit["event_id"]
                return result
            if request.operation == "delete":
                if not request.item_id or not request.expected_hash:
                    raise HTTPException(422, "item_id and expected_hash are required")
                result = _native_helper_delete(domain, request.item_id,
                                               request.expected_hash, request.confirm_delete)
                audit = audit_event("plugin_config_delete",
                                    f"native_helper:{domain}:{request.item_id}", "success",
                                    {"old_hash": result["old_hash"], "backup": result["backup"]})
                result["audit_event_id"] = audit["event_id"]
                return result
            raise HTTPException(400, "native_helper supports capabilities/list/get/search/create/patch/delete only")

        if request.plugin == "template_helper":
            if request.operation == "capabilities":
                return {
                    "plugin": "template_helper",
                    "operations": ["list", "get", "search", "create", "patch"],
                    "write_path": "official Home Assistant template helper config/options flows",
                    "safe_selector_types": sorted(TEMPLATE_HELPER_SAFE_SELECTORS),
                    "action_selectors_writable": False,
                    "creation": "Live HA schema, up to 12 explicit form steps; use config_flow start/submit for menus or further guided steps",
                }
            if request.operation == "list":
                entity_map = _template_helper_entity_map()
                items = [_template_helper_meta(entry, entity_map) for entry in _template_helper_entries()]
                return {"plugin": "template_helper", "items": items}
            if request.operation == "search":
                if not request.q:
                    raise HTTPException(400, "q is required")
                needle = request.q.casefold()
                entity_map = _template_helper_entity_map()
                items = [_template_helper_meta(entry, entity_map) for entry in _template_helper_entries()]
                matches = [item for item in items if needle in json.dumps(item, ensure_ascii=False).casefold()]
                return {"plugin": "template_helper", "query": request.q, "matches": matches}
            if request.operation == "get":
                if not request.item_id:
                    raise HTTPException(400, "item_id is required")
                return _template_helper_get(request.item_id)
            if request.operation == "create":
                if request.changes is None:
                    raise HTTPException(400, "changes is required")
                try:
                    result = _template_helper_create(request.changes)
                    audit = audit_event(
                        "plugin_config_create",
                        f"template_helper:{result['item_id']}",
                        "success",
                        {
                            "template_type": result.get("template_type"),
                            "submitted_fields": sorted(request.changes),
                            "entity_ids": result.get("entry", {}).get("entity_ids", []),
                        },
                    )
                    result["audit_event_id"] = audit["event_id"]
                    return result
                except Exception as exc:
                    if isinstance(exc, HTTPException):
                        audit_event(
                            "plugin_config_create",
                            "template_helper",
                            "failed",
                            {"submitted_fields": sorted(request.changes)},
                            error=exc,
                        )
                    raise
            if request.operation == "patch":
                if not request.item_id or not request.expected_hash or request.changes is None:
                    raise HTTPException(400, "item_id, expected_hash and changes are required")
                try:
                    result = _template_helper_patch(request.item_id, request.expected_hash, request.changes)
                    audit = audit_event(
                        "plugin_config_patch",
                        f"template_helper:{result['item_id']}",
                        "success",
                        {
                            "submitted_fields": sorted(request.changes),
                            "entity_ids": result.get("entity_ids", []),
                            "backup": result["backup"],
                            "old_hash": result["old_hash"],
                            "new_hash": result["new_hash"],
                        },
                        diff=_json_diff(result["before"], result["after"], f"template_helper:{result['item_id']}"),
                    )
                    result["audit_event_id"] = audit["event_id"]
                    return result
                except Exception as exc:
                    if isinstance(exc, HTTPException):
                        audit_event(
                            "plugin_config_patch",
                            f"template_helper:{request.item_id}",
                            "failed",
                            {"submitted_fields": sorted(request.changes)},
                            error=exc,
                        )
                    raise
            raise HTTPException(400, "template_helper supports capabilities/list/get/search/create/patch only")

        if request.plugin == "energy":
            if request.operation == "capabilities":
                return {
                    "plugin": "energy",
                    "operations": ["get", "search", "patch"],
                    "write_path": "official Home Assistant energy/get_prefs + energy/save_prefs WebSocket API",
                    "validation_path": "energy/validate",
                    "allowed_change_fields": sorted(_energy_writable_fields(_energy_preferences())),
                    "read_fields": "all native preference fields, without filtering",
                    "write_fields": "native list fields exposed by installed HA, excluding protocol and sensitive fields; see get",
                    "storage_direct_access": False,
                }
            if request.operation == "get":
                return _energy_get()
            if request.operation == "search":
                if not request.q:
                    raise HTTPException(400, "q is required")
                current = _energy_get()
                return {
                    "plugin": "energy",
                    "query": request.q,
                    "matches": _energy_search(current["preferences"], request.q),
                    "hash": current["hash"],
                    "validation_issue_count": current["validation_issue_count"],
                    "diagnostic_errors": current["diagnostic_errors"],
                }
            if request.operation == "patch":
                if not request.expected_hash or request.changes is None:
                    raise HTTPException(400, "expected_hash and changes are required")
                try:
                    result = _energy_patch(request.expected_hash, request.changes)
                    audit = audit_event(
                        "plugin_config_patch",
                        "energy:preferences",
                        "success",
                        {
                            "submitted_fields": sorted(request.changes),
                            "backup": result["backup"],
                            "old_hash": result["old_hash"],
                            "new_hash": result["new_hash"],
                            "validation_issue_count": result["validation_issue_count"],
                        },
                        diff=_json_diff(result["before"], result["after"], "energy:preferences"),
                    )
                    result["audit_event_id"] = audit["event_id"]
                    return result
                except Exception as exc:
                    audit_event(
                        "plugin_config_patch",
                        "energy:preferences",
                        "failed",
                        {"submitted_fields": sorted(request.changes)},
                        error=exc,
                    )
                    raise
            raise HTTPException(400, "energy supports capabilities/get/search/patch only")


        raise HTTPException(400, "Unsupported plugin/operation")
    except Exception as exc:
        if request.operation in {"patch", "replace_entity_reference"}:
            audit_event("plugin_config_write", request.plugin, "failed", _redact_sensitive(request.model_dump(exclude_none=True)), error=exc)
        raise


def _core_dispatch(plugin: str, request: CoreDispatchRequest) -> Any:
    # Only generic HA-core adapters are exposed. Integration-specific branches
    # that remain internally for migration/backward safety cannot be reached
    # through the public API.
    allowed = {"config_flow", "native_helper", "template_helper", "energy", "recorder"}
    if plugin not in allowed:
        raise HTTPException(404, "Unsupported core component")
    payload = dict(request.payload)
    for field in ("integration_domain", "selector", "flow_kind", "changes", "item_id", "expected_hash", "q", "offset", "limit", "confirm_delete"):
        value = getattr(request, field, None)
        if value is not None and (field != "confirm_delete" or field in request.model_fields_set):
            if field in payload and payload[field] != value:
                raise HTTPException(422, f"Conflicting {field} in payload and request")
            payload[field] = value
    return manage_plugin_config(PluginConfigRequest(
        plugin=plugin,
        operation=request.operation,
        payload=payload,
    ))


@app.post("/ha/config-flow", dependencies=[Depends(authorize)])
def manage_config_flow(request: CoreDispatchRequest):
    return _core_dispatch("config_flow", request)


@app.post("/ha/helper-config", dependencies=[Depends(authorize)])
def manage_helper_config(request: HelperConfigRequest):
    mapping = {
        "native": "native_helper",
        "native_helper": "native_helper",
        "template": "template_helper",
        "template_helper": "template_helper",
    }
    plugin = mapping.get(request.helper_type)
    if plugin is None:
        raise HTTPException(422, "helper_type must be native or template")
    payload = dict(request.payload)
    if request.domain is not None:
        if "domain" in payload and payload["domain"] != request.domain:
            raise HTTPException(422, "Conflicting helper domain")
        payload["domain"] = request.domain
    return _core_dispatch(
        plugin, request.model_copy(update={"payload": payload})
    )


@app.post("/ha/system-config", dependencies=[Depends(authorize)])
def manage_system_config(request: SystemConfigRequest):
    if request.component not in {"energy", "recorder"}:
        raise HTTPException(422, "component must be energy or recorder")
    return _core_dispatch(
        request.component,
        request,
    )


def _storage_inventory() -> dict[str, Any]:
    """Return only .storage filenames/metadata, never file contents.

    This replaces the former HA-GPT bridge dependency.  The API already has the
    HA config mounted read-only/read-write as configured, so listing names and
    stat metadata does not require a Home Assistant custom component.
    """
    root = (CONFIG_ROOT / ".storage").resolve()
    try:
        root.relative_to(CONFIG_ROOT)
    except ValueError:
        raise HTTPException(500, "Invalid Home Assistant storage path")
    items: list[dict[str, Any]] = []
    if root.is_dir():
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
            if not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            items.append({
                "name": path.name,
                "size": stat.st_size,
                "mtime": stat.st_mtime,
            })
    return {"items": items, "count": len(items)}


def _storage_inventory_names() -> set[str]:
    return {str(item.get("name")) for item in _storage_inventory()["items"] if item.get("name")}








# -----------------------------------------------------------------------------
# COMPLETE ENTITY-ID MIGRATION
# -----------------------------------------------------------------------------


def _try_get_registry_entry(entity_id: str) -> Any | None:
    try:
        return ha_ws_command({"type": "config/entity_registry/get", "entity_id": entity_id})
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


def _yaml_path_inventory() -> tuple[list[tuple[str, Path, int]], list[str]]:
    """Single filesystem walk; prune only directories already forbidden by policy.

    Never descend directory symlinks. File symlinks still undergo safe_path's
    lexical and resolved checks. Keep failures for strict reference scans;
    the public file listing continues to omit inaccessible files.
    """
    entries = []
    failures = []

    def walk_error(exc):
        try:
            failures.append(str(Path(exc.filename).relative_to(CONFIG_ROOT)))
        except (TypeError, ValueError):
            failures.append(".")

    for directory, dirs, names in os.walk(CONFIG_ROOT, followlinks=False, onerror=walk_error):
        dirs[:] = [name for name in dirs if name not in BLOCKED_PARTS]
        for name in names:
            if name in BLOCKED_FILES or Path(name).suffix.lower() not in {".yaml", ".yml"}:
                continue
            path = Path(directory) / name
            relative = str(path.relative_to(CONFIG_ROOT))
            try:
                if not path.is_file():
                    continue
                resolved = safe_path(relative)
                info = resolved.stat()
                if not stat.S_ISREG(info.st_mode):
                    raise OSError("Not a regular YAML file")
                entries.append((relative, resolved, info.st_size))
            except (HTTPException, OSError):
                failures.append(relative)
    return entries, failures


def _allowed_yaml_paths(*, shared: bool = False) -> list[Path]:
    # Mutation/reference guards must always perform a fresh walk. The optional
    # shared snapshot is used exclusively by the read-only dependency inventory.
    entries, failures = (_batch_cached("config:yaml-path-inventory", _yaml_path_inventory)
                         if shared else _yaml_path_inventory())
    if failures:
        raise HTTPException(409, {"code": "reference_scan_incomplete", "path": failures[0]})
    return list(dict.fromkeys(resolved for _relative, resolved, _size in entries))


def _scan_yaml_literal(path: Path, needle: str) -> tuple[int, str]:
    """Count non-overlapping literal references and hash normalized UTF-8 in bounded chunks."""
    if not needle:
        raise HTTPException(422, "Empty reference search")
    digest = hashlib.sha256()
    count = 0
    tail = ""
    try:
        with path.open("r", encoding="utf-8") as handle:
            before = os.fstat(handle.fileno())
            while chunk := handle.read(65536):
                digest.update(chunk.encode("utf-8"))
                data = tail + chunk
                pos = 0
                while (match := data.find(needle, pos)) != -1:
                    count += 1
                    pos = match + len(needle)
                tail = data[max(pos, len(data) - len(needle) + 1):]
            after = os.fstat(handle.fileno())
            current = path.stat()
            if any((x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns) !=
                   (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                   for x in (after, current)):
                raise OSError("File changed during scan")
    except (OSError, UnicodeError) as exc:
        raise HTTPException(409, {"code": "reference_scan_incomplete",
                                  "path": str(path.relative_to(CONFIG_ROOT))}) from exc
    return count, digest.hexdigest()


def _scan_yaml_entity_refs(entity_id: str) -> list[dict[str, Any]]:
    matches = []
    for path in _allowed_yaml_paths():
        count, digest = _scan_yaml_literal(path, entity_id)
        if count:
            matches.append({"path": str(path.relative_to(CONFIG_ROOT)),
                            "occurrences": count, "hash": digest})
    return matches


def _dashboard_paths_for_scan() -> list[str]:
    listing = _dashboard_listing()
    paths = ["default"]
    for item in listing.get("dashboards", []):
        path = item.get("url_path")
        if not path:
            continue
        if path not in paths:
            paths.append(path)
    return paths


def _scan_all_dashboards(entity_id: str) -> dict[str, Any]:
    references = []
    unreadable = []
    default_read = False
    for url_path in _dashboard_paths_for_scan():
        # Preserve the existing canonical default/lovelace alias when available.
        if url_path == "lovelace" and default_read:
            continue
        try:
            config = _read_dashboard(url_path)
            if url_path == "default":
                default_read = True
        except Exception as exc:
            if _default_dashboard_absent(url_path, exc):
                continue
            unreadable.append({"url_path": url_path, "error": type(exc).__name__})
            continue
        matches = _find_json_string_refs(config, entity_id, max_matches=100000)
        if matches:
            references.append(
                {
                    "url_path": url_path,
                    "hash": config_hash(config),
                    "matches": matches,
                }
            )
    return {"references": references, "unreadable": unreadable}


_DEPENDENCY_YAML_MAX_BYTES = 4 * 1024 * 1024
_DEPENDENCY_YAML_CACHE_MAX_ENTRIES = 4096
_DEPENDENCY_YAML_CACHE_MAX_BYTES = 8 * 1024 * 1024
_DEPENDENCY_YAML_CACHE = OrderedDict()
_DEPENDENCY_YAML_CACHE_BYTES = 0
_DEPENDENCY_YAML_CACHE_LOCK = threading.Lock()


def _dependency_yaml_compose(text: str):
    # C SafeLoader uses the same safe YAML resolver and node types, without
    # constructing objects or executing tags. Preflight nesting before the C
    # composer (which recurses in C); exceptionally deep inputs retain the
    # old Python parser's behavior and its RecursionError boundary.
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    if loader is not yaml.SafeLoader:
        depth = 0
        anchors = set()
        for event in yaml.parse(text, Loader=loader):
            # Keep Python SafeLoader's rejection of duplicate/forward anchors,
            # regardless of libyaml's composer behavior.
            if isinstance(event, yaml.events.DocumentStartEvent):
                anchors.clear()
            elif isinstance(event, yaml.events.AliasEvent):
                if event.anchor not in anchors:
                    raise yaml.YAMLError("Undefined YAML anchor")
            elif isinstance(event, yaml.events.NodeEvent) and event.anchor is not None:
                if event.anchor in anchors:
                    raise yaml.YAMLError("Duplicate YAML anchor")
                anchors.add(event.anchor)
            if isinstance(event, yaml.events.CollectionStartEvent):
                depth += 1
                if depth > 200:
                    return yaml.compose(text, Loader=yaml.SafeLoader)
            elif isinstance(event, yaml.events.CollectionEndEvent):
                depth -= 1
    return yaml.compose(text, Loader=loader)


def _dependency_yaml_evidence(path: Path, pattern, selectors, indirect_pattern=None) -> dict[str, Any]:
    """Bounded YAML syntax-tree inspection without executing tags or following includes."""
    with path.open("rb") as handle:
        raw = handle.read(_DEPENDENCY_YAML_MAX_BYTES + 1)
    if len(raw) > _DEPENDENCY_YAML_MAX_BYTES:
        raise ValueError("YAML exceeds structural analysis budget")
    return _dependency_yaml_evidence_text(raw.decode("utf-8"), pattern, selectors, indirect_pattern)


def _dependency_yaml_evidence_text(text, pattern, selectors, indirect_pattern=None) -> dict[str, Any]:
    from yaml.nodes import MappingNode, SequenceNode, ScalarNode
    root = _dependency_yaml_compose(text)
    counts = Counter()
    selected = Counter()
    indirect = Counter()
    stack = [(root, (), 0)] if root is not None else []
    visits = 0
    while stack:
        node, ancestors, depth = stack.pop()
        visits += 1
        if visits > 100000 or depth > 80 or id(node) in ancestors:
            raise ValueError("YAML structure exceeds analysis budget")
        ancestors = (*ancestors, id(node))
        if node.tag.startswith("!"):
            # Secret/include/input and other HA tags are unresolved references,
            # not strings whose values may be interpreted or disclosed.
            counts["unresolved_tags"] += 1
            continue
        if isinstance(node, ScalarNode):
            value = node.value
            counts["literal_matches"] += len(pattern.findall(value))
            if indirect_pattern is not None:
                indirect.update(indirect_pattern.findall(value))
            if any(t in value for t in ("{{", "{%", "states[", "state_attr(")):
                counts["dynamic_candidates"] += 1
        elif isinstance(node, SequenceNode):
            stack.extend((child, ancestors, depth + 1) for child in node.value)
        elif isinstance(node, MappingNode):
            for key, value in node.value:
                if isinstance(key, ScalarNode) and key.tag == "tag:yaml.org,2002:str":
                    if key.value in selectors:
                        candidates = value.value if isinstance(value, SequenceNode) else [value]
                        selected[key.value] += sum(
                            isinstance(item, ScalarNode) and item.tag == "tag:yaml.org,2002:str"
                            and item.value in selectors[key.value] for item in candidates)
                stack.extend(((key, ancestors, depth + 1), (value, ancestors, depth + 1)))
    result = {k: v for k, v in counts.items() if v}
    if any(selected.values()):
        result["selector_candidates"] = {k: v for k, v in selected.items() if v}
    if indirect:
        result["indirect_membership_candidates"] = dict(sorted(indirect.items()))
    return result


def _dependency_yaml_stamp(info) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _dependency_yaml_query_key(entity_id, selectors, indirect_pattern) -> str:
    # The cache is query-bound, including the current registry selectors and
    # transitive membership candidates. No cached live HA metadata is used.
    return _stable_cache_key("dependency-yaml", [entity_id,
        sorted((key, sorted(values)) for key, values in selectors.items()),
        indirect_pattern.pattern if indirect_pattern is not None else None])


def _dependency_yaml_scan(path: Path, entity_id: str, pattern, selectors, indirect_pattern, query_key: str):
    """Return literal count and structural evidence from the same file snapshot.

    Cache only successful derived counts, never configuration contents. Every
    use validates identity, size, mode, nanosecond mtime and ctime; a fresh
    directory inventory detects added/deleted files and retargeted aliases.
    The bounded process-local LRU is not a TTL or a mutation guard cache.
    """
    global _DEPENDENCY_YAML_CACHE_BYTES
    try:
        # A batch-local path inventory may be older than this individual
        # file read. Recheck the resolved path, never follow a newly
        # introduced protected/escaping alias or reuse its cached evidence.
        if safe_path(str(path.relative_to(CONFIG_ROOT))) != path:
            raise OSError("YAML path changed during scan")
        info = path.stat()
        stamp = _dependency_yaml_stamp(info)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Not a regular YAML file")
        key = (str(path), stamp, query_key)
        with _DEPENDENCY_YAML_CACHE_LOCK:
            cached = _DEPENDENCY_YAML_CACHE.get(key)
            if cached is not None:
                _DEPENDENCY_YAML_CACHE.move_to_end(key)
        if cached is not None:
            if _dependency_yaml_stamp(path.stat()) != stamp:
                raise OSError("File changed during scan")
            count, evidence = json.loads(cached)
            return count, evidence
        if info.st_size > _DEPENDENCY_YAML_MAX_BYTES:
            # Preserve the old streaming literal scan for oversized YAML;
            # structural inspection is still explicitly incomplete.
            count, _ = _scan_yaml_literal(path, entity_id)
            return count, None
        with path.open("rb") as handle:
            before = _dependency_yaml_stamp(os.fstat(handle.fileno()))
            raw = handle.read(_DEPENDENCY_YAML_MAX_BYTES + 1)
            after = _dependency_yaml_stamp(os.fstat(handle.fileno()))
        if before != stamp or after != stamp or _dependency_yaml_stamp(path.stat()) != stamp:
            raise OSError("File changed during scan")
        if len(raw) > _DEPENDENCY_YAML_MAX_BYTES:
            count, _ = _scan_yaml_literal(path, entity_id)
            return count, None
        text = raw.decode("utf-8")
        # Entity IDs contain no newline; universal-newline normalization from
        # _scan_yaml_literal cannot change this non-overlapping literal count.
        count = text.count(entity_id)
        try:
            evidence = _dependency_yaml_evidence_text(text, pattern, selectors, indirect_pattern)
        except (ValueError, yaml.YAMLError, RecursionError):
            if _dependency_yaml_stamp(path.stat()) != stamp:
                raise OSError("File changed during scan")
            return count, None
        if _dependency_yaml_stamp(path.stat()) != stamp:
            raise OSError("File changed during scan")
    except (OSError, UnicodeError) as exc:
        raise HTTPException(409, {"code": "reference_scan_incomplete",
                                  "path": str(path.relative_to(CONFIG_ROOT))}) from exc
    payload = json.dumps([count, evidence], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    # Include key/entry overhead as well as payload in the explicit budget.
    weight = len(payload) + len(os.fsencode(key[0])) + len(query_key) + 512
    if weight <= _DEPENDENCY_YAML_CACHE_MAX_BYTES:
        with _DEPENDENCY_YAML_CACHE_LOCK:
            previous = _DEPENDENCY_YAML_CACHE.pop(key, None)
            if previous is not None:
                _DEPENDENCY_YAML_CACHE_BYTES -= len(previous) + len(os.fsencode(key[0])) + len(key[2]) + 512
            _DEPENDENCY_YAML_CACHE[key] = payload
            _DEPENDENCY_YAML_CACHE_BYTES += weight
            while (len(_DEPENDENCY_YAML_CACHE) > _DEPENDENCY_YAML_CACHE_MAX_ENTRIES or
                   _DEPENDENCY_YAML_CACHE_BYTES > _DEPENDENCY_YAML_CACHE_MAX_BYTES):
                old_key, old_payload = _DEPENDENCY_YAML_CACHE.popitem(last=False)
                _DEPENDENCY_YAML_CACHE_BYTES -= len(old_payload) + len(os.fsencode(old_key[0])) + len(old_key[2]) + 512
    return count, evidence


def _dependency_inventory(entity_id: str) -> list[dict[str, Any]]:
    """Read-only evidence; never expose matched configuration values or claim completeness."""
    _validate_entity_id_text(entity_id)
    rows = []
    pattern = re.compile(r"(?<![a-zA-Z0-9_])" + re.escape(entity_id) + r"(?![a-zA-Z0-9_])")

    selectors = {}
    indirect_pattern = None

    def registry_selectors():
        entry = _try_get_registry_entry(entity_id)
        if not isinstance(entry, dict) or entry.get("entity_id") != entity_id:
            raise ValueError("Entity registry entry unavailable")
        device_id = entry.get("device_id")
        device = {}
        if device_id:
            devices = ha_ws_command({"type": "config/device_registry/list"})
            if not isinstance(devices, list):
                raise ValueError("Device registry unavailable")
            matches = [d for d in devices if isinstance(d, dict) and d.get("id") == device_id]
            if len(matches) != 1:
                raise ValueError("Device registry entry unavailable")
            device = matches[0]
        area = entry.get("area_id") or device.get("area_id")
        labels = entry.get("labels", [])
        device_labels = device.get("labels", [])
        if not isinstance(labels, list) or not isinstance(device_labels, list):
            raise ValueError("Invalid registry labels")
        candidates = {"device_id": [device_id], "area_id": [area],
                      "label_id": labels + device_labels}
        if area:
            areas = ha_ws_command({"type": "config/area_registry/list"})
            if not isinstance(areas, list):
                raise ValueError("Area registry unavailable")
            matches = [a for a in areas if isinstance(a, dict) and a.get("area_id") == area]
            if len(matches) != 1:
                raise ValueError("Area registry entry unavailable")
            candidates["floor_id"] = [matches[0].get("floor_id")]
        selectors.update({key: {v for v in values if isinstance(v, str) and v}
                          for key, values in candidates.items()})

    def inspect(source, identifier, document, output):
        stack = [document]
        count = dynamic = 0
        selector_matches = Counter()
        indirect_matches = Counter()
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                for key, candidates in selectors.items():
                    selected = value.get(key)
                    selected = selected if isinstance(selected, list) else [selected]
                    selector_matches[key] += sum(isinstance(v, str) and v in candidates for v in selected)
                stack.extend(value.values())
                stack.extend(value.keys())
            elif isinstance(value, list):
                stack.extend(value)
            elif isinstance(value, str):
                count += len(pattern.findall(value))
                if indirect_pattern is not None:
                    indirect_matches.update(indirect_pattern.findall(value))
                if any(token in value for token in ("{{", "{%", "states[", "global.get(", "flow.get(")):
                    dynamic += 1
        if count or dynamic or any(selector_matches.values()) or indirect_matches:
            row = {"source": source, "id": identifier, "literal_matches": count,
                   "dynamic_candidates": dynamic}
            if any(selector_matches.values()):
                row["selector_candidates"] = {k: v for k, v in selector_matches.items() if v}
            if indirect_matches:
                row["indirect_membership_candidates"] = dict(sorted(indirect_matches.items()))
            output.append(row)

    def run(source, fn):
        try:
            fn()
            rows.append({"source": source, "status": "scanned"})
        except Exception as exc:
            rows.append({"source": source, "status": "incomplete",
                         "error_type": type(exc).__name__})

    run("registry_selectors", registry_selectors)

    def yaml_scan(output):
        query_key = _dependency_yaml_query_key(entity_id, selectors, indirect_pattern)
        for path in _allowed_yaml_paths(shared=True):
            identifier = str(path.relative_to(CONFIG_ROOT))
            count, evidence = _dependency_yaml_scan(path, entity_id, pattern, selectors, indirect_pattern, query_key)
            if evidence is None:
                output.append({"source": "yaml", "id": identifier, "substring_matches": count,
                             "status": "incomplete", "reason": "structural_analysis_unavailable"})
                continue
            if count or evidence:
                output.append({"source": "yaml", "id": identifier, "substring_matches": count, **evidence})

    def dashboards(output):
        for url in _dashboard_paths_for_scan():
            try:
                inspect("dashboard", url, _read_dashboard(url), output)
            except Exception as exc:
                if not _default_dashboard_absent(url, exc):
                    output.append({"source": "dashboard", "id": url, "status": "incomplete"})

    def entries(output):
        def load_entries():
            path = CONFIG_ROOT / ".storage" / "core.config_entries"
            if path.resolve() != path or not path.is_file():
                raise ValueError("Config entry snapshot unavailable")
            with path.open("rb") as handle:
                raw = handle.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise ValueError("Config entry snapshot exceeds budget")
            records = json.loads(raw)["data"]["entries"]
            if not isinstance(records, list):
                raise ValueError("Invalid config entries")
            return records
        for entry in _batch_cached("dependencies:config-entries", load_entries):
            if not isinstance(entry, dict):
                raise ValueError("Invalid config entry")
            identifier = entry.get("entry_id", "unknown")
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", identifier):
                identifier = "unknown"
            inspect("config_entry", identifier, [entry.get("data"), entry.get("options")], output)

    def flows(output):
        if __package__:
            from .nodered import settings, snapshot
        else:
            from nodered import settings, snapshot
        nodes = _batch_cached("dependencies:nodered-flows", lambda: snapshot(settings(BACKUP_ROOT))["flows"])
        for node in nodes:
            identifier = node["id"]
            if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", identifier):
                identifier = "unknown"
            inspect("nodered", identifier, node, output)

    def memberships():
        # HA group entities expose their member IDs in native state attributes.
        # Treat other entities with this attribute as evidence, not proof of
        # group semantics. Traverse reverse edges once, including cycles.
        def reverse_memberships():
            states = ha_request("GET", "/api/states")
            if not isinstance(states, list):
                raise ValueError("Invalid state inventory")
            reverse = {}
            for state in states:
                if not isinstance(state, dict):
                    continue
                owner = state.get("entity_id")
                attrs = state.get("attributes")
                if not isinstance(owner, str) or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", owner) or not isinstance(attrs, dict):
                    continue
                members = attrs.get("entity_id")
                if isinstance(members, str):
                    members = [members]
                if not isinstance(members, list):
                    continue
                for member in members:
                    if isinstance(member, str) and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", member):
                        reverse.setdefault(member, set()).add(owner)
            return reverse
        reverse = _batch_cached("dependencies:reverse-memberships", reverse_memberships)
        seen = {entity_id}
        queue = [(entity_id, 0)]
        for member, depth in queue:
            for owner in sorted(reverse.get(member, ())):
                if owner in seen:
                    continue
                seen.add(owner)
                queue.append((owner, depth + 1))
                rows.append({"source": "state_membership", "id": owner,
                             "via": member, "depth": depth + 1,
                             "evidence": "native_entity_id_attribute"})
    run("state_membership", memberships)
    owners = sorted({row["id"] for row in rows if row["source"] == "state_membership" and "id" in row})
    if len(owners) > 1000:
        rows.append({"source": "indirect_membership", "status": "incomplete", "reason": "membership_candidate_budget"})
    elif owners:
        indirect_pattern = re.compile(r"(?<![a-zA-Z0-9_])(" + "|".join(map(re.escape, owners)) + r")(?![a-zA-Z0-9_])")
    def scan_source(source, fn):
        output = []
        try:
            fn(output)
            output.append({"source": source, "status": "scanned"})
        except Exception as exc:
            output.append({"source": source, "status": "incomplete", "error_type": type(exc).__name__})
        return output

    other_sources = (("dashboard", dashboards), ("config_entry", entries), ("nodered", flows))
    shared = getattr(_BATCH_LOCAL, "shared", None)
    with _batch_extra_worker() as parallel_yaml:
        if parallel_yaml:
            # Overlap CPU/file analysis with remote dashboard/Node-RED reads.
            # Preserve stable output order and share only this batch's reads.
            def yaml_worker():
                _BATCH_LOCAL.shared = shared
                try:
                    return scan_source("yaml", yaml_scan)
                finally:
                    del _BATCH_LOCAL.shared
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(yaml_worker)
                other_rows = [scan_source(source, fn) for source, fn in other_sources]
                rows.extend(future.result())
                for result in other_rows:
                    rows.extend(result)
        else:
            rows.extend(scan_source("yaml", yaml_scan))
            for source, fn in other_sources:
                rows.extend(scan_source(source, fn))
    rows.append({"source": "coverage", "status": "partial", "note":
                 "Literal evidence, YAML syntax-tree selectors and transitive native membership candidates, including references to member owners. Selectors and owner references are not proof of actual targeting. Custom tags/includes, dynamic templates, runtime-generated references and other transitive dependencies are not resolved. Absence is not proof of non-use."})
    return rows


def _migration_state(old: str, new: str) -> dict[str, Any]:
    old_entry = _try_get_registry_entry(old)
    new_entry = _try_get_registry_entry(new)
    if isinstance(old_entry,dict) and old_entry.get("entity_entry",old_entry).get("platform")=="ha_mcp_forge":raise HTTPException(403,"HA MCP Forge settings are local administrator only")
    yaml_refs = _scan_yaml_entity_refs(old)
    dashboards = _scan_all_dashboards(old)
    helpers = _scan_helper_references(old)
    return {
        "old_entity_id": old,
        "new_entity_id": new,
        "registry": {
            "old_exists": old_entry is not None,
            "new_exists": new_entry is not None,
            "old_hash": config_hash(old_entry) if old_entry is not None else None,
        },
        "yaml": yaml_refs,
        "dashboards": dashboards,
        "helpers": helpers,
        "custom_integrations": {
            "handled_automatically": False,
            "reason": "Integration-specific config semantics are intentionally not hard-coded; inspect/update affected integrations through /ha/integrations when required.",
        },
    }


def _plan_core(old: str, new: str) -> dict[str, Any]:
    _validate_entity_id_text(old)
    _validate_entity_id_text(new)
    if old == new:
        raise HTTPException(400, "old_entity_id and new_entity_id must differ")
    state = _migration_state(old, new)
    blockers = []
    if not state["registry"]["old_exists"]:
        blockers.append("Old entity does not exist in Entity Registry")
    if state["registry"]["new_exists"]:
        blockers.append("New entity_id already exists")
    if any((CONFIG_ROOT / item["path"]).stat().st_size > MAX_FILE_SIZE for item in state["yaml"]):
        blockers.append("Affected YAML exceeds safe write size; manual review required")
    if state["dashboards"]["unreadable"]:
        blockers.append("At least one dashboard could not be scanned")
    if state["helpers"]["unsupported"]:
        blockers.append("Unsupported helper/config-entry references exist")
    if state["helpers"]["inspection_warnings"]:
        blockers.append("At least one helper/config-entry flow could not be inspected")
    return {"state": state, "blockers": blockers, "executable": not blockers}


def _save_migration_plan(plan: dict[str, Any]) -> str:
    _maybe_retention_cleanup()
    created_at = datetime.now(timezone.utc).isoformat()
    document = {"created_at": created_at, **plan}
    plan_hash = config_hash(document)
    with RETENTION_LOCK:
        _private_json(MIGRATION_ROOT / f"{plan_hash}.json", document)
    return plan_hash


def _load_migration_plan(plan_hash: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{64}", plan_hash):
        raise HTTPException(400, "Invalid plan_hash")
    path = MIGRATION_ROOT / f"{plan_hash}.json"
    with RETENTION_LOCK:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise HTTPException(404, "Migration plan not found")
        except (ValueError, UnicodeError, RecursionError):
            raise HTTPException(409, "Migration plan is damaged; create a new plan")
    if not isinstance(document, dict) or config_hash(document) != plan_hash:
        raise HTTPException(409, "Migration plan integrity check failed; create a new plan")
    return document


@app.post("/ha/entity-migration/plan", dependencies=[Depends(authorize)])
def plan_entity_migration(request: EntityMigrationPlanRequest):
    plan = _plan_core(request.old_entity_id, request.new_entity_id)
    plan_hash = _save_migration_plan(plan)
    audit = audit_event(
        "entity_migration_plan",
        request.old_entity_id,
        "success",
        {"new_entity_id": request.new_entity_id, "plan_hash": plan_hash, "executable": plan["executable"], "blockers": plan["blockers"]},
    )
    return {"plan_hash": plan_hash, **plan, "audit_event_id": audit["event_id"]}


def _snapshot_matches_plan(saved: dict[str, Any], current: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons = []
    saved_state = saved["state"]
    if saved_state["registry"] != current["registry"]:
        reasons.append("Entity Registry changed since plan creation")
    saved_yaml = {(x["path"], x["hash"], x["occurrences"]) for x in saved_state["yaml"]}
    current_yaml = {(x["path"], x["hash"], x["occurrences"]) for x in current["yaml"]}
    if saved_yaml != current_yaml:
        reasons.append("Affected YAML changed since plan creation")
    saved_dash = {(x["url_path"], x["hash"], len(x["matches"])) for x in saved_state["dashboards"]["references"]}
    current_dash = {(x["url_path"], x["hash"], len(x["matches"])) for x in current["dashboards"]["references"]}
    if saved_dash != current_dash:
        reasons.append("Affected dashboards changed since plan creation")
    if current["dashboards"]["unreadable"]:
        reasons.append("At least one dashboard could not be scanned")
    saved_helper = {
        (
            x["entry_id"],
            x["kind"],
            tuple(f["name"] for f in x.get("safe_fields", [])),
            config_hash(x.get("current_payload", {})),
        )
        for x in saved_state["helpers"]["references"]
    }
    current_helper = {
        (
            x["entry_id"],
            x["kind"],
            tuple(f["name"] for f in x.get("safe_fields", [])),
            config_hash(x.get("current_payload", {})),
        )
        for x in current["helpers"]["references"]
    }
    if (
        saved_helper != current_helper
        or current["helpers"]["unsupported"]
        or current["helpers"]["inspection_warnings"]
    ):
        reasons.append("Helper/config-entry references changed or became unsafe")
    return not reasons, reasons


@app.post("/ha/entity-migration/execute", dependencies=[Depends(authorize)])
def execute_entity_migration(request: EntityMigrationExecuteRequest):
    with MIGRATION_LOCK, YAML_WRITE_LOCK:
        saved = _load_migration_plan(request.plan_hash)
        if saved.get("kind") == "batch_v1":
            raise HTTPException(409, "Use batch_execute for a batch migration plan")
        if not saved.get("executable"):
            raise HTTPException(409, {"message": "Migration plan is not executable", "blockers": saved.get("blockers", [])})

        old = saved["state"]["old_entity_id"]
        new = saved["state"]["new_entity_id"]
        current = _migration_state(old, new)
        unchanged, reasons = _snapshot_matches_plan(saved, current)
        if not unchanged:
            raise HTTPException(409, {"message": "Migration plan is stale", "reasons": reasons})

        yaml_originals: dict[str, str] = {}
        yaml_backups: dict[str, str] = {}
        dashboard_originals: dict[str, Any] = {}
        dashboard_backups: dict[str, str] = {}
        helper_result: dict[str, Any] | None = None
        registry_renamed = False
        steps = []
        diffs = []

        try:
            # 1) Prepare YAML references without reloading HA yet.
            for item in current["yaml"]:
                path = safe_path(item["path"])
                original = path.read_text(encoding="utf-8")
                if text_hash(original) != item["hash"]:
                    raise RuntimeError(f"YAML changed during migration: {item['path']}")
                desired = original.replace(old, new)
                backup = backup_file(path)
                yaml_originals[item["path"]] = original
                yaml_backups[item["path"]] = str(backup.relative_to(BACKUP_ROOT))
                _atomic_yaml_replace(path, original, desired)
                diffs.append(_diff_text(original, desired, item["path"] + ":before", item["path"] + ":after"))
            steps.append({"step": "yaml", "status": "done", "files": list(yaml_originals)})

            # 2) Patch only dashboards that actually contain the old entity.
            for item in current["dashboards"]["references"]:
                url_path = item["url_path"]
                dashboard = _read_dashboard(url_path)
                if config_hash(dashboard) != item["hash"]:
                    raise RuntimeError(f"Dashboard changed during migration: {url_path}")
                desired = _replace_string_refs(dashboard, old, new)
                backup = backup_json("dashboards", url_path, dashboard)
                dashboard_originals[url_path] = dashboard
                dashboard_backups[url_path] = str(backup.relative_to(BACKUP_ROOT))
                _save_dashboard(url_path, desired)
                if _read_dashboard(url_path) != desired:
                    raise RuntimeError(f"Dashboard verification failed: {url_path}")
                diffs.append(_json_diff(dashboard, desired, f"dashboard:{url_path}"))
            steps.append({"step": "dashboards", "status": "done", "dashboards": list(dashboard_originals)})

            # 3) Rename Entity Registry entry so the new ID exists for helper validation.
            rename_result = ha_ws_command(
                {"type": "config/entity_registry/update", "entity_id": old, "new_entity_id": new}
            )
            registry_renamed = True
            if _try_get_registry_entry(new) is None or _try_get_registry_entry(old) is not None:
                raise RuntimeError("Entity Registry rename verification failed")
            steps.append({"step": "entity_registry", "status": "done"})

            # 4) Update only helper references exposed safely by official HA flows.
            helper_result = _replace_helper_references(old, new)
            steps.append({"step": "helpers", "status": "done", "changes": len(helper_result["changes"])})

            # 5) Validate and reload supported YAML-managed configuration.
            validation = check_config()
            if validation.get("result") != "valid":
                raise RuntimeError(f"Home Assistant configuration invalid: {validation}")
            ha_request("POST", "/api/services/homeassistant/reload_all", {})
            steps.append({"step": "validation_reload", "status": "done", "validation": validation})

            # 6) Full verification: no old references in managed sources.
            verification = _migration_state(old, new)
            remaining = {
                "yaml": verification["yaml"],
                "dashboards": verification["dashboards"]["references"],
                "dashboard_unreadable": verification["dashboards"]["unreadable"],
                "helpers": verification["helpers"]["references"],
                "helper_unsupported": verification["helpers"]["unsupported"],
                "helper_inspection_warnings": verification["helpers"]["inspection_warnings"],
                "old_registry_exists": verification["registry"]["old_exists"],
                "new_registry_exists": verification["registry"]["new_exists"],
            }
            if (
                remaining["yaml"]
                or remaining["dashboards"]
                or remaining["dashboard_unreadable"]
                or remaining["helpers"]
                or remaining["helper_unsupported"]
                or remaining["helper_inspection_warnings"]
                or remaining["old_registry_exists"]
                or not remaining["new_registry_exists"]
            ):
                raise RuntimeError(f"Migration verification failed: {remaining}")

        except Exception as exc:
            rollback = []

            # Restore the Registry ID first. Official helper flows may validate
            # the destination entity_id, so old must exist before references are
            # changed back from new -> old.
            if registry_renamed:
                try:
                    ha_ws_command({"type": "config/entity_registry/update", "entity_id": new, "new_entity_id": old})
                    registry_renamed = False
                    rollback.append({"component": "entity_registry", "status": "ok"})
                except Exception as rb_exc:
                    rollback.append({"component": "entity_registry", "status": "failed", "error": type(rb_exc).__name__})

            if helper_result and helper_result.get("changes"):
                entries_by_id = {entry["entry_id"]: entry for entry in _helper_config_entries()}
                for item in reversed(helper_result["changes"]):
                    entry = entries_by_id.get(item["entry_id"])
                    if not entry:
                        rollback.append({"component": "helper", "entry_id": item["entry_id"], "status": "missing"})
                        continue
                    try:
                        _replace_helper_reference_once(entry, item["kind"], new, old)
                        rollback.append({"component": "helper", "entry_id": item["entry_id"], "status": "ok"})
                    except Exception as rb_exc:
                        rollback.append({"component": "helper", "entry_id": item["entry_id"], "status": "failed", "error": type(rb_exc).__name__})

            for url_path, original in dashboard_originals.items():
                try:
                    _save_dashboard(url_path, original)
                    if _read_dashboard(url_path) != original:
                        raise RuntimeError("verification mismatch")
                    rollback.append({"component": "dashboard", "target": url_path, "status": "ok"})
                except Exception as rb_exc:
                    rollback.append({"component": "dashboard", "target": url_path, "status": "failed", "error": type(rb_exc).__name__})

            for relative, original in yaml_originals.items():
                try:
                    path = safe_path(relative)
                    if path.read_text(encoding="utf-8") != original:
                        _atomic_yaml_replace(path, original.replace(old, new), original)
                    rollback.append({"component": "yaml", "target": relative, "status": "ok"})
                except Exception as rb_exc:
                    rollback.append({"component": "yaml", "target": relative, "status": "failed", "error": type(rb_exc).__name__})

            try:
                ha_request("POST", "/api/services/homeassistant/reload_all", {})
            except Exception as rb_exc:
                rollback.append({"component": "reload_all", "status": "failed", "error": type(rb_exc).__name__})

            http_exc = HTTPException(
                502,
                {"message": "Entity migration failed and rollback was attempted", "error": type(exc).__name__, "rollback": rollback},
            )
            audit_event(
                "entity_migration_execute",
                old,
                "failed",
                {"new_entity_id": new, "plan_hash": request.plan_hash, "steps": steps, "rollback": rollback},
                error=http_exc,
                diff="\n".join(diffs) if diffs else None,
            )
            raise http_exc

        audit = audit_event(
            "entity_migration_execute",
            old,
            "success",
            {
                "new_entity_id": new,
                "plan_hash": request.plan_hash,
                "steps": steps,
                "yaml_backups": yaml_backups,
                "dashboard_backups": dashboard_backups,
            },
            diff="\n".join(diffs) if diffs else None,
        )
        return {
            "status": "success",
            "old_entity_id": old,
            "new_entity_id": new,
            "plan_hash": request.plan_hash,
            "steps": steps,
            "yaml_backups": yaml_backups,
            "dashboard_backups": dashboard_backups,
            "verified": True,
            "audit_event_id": audit["event_id"],
        }



# -----------------------------------------------------------------------------
# GPT CONSOLIDATED API / PARALLEL READ BATCH
# -----------------------------------------------------------------------------


def _batch_required_str(params: dict[str, Any], name: str) -> str:
    value = params.get(name)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(422, f"{name} is required")
    return value.strip()


def _batch_int(
    params: dict[str, Any],
    name: str,
    default: int,
    minimum: int,
    maximum: int | None,
) -> int:
    value = params.get(name, default)
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{name} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        raise HTTPException(422, f"{name} must be at least {minimum}" if maximum is None else
                            f"{name} must be between {minimum} and {maximum}")
    return value


def _batch_bool(params: dict[str, Any], name: str, default: bool = False) -> bool:
    value = params.get(name, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    raise HTTPException(422, f"{name} must be a boolean")


def _batch_choice(
    params: dict[str, Any],
    name: str,
    default: str,
    allowed: set[str],
) -> str:
    value = str(params.get(name, default))
    if value not in allowed:
        raise HTTPException(
            422,
            f"{name} must be one of: {', '.join(sorted(allowed))}",
        )
    return value


class _ConfigSearchEntries:
    """Materialize context only for matches that are actually sent on a page."""
    def __init__(self, source):
        self.lines = source["lines"]
        self.indices = source["indices"]
        self.context = source["context"]

    def __len__(self):
        return len(self.indices)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        line = self.indices[index]
        start = max(0, line - self.context)
        end = min(len(self.lines), line + self.context + 1)
        return {"match_line": line + 1, "start_line": start + 1,
                "end_line": end, "content": "".join(self.lines[start:end])}


def _batch_config_search(path: str, query: str, context: int):
    file = safe_path(path)
    if not file.exists():
        raise HTTPException(404, "File not found")
    if file.stat().st_size > MAX_FILE_SIZE:
        raise HTTPException(413, "File too large")
    lines = file.read_text(encoding="utf-8").splitlines(keepends=True)
    needle = query.lower()
    return {"__ha_gpt_config_search__": True, "path": path, "query": query,
            "context": context, "lines": lines,
            "indices": [i for i, line in enumerate(lines) if needle in line.lower()]}


def _batch_temporal_page(item: dict[str, Any], state: dict[str, Any] | None = None):
    """Fetch one recorder work window; the cursor continues the full query.

    HA can include a baseline state at the beginning of each history window.
    Preserve it, and identify the window so consumers can distinguish it from
    a new event. Never silently discard old points or cap the total date range.
    """
    kind = item["type"]
    params = _batch_parameters(item)
    # The HA REST API uses end_time while Forge traditionally exposes end.
    # Accept both common spellings, and never silently ignore a requested date.
    for key in ("start", "end"):
        alias = key + "_time"
        if alias in params:
            if key in params and params[key] != params[alias]:
                raise HTTPException(422, f"Conflicting {key} and {alias}")
            params[key] = params[alias]
        if key in params and params[key] is not None and not isinstance(params[key], str):
            raise HTTPException(422, f"{key} must be an ISO datetime string")
    entities: list[str] = []
    if kind == "history":
        supplied = params.get("entity_ids")
        if isinstance(supplied, str):
            entities = [x.strip() for x in supplied.split(",") if x.strip()]
        elif isinstance(supplied, list) and all(isinstance(x, str) for x in supplied):
            entities = [x.strip() for x in supplied if x.strip()]
        if not entities:
            raise HTTPException(422, "entity_ids is required")
    if state is None:
        validate_period(params.get("start"), params.get("end"))
        range_end = _parse_datetime(params.get("end")) or datetime.now(timezone.utc)
        range_start = _parse_datetime(params.get("start")) or (
            range_end - (timedelta(days=1) if kind == "history" else timedelta(hours=1)))
        state = {"range_start": range_start.isoformat(), "range_end": range_end.isoformat(),
                 "start": range_start.isoformat(), "entity_offset": 0}
    range_start = _parse_datetime(state["range_start"])
    range_end = _parse_datetime(state["range_end"])
    start = _parse_datetime(state["start"])
    entity_offset = state["entity_offset"]
    group = entities[entity_offset:entity_offset + HISTORY_WINDOW_ENTITIES]
    # Smaller windows for many entities. No upper limit on the full request.
    days = max(1, min(HISTORY_WINDOW_DAYS, HISTORY_WINDOW_DAYS * 3 // max(1, len(group))))
    if kind == "logbook" and not params.get("entity_id"):
        days = 1
    # Default to one hour for state history: a single frequent sensor can
    # otherwise materialize hundreds of thousands of rows before wire paging.
    # An explicit larger window is still available for authorized bulk reads.
    window_hours = _batch_int(params, "window_hours", 1 if kind == "history" else days * 24, 1, None)
    # The work window can be reduced, but never enlarged beyond the recorder
    # safety window. The full requested range remains accessible via cursor.
    end = min(start + timedelta(hours=min(window_hours, days * 24)), range_end)
    if kind == "history":
        data = get_history(
            entity_ids=",".join(group), start=start.isoformat(), end=end.isoformat(),
            minimal_response=_batch_bool(params, "minimal_response", True),
            no_attributes=_batch_bool(params, "no_attributes", False),
            significant_changes_only=_batch_bool(params, "significant_changes_only", False),
            limit_per_entity=None)
    else:
        data = get_logbook(start=start.isoformat(), end=end.isoformat(),
                           entity_id=params.get("entity_id"), limit=None)
    next_state = None
    if end < range_end:
        next_state = {**state, "start": end.isoformat()}
    elif kind == "history" and entity_offset + len(group) < len(entities):
        next_state = {**state, "start": range_start.isoformat(),
                      "entity_offset": entity_offset + len(group)}
    return {"__ha_gpt_time_page__": True, "value": data, "next_state": next_state,
            "window": {"start": start.isoformat(), "end": end.isoformat(),
                       "range_start": range_start.isoformat(), "range_end": range_end.isoformat(),
                       "entity_offset": entity_offset, "entity_count": len(group),
                       "total_entities": len(entities), "more_windows": next_state is not None}}


def _batch_read_one(item: dict[str, Any]) -> Any:
    if not isinstance(item, dict):
        raise HTTPException(422, "Every batch item must be an object")

    kind = item.get("type")
    if not isinstance(kind, str) or not kind:
        raise HTTPException(422, "Every batch item requires type")

    # Backwards compatible: accept the old nested params object, but also
    # accept all batch parameters flat on the item. The flat form is exposed
    # to Custom GPT because arbitrary additionalProperties are not reliably
    # surfaced by the Actions UI.
    params = item.get("params") or {}
    if not isinstance(params, dict):
        raise HTTPException(422, "params must be an object")

    params = dict(params)
    for key, value in item.items():
        if key not in {"type", "request_id", "params"}:
            params[key] = value

    if kind == "config_files":
        return list_files(limit=None, refresh=False)

    if kind == "config_file":
        return read_file(path=_batch_required_str(params, "path"))

    if kind == "config_search":
        return _batch_config_search(_batch_required_str(params, "path"),
                                    _batch_required_str(params, "q"),
                                    _batch_int(params, "context", 20, 0, None))

    if kind == "automation":
        return get_automation(
            alias=params.get("alias"),
            id=params.get("automation_id") or params.get("id"),
        )

    if kind == "info":
        mode=_batch_choice(params,"mode","overview",{"info","overview"})
        if mode=="overview":
            config=ha_request("GET","/api/config",timeout=10);states=ha_request("GET","/api/states",timeout=20)
            if not isinstance(config,dict) or not isinstance(states,list):raise HTTPException(502,"Home Assistant overview unavailable")
            from collections import Counter
            domains=Counter();unavailable=unknown=0
            for state in states:
                if not isinstance(state,dict) or not isinstance(state.get("entity_id"),str) or "." not in state["entity_id"]:continue
                domains[state["entity_id"].split(".",1)[0]]+=1
                unavailable+=state.get("state")=="unavailable";unknown+=state.get("state")=="unknown"
            components=config.get("components")
            return {"mode":"overview","version":config.get("version"),"state":config.get("state"),"time_zone":config.get("time_zone"),
                "language":config.get("language"),"supervisor_detected":"hassio" in components if isinstance(components,list) else None,
                "entity_count":sum(domains.values()),"entities_by_domain":dict(sorted(domains.items())),"unavailable":unavailable,"unknown":unknown}
        return ha_info(mode="info",domain=None,q=None,entity_id=None,status="all")

    if kind == "services":
        return ha_info(
            mode="services",
            domain=params.get("domain"),
            q=params.get("q"),
            entity_id=None,
            status="all",
        )

    if kind == "todo":
        status = _batch_choice(
            params,
            "status",
            "all",
            {"all", "needs_action", "completed"},
        )
        return ha_info(
            mode="todo",
            domain=None,
            q=None,
            entity_id=_batch_required_str(params, "entity_id"),
            status=status,
            limit=None,  # Internal call: page after q filtering and compaction.
        )

    if kind == "state":
        state=get_state(_batch_required_str(params,"entity_id"))
        if "fields" in params:
            if __package__:
                from .state_query import query
            else:
                from state_query import query
            value=query({"all":True,"fields":params["fields"]},[state],None,_redact_sensitive)
            if len(value["items"])!=1:raise HTTPException(502,"Exact state projection unavailable")
            return {**value["items"][0],"entity_id":state["entity_id"],"truncated_values":value["truncated_values"]}
        return state

    if kind == "state_query":
        if __package__:
            from .state_query import validate,query,META
        else:
            from state_query import validate,query,META
        _,needed=validate(params)
        states=ha_request("GET","/api/states",timeout=20)
        registries=None
        if needed&META:
            registries=[_entity_registry_list_snapshot(),ha_ws_command({"type":"config/device_registry/list"}),ha_ws_command({"type":"config/area_registry/list"})]
        return query(params,states,registries,_redact_sensitive)

    if kind == "search_states":
        mode=_batch_choice(params,"mode","exact",{"exact","fuzzy"})
        if mode=="fuzzy":return fuzzy_state_suggestions(_batch_required_str(params,"q"))
        return search_states(q=_batch_required_str(params, "q"),limit=None)

    if kind == "calendar":
        mode=_batch_choice(params,"mode","list",{"list","events"})
        if mode=="list":
            try:
                data=ha_request("GET","/api/calendars",timeout=15)
            except HTTPException as exc:
                if exc.status_code!=404:raise
                config=ha_request("GET","/api/config",timeout=15)
                components=config.get("components") if isinstance(config,dict) else None
                if isinstance(components,list) and not any(isinstance(c,str) and (c=="calendar" or c.endswith(".calendar")) for c in components):
                    return []
                raise
            if not isinstance(data,list):raise HTTPException(502,"Calendar inventory unavailable")
            return [{k:r[k] for k in ("entity_id","name") if k in r} for r in data if isinstance(r,dict)]
        entity=_batch_required_str(params,"entity_id")
        if not re.fullmatch(r"calendar\.[a-z0-9_]{1,127}",entity):raise HTTPException(422,"A calendar entity ID is required")
        start=_parse_datetime(_batch_required_str(params,"start"));end=_parse_datetime(_batch_required_str(params,"end"))
        if start is None or end is None or start.tzinfo is None or end.tzinfo is None or end<=start:
            raise HTTPException(422,"Calendar events require an increasing timezone-aware ISO time range")
        if end-start>timedelta(days=31):raise HTTPException(422,"Use calendar windows of at most 31 days; larger ranges can be queried in batches")
        events=ha_request("GET",f"/api/calendars/{entity}",params={"start":start.isoformat(),"end":end.isoformat()},timeout=30)
        if not isinstance(events,list):raise HTTPException(502,"Calendar events unavailable")
        return _redact_sensitive(events)

    if kind == "backups":
        _batch_choice(params,"mode","list",{"list"})
        data=ha_ws_command({"type":"backup/info"},timeout=30)
        if not isinstance(data,dict) or not isinstance(data.get("backups"),list):raise HTTPException(502,"Home Assistant backup inventory unavailable")
        agent_errors=data.get("agent_errors")
        rows=[]
        for backup in data["backups"]:
            if not isinstance(backup,dict):continue
            row={k:backup[k] for k in ("backup_id","name","date","size","homeassistant_version","database_included","protected","type") if k in backup and isinstance(backup[k],(str,int,float,bool,type(None)))}
            for k in ("addons","folders","failed_agent_ids"):
                if isinstance(backup.get(k),list):row[k+"_count"]=len(backup[k])
            if row:rows.append(_redact_sensitive(row))
        result={"mode":"list","state":data.get("state"),"agent_error_count":len(agent_errors) if isinstance(agent_errors,dict) else None,"complete":agent_errors=={} and len(rows)==len(data["backups"]),"backups":rows}
        for k in ("last_attempted_automatic_backup","last_completed_automatic_backup","next_automatic_backup"):
            if isinstance(data.get(k),(str,type(None))):result[k]=data.get(k)
        return result

    if kind == "blueprints":
        mode=_batch_choice(params,"mode","list",{"list","get"})
        domain=_batch_choice(params,"domain","automation",{"automation","script","template"})
        path=_batch_required_str(params,"path") if mode=="get" else None
        if path is not None and (len(path)>512 or Path(path).is_absolute() or ".." in Path(path).parts or "\\" in path):raise HTTPException(422,"Invalid blueprint path")
        data=ha_ws_command({"type":"blueprint/list","domain":domain},timeout=20)
        if not isinstance(data,dict):raise HTTPException(502,"Blueprint inventory unavailable")
        if mode=="get" and path not in data:raise HTTPException(404,"Installed blueprint not found")
        rows=[]
        for name,value in sorted(data.items()):
            if not isinstance(name,str) or (path is not None and name!=path) or not isinstance(value,dict):continue
            metadata=value.get("metadata")
            row={"path":name,"domain":domain,"valid":isinstance(metadata,dict),"yaml_available":False}
            if isinstance(metadata,dict):
                row.update({k:metadata[k] for k in ("name","description") if isinstance(metadata.get(k),str)})
                if mode=="get" or not _batch_bool(params,"summary_only",True):row["metadata"]=_redact_sensitive(metadata)
            if mode=="get":
                try:
                    manager=_native_management();file=manager._blueprint_path(domain,name);source=manager._read_blueprint(file)
                    if source is not None:
                        row["yaml_available"]=True;row["yaml_hash"]=config_hash(source)
                        if not _batch_bool(params,"summary_only",True):row["yaml"]=_redact_known_secrets(source)
                except HTTPException:pass
            rows.append(_redact_sensitive(row))
        return rows

    if kind == "entity_registry":
        mode = _batch_choice(
            params,
            "mode",
            "entities",
            {"entities", "entry", "categories"},
        )
        return list_entity_registry(
            mode=mode,
            q=params.get("q"),
            limit=None,
            entity_id=params.get("entity_id"),
            scope=str(params.get("scope", "helpers")),
        )

    if kind == "dependencies":
        entity_id = _batch_required_str(params, "entity_id")
        return _batch_cached(_stable_cache_key("dependencies:inventory", entity_id),
                             lambda: _dependency_inventory(entity_id))

    if kind == "registry_diagnostics":
        mode = _batch_choice(params, "mode", "issues", {"issues", "all"})
        return inspect_registry(
            ha_ws_command({"type": "config/entity_registry/list"}),
            ha_request("GET", "/api/states"),
            ha_ws_command({"type": "config/device_registry/list"}),
            ha_ws_command({"type": "config/area_registry/list"}),
            ha_ws_command({"type": "config_entries/get"}),
            mode=mode, domain=params.get("domain"), query=params.get("q"))

    if kind == "devices":
        if _batch_choice(params,"mode","list",{"list","detail"})=="detail":return _device_detail(params)
        return list_devices(q=params.get("q"), limit=None)

    if kind == "areas":
        return list_areas(q=params.get("q"), limit=None)

    if kind == "labels":
        items = ha_ws_command({"type": "config/label_registry/list"}) or []
        if params.get("q"):
            needle = str(params["q"]).casefold()
            items = [item for item in items if needle in json.dumps(item, ensure_ascii=False).casefold()]
        return items

    if kind == "floors":
        items = ha_ws_command({"type": "config/floor_registry/list"}) or []
        if params.get("q"):
            needle = str(params["q"]).casefold()
            items = [item for item in items if needle in json.dumps(item, ensure_ascii=False).casefold()]
        return items

    if kind == "integrations":
        domain = params.get("domain")
        refresh = _batch_bool(params, "refresh", False)
        return get_integrations(domain=domain, refresh=refresh, full=_batch_bool(params, "full", False),
                                mode=params.get("mode"), q=params.get("q"))

    if kind == "integration":
        domain = _batch_required_str(params, "domain")
        command = _batch_required_str(params, "command")
        payload = params.get("payload") or {}
        if not isinstance(payload, dict):
            raise HTTPException(422, "payload must be an object")
        timeout = float(params.get("timeout", INTEGRATION_READ_TIMEOUT))
        return _integration_execute(
            domain,
            command,
            payload,
            confirm_write=False,
            timeout=timeout,
            require_read=True,
            refresh=_batch_bool(params, "refresh", False),
        )

    if kind == "storage_inventory":
        return _storage_inventory()

    if kind == "energy":
        return _energy_get()
    if kind == "capabilities":
        return api_capabilities()

    if kind == "template":
        return render_template(
            TemplateRequest(template=_batch_required_str(params, "template"))
        )

    if kind in {"history", "logbook"}:
        return _batch_temporal_page(item)

    if kind == "system_log":
        return get_system_log(
            q=params.get("q"),
            level=params.get("level"),
            limit=None,
        )

    if kind == "error_log":
        return get_error_log(
            q=params.get("q"),
            tail_lines=_batch_int(params, "tail_lines", 1, 1, None) if "tail_lines" in params else None,
            context=_batch_int(params, "context", 3, 0, None),
        )

    if kind == "traces":
        return list_traces(
            entity_id=params.get("entity_id"),
            automation_id=params.get("automation_id"),
            alias=params.get("alias"),
            limit=None,
            order=_batch_choice(
                params,
                "order",
                "newest",
                {"newest", "oldest"},
            ),
        )

    if kind == "trace":
        return get_trace(
            run_id=_batch_required_str(params, "run_id"),
            entity_id=params.get("entity_id"),
            automation_id=params.get("automation_id"),
            alias=params.get("alias"),
            include_config=_batch_bool(params, "include_config", False),
        )

    if kind == "dashboard":
        return get_dashboard(
            mode=_batch_choice(
                params,
                "mode",
                ("fragment" if params.get("pointer") is not None else
                 "search" if params.get("q") is not None else
                 "get" if "url_path" in params else "list"),
                {"list", "get", "search", "fragment", "resources", "resource_audit"},
            ),
            url_path=str(params.get("url_path", "default")),
            q=params.get("q"),
            pointer=params.get("pointer"),
            max_matches=None,
            summary_only=_batch_bool(params, "summary_only", True),
        )

    if kind == "write_journal":
        if set(params) - {"cursor", "limit", "summary_only"}:
            raise HTTPException(422, "Unsupported write journal read parameter")
        return app.state.write_guard.unresolved()

    if kind == "audit":
        for name in ("since", "until", "journal_id"):
            if name in params and not isinstance(params[name], str):
                raise HTTPException(422, f"{name} must be a string")
        return list_audit_events(
            limit=None,
            action=params.get("action"),
            status=params.get("status"),
            q=params.get("q"),
            event_id=params.get("event_id"),
            include_diff=_batch_bool(params, "include_diff", False),
            since=params.get("since"), until=params.get("until"), journal_id=params.get("journal_id"),
        )

    raise HTTPException(422, f"Unsupported batch read type: {kind}")


# Shared batch response ceiling, measured in serialized UTF-8 JSON.
# An individual result may use the remaining overall budget.
BATCH_MAX_BYTES = MAX_RESPONSE_BYTES


def _batch_json_bytes(value: Any) -> int:
    return json_bytes(value)


def _batch_set_response_bytes(value: dict[str, Any]) -> int:
    """Exact self-inclusive compact JSON byte count with one serialization.

    Replacing integer zero changes only the number of ASCII decimal digits;
    iterate that small integer instead of serializing large data repeatedly.
    """
    value["response_bytes"] = 0
    base = _batch_json_bytes(value) - 1
    size = base + 1
    while True:
        adjusted = base + len(str(size))
        if adjusted == size:
            value["response_bytes"] = size
            return size
        size = adjusted


def _batch_parameters(item: dict[str, Any]) -> dict[str, Any]:
    params = dict(item.get("params") or {})
    params.update({
        key: value for key, value in item.items()
        if key not in {"type", "request_id", "params"}
    })
    return params


def _batch_cursor(item: dict[str, Any]) -> dict[str, Any]:
    params = _batch_parameters(item)
    cursor = params.pop("cursor", None)
    # Page size can change while retaining the same source query.
    params.pop("limit", None)
    fingerprint = hashlib.sha256(json.dumps(
        {"type": item.get("type"), "params": params}, ensure_ascii=False,
        sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    result = {"offset": 0, "fragment_offset": None, "snapshot": None,
              "temporal": False, "fingerprint": fingerprint}
    if cursor is None or cursor == "":
        return result
    match = re.fullmatch(r"(?:s([0-9a-f]{32})\.)?(j?)(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?:([0-9a-f]{12})", str(cursor))
    time_match = re.fullmatch(r"t([0-9a-f]{32}):([0-9a-f]{12})", str(cursor))
    if time_match and time_match.group(2) == fingerprint[:12]:
        return {**result, "snapshot": time_match.group(1), "temporal": True}
    if not match or match.group(5) != fingerprint[:12]:
        # Accept the previous release's stateless cursor for an unchanged query.
        old_params = _batch_parameters(item)
        old_params.pop("cursor", None)
        legacy = hashlib.sha256(json.dumps({"type": item.get("type"), "params": old_params},
                    ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:12]
        if not match or match.group(1) or match.group(4) or match.group(5) != legacy:
            raise HTTPException(422, "Invalid cursor for these read parameters")
    number = int(match.group(3))
    if match.group(2) == "j":
        result["offset"] = number if match.group(4) is not None else 0
        result["fragment_offset"] = int(match.group(4)) if match.group(4) is not None else number
    else:
        if match.group(4) is not None:
            raise HTTPException(422, "Invalid cursor offset")
        result["offset"] = number
    result["snapshot"] = match.group(1)
    return result


def _batch_offset(item: dict[str, Any]) -> tuple[int, str]:
    cursor = _batch_cursor(item)
    return cursor["offset"], cursor["fingerprint"][:12]


def _batch_summary(kind: str, value: Any) -> Any:
    fields = {
        "todo": ("uid", "summary", "status", "due", "due_datetime"),
        "entity_registry": (
            "entity_id", "unique_id", "platform", "device_id", "area_id",
            "name", "original_name", "disabled_by", "hidden_by", "config_entry_id",
        ),
        "devices": ("id", "name", "name_by_user", "area_id", "manufacturer", "model", "disabled_by"),
        "labels": ("label_id", "name", "description", "icon", "color"),
        "floors": ("floor_id", "name", "level", "icon", "aliases"),
        "traces": ("run_id", "timestamp", "last_step", "state", "script_execution", "error"),
        "audit": ("event_id", "timestamp", "action", "target", "status", "error", "diff_file"),
        "system_log": ("name", "level", "count", "timestamp", "first_occurred", "last_occurred"),
        "search_states": ("entity_id", "state", "friendly_name", "match_type", "similarity"),
        "calendar": ("entity_id","name","summary","start","end","uid","recurrence_id"),
    }
    if kind == "system_log" and isinstance(value, dict):
        out = {k: value[k] for k in fields[kind] if k in value}
        message = value.get("message")
        if isinstance(message, list):
            message = next((v for v in reversed(message) if isinstance(v, str)), "")
        if isinstance(message, str):
            out["message"] = message[:600]
            if len(message) > 600:
                out["message_truncated"] = True
        return out
    keys = fields.get(kind)
    if keys and isinstance(value, dict):
        return {key: value[key] for key in keys if key in value}
    return value


def _batch_prepare_value(item: dict[str, Any], value: Any):
    """Return (container, list, replacement key, metadata) for paged output."""
    kind = item["type"]
    params = _batch_parameters(item)
    summary = _batch_bool(params, "summary_only", kind in {
        "todo", "traces", "trace", "history", "entity_registry", "devices", "labels", "floors", "audit", "search_states", "services", "calendar", "blueprints", "backups", "system_log",
    })
    if kind == "audit" and params.get("event_id") and "summary_only" not in params:
        summary = False
    if kind == "dashboard" and isinstance(value, dict) and value.get("mode") == "search":
        summary = _batch_bool(params, "summary_only", True)
    limit_key = "limit" if "limit" in params else (
        "max_matches" if kind in {"config_search", "dashboard"} and "max_matches" in params else
        "limit_per_entity" if kind == "history" and "limit_per_entity" in params else None)
    limit = _batch_int(params, limit_key, 1, 1, None) if limit_key else (DEFAULT_LIST_LIMIT if kind in {"state_query","search_states","entity_registry","devices","areas","labels","floors","services","todo","config_files","integrations","calendar","backups","blueprints","audit","system_log","error_log","traces"} else None)
    offset, fingerprint = _batch_offset(item)
    if kind == "config_search" and isinstance(value, dict) and value.get("__ha_gpt_config_search__") is True:
        entries = _ConfigSearchEntries(value)
        value = {"path": value["path"], "query": value["query"], "matches": [],
                 "total_count": len(entries), "available_count": len(entries), "source_cap_reached": False}
        return value, entries, "matches", {"summary_only": False, "limit": limit, "offset": offset,
                                            "fingerprint": fingerprint, "total_count": len(entries)}
    # Explicit textual line windows preserve exact bytes for large YAML blocks.
    if kind in {"config_file", "automation"} and (
        "line_start" in params or "line_count" in params
    ):
        if not isinstance(value, dict) or not isinstance(value.get("content"), str):
            raise HTTPException(502, "Expected a text content field")
        lines = value["content"].splitlines(keepends=True)
        line_start = _batch_int(params, "line_start", 1, 1, None)
        line_count = _batch_int(params, "line_count", len(lines) or 1, 1, None)
        begin = line_start - 1
        value = {**value, "content": "".join(lines[begin:begin + line_count]),
                 "total_lines": len(lines), "line_start": line_start,
                 "next_line": begin + line_count + 1 if begin + line_count < len(lines) else None,
                 "partial": begin > 0 or begin + line_count < len(lines)}

    if kind == "todo":
        entity_id = params.get("entity_id")
        response = value.get("service_response", {}).get("response", {})
        document = response.get(entity_id, {}) if isinstance(response, dict) else {}
        entries = document.get("items") if isinstance(document, dict) else None
        if not isinstance(entries, list):
            raise HTTPException(502, "Todo service response has no items list")
        q = params.get("q")
        if q:
            needle = str(q).casefold()
            entries = [x for x in entries if needle in json.dumps(x, ensure_ascii=False).casefold()]
        if summary:
            entries = [_batch_summary("todo", x) for x in entries]
        value = {"mode": "todo", "entity_id": entity_id, "status": params.get("status", "all"),
                 "query": q, "summary_only": summary, "items": entries}
        return value, entries, "items", {"summary_only": summary, "limit": limit, "offset": offset,
                                         "fingerprint": fingerprint}

    if kind == "dashboard" and isinstance(value, dict) and value.get("mode") == "search":
        # In summary mode the dashboard reader avoids constructing full editing containers.
        entries = value.get("matches", [])
        if summary:
            value = {k: v for k, v in value.items() if k != "containers"}
        elif entries:
            # Full containers aren't independently pageable. Use fragment reads instead.
            return value, None, None, {"summary_only": summary}
        return value, entries, "matches", {"summary_only": summary, "limit": limit, "offset": offset,
                                            "fingerprint": fingerprint}

    if kind == "services" and isinstance(value, dict) and isinstance(value.get("services"), list):
        # Page by service, not by domain. One domain may contain hundreds of
        # services; making each domain one list item can trigger HTTP 413.
        entries = []
        for group in value["services"]:
            if not isinstance(group, dict):
                continue
            domain = group.get("domain")
            for name, detail in (group.get("services") or {}).items():
                record = {"domain": domain, "service": name}
                if summary:
                    if isinstance(detail, dict):
                        record["name"] = detail.get("name", name)
                        record["description"] = str(detail.get("description") or "")
                        record["field_names"] = list((detail.get("fields") or {}).keys())
                else:
                    record["detail"] = detail
                entries.append(record)
        value = {"mode": "services", "services": entries}
        return value, entries, "services", {"summary_only": summary, "limit": limit,
            "offset": offset, "fingerprint": fingerprint}

    if kind == "history" and summary and isinstance(value, list):
        entries = []
        for group in value:
            if not isinstance(group, list):
                continue
            entity_id = next((state.get("entity_id") for state in group
                              if isinstance(state, dict) and state.get("entity_id")), None)
            for state in group:
                if not isinstance(state, dict):
                    continue
                record = {key: state[key] for key in
                          ("entity_id", "state", "last_changed", "last_updated") if key in state}
                if entity_id and not record.get("entity_id"):
                    record["entity_id"] = entity_id
                entries.append(record)
        return entries, entries, None, {"summary_only": True, "limit": limit, "offset": offset,
                                       "fingerprint": fingerprint}

    if kind == "trace" and params.get("pointer") is not None and isinstance(value, dict):
        pointer = params["pointer"]
        return {"entity_id": value.get("entity_id"), "run_id": params.get("run_id"),
                "pointer": pointer, "fragment": _json_pointer_get(value, pointer)}, None, None, {"summary_only": False}
    if kind == "trace" and summary and isinstance(value, dict):
        # Detailed trace paths may be huge. Use pointer for an exact subfragment.
        value = {key: value[key] for key in ("entity_id", "run_id", "timestamp", "last_step", "state", "error") if key in value} | {
            "run_id": value.get("run_id", params.get("run_id")),
            "available_keys": list(value), "summary_only": True,
        }

    if isinstance(value, list):
        if summary:
            value = [_batch_summary(kind, x) for x in value]
        return value, value, None, {"summary_only": summary, "limit": limit, "offset": offset,
                                   "fingerprint": fingerprint}

    if kind == "dashboard" and isinstance(value, dict) and value.get("mode") in {"resources", "resource_audit"}:
        return value, value["resources"], "resources", {"summary_only": False, "limit": limit, "offset": offset, "fingerprint": fingerprint}
    if kind == "integration" and isinstance(value, dict) and isinstance(value.get("result"), list):
        return value, value["result"], "result", {"summary_only": False, "limit": limit, "offset": offset, "fingerprint": fingerprint}
    if kind == "integrations" and isinstance(value, dict) and value.get("mode") == "functions":
        return value, value["functions"], "functions", {"summary_only": False, "limit": limit, "offset": offset,
                                                        "fingerprint": fingerprint, "total_count": len(value["functions"])}
    list_key = {
        "services": "services", "traces": "traces", "entity_registry": "categories",
        "dashboard": "dashboards", "config_search": "matches", "error_log": "lines",
        "integrations": "integrations", "backups": "backups", "state_query": "items",
    }.get(kind)
    if list_key and isinstance(value, dict) and isinstance(value.get(list_key), list):
        value = dict(value)
        entries = value[list_key]
        if summary:
            entries = [_batch_summary(kind, x) for x in entries]
        return value, entries, list_key, {"summary_only": summary, "limit": limit, "offset": offset,
                                          "fingerprint": fingerprint,
                                          "total_count": value.get("total_count", len(entries)),
                                          "source_cap_reached": value.get("source_cap_reached", False)}

    return value, None, None, {"summary_only": summary, "offset": offset, "fingerprint": fingerprint}


def _batch_page(value: Any, entries: list[Any], key: str | None, offset: int, take: int) -> Any:
    page = entries[offset:offset + take]
    if key is None:
        return page
    return {**value, key: page}


class _BatchRecordView:
    """Request-local read-ahead of immutable, indexed snapshot records."""
    def __init__(self, owner, token, count):
        self.owner, self.token, self.count = owner, token, count
        self.start, self.block = 0, []

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self.count))]
        if index < 0 or index >= self.count:
            raise IndexError(index)
        if not self.start <= index < self.start + len(self.block):
            self.start = index
            self.block = READ_SNAPSHOTS.record_block(self.owner, self.token, index)
        return self.block[index - self.start]


def _batch_item(item: dict[str, Any], payload: Any, ident: str, duration_ms: float,
                budget: int, snapshot_cache: dict | None = None) -> dict[str, Any]:
    cursor = _batch_cursor(item)
    snapshot = None if cursor["temporal"] else cursor["snapshot"]
    placeholder = "0" * 32
    token = snapshot or placeholder
    fp = cursor["fingerprint"]
    offset = cursor["offset"]
    fragment_offset = cursor["fragment_offset"]
    if isinstance(payload, tuple) and len(payload) == 2 and isinstance(payload[1], _BatchRecordView):
        header, entries = payload
        value, key, meta = header["value"], header["key"], dict(header["meta"])
        temporal, next_state = header["temporal"], header["next_state"]
        window = header["window"]
        # Limit is deliberately not part of the cursor fingerprint.
        params = _batch_parameters(item)
        limit_key = "limit" if "limit" in params else (
            "max_matches" if item["type"] in {"config_search", "dashboard"} and "max_matches" in params else
            "limit_per_entity" if item["type"] == "history" and "limit_per_entity" in params else None)
        meta["limit"] = _batch_int(params, limit_key, 1, 1, None) if limit_key else meta.get("limit")
    else:
        temporal = item["type"] in {"history", "logbook"} and isinstance(payload, dict) and payload.get("__ha_gpt_time_page__") is True
        next_state = payload.get("next_state") if temporal else None
        window = payload["window"] if temporal else None
        value, entries, key, meta = _batch_prepare_value(item, payload["value"] if temporal else payload)
    base: dict[str, Any] = {"id": ident, "type": item["type"], "ok": True,
                            "status_code": 200, "duration_ms": duration_ms}
    if temporal:
        base["time_window"] = window

    def continuation(end=None, char=None):
        if char is not None:
            return f"s{token}.j{offset}.{char}:{fp[:12]}"
        if end is not None:
            return f"s{token}.{end}:{fp[:12]}"
        return f"t{token}:{fp[:12]}" if next_state is not None else None

    def sized(output):
        _batch_set_response_bytes(output)
        return text_wire_bytes(output) <= budget

    def finish(output):
        if output.get("next_cursor") and snapshot is None:
            raw = compact_json(payload)
            cache_key = (fp, hashlib.sha256(raw.encode("utf-8")).digest())
            new_token = snapshot_cache.get(cache_key) if snapshot_cache is not None else None
            if new_token is None:
                # Keep config-search context lazy; materializing overlapping
                # line windows can multiply source size dramatically.
                if entries is not None and not isinstance(entries, _ConfigSearchEntries):
                    header = {"value": None if key is None else {**value, key: []},
                              "key": key, "meta": {**meta, "total_count": meta.get("total_count", len(entries))},
                              "temporal": temporal, "next_state": next_state, "window": window}
                    new_token = READ_SNAPSHOTS.put_records("batch:" + fp, header, entries)
                else:
                    new_token = READ_SNAPSHOTS.put("batch:" + fp, raw)
                if snapshot_cache is not None:
                    snapshot_cache[cache_key] = new_token
            # Replace only the cursor's token, not coincidental data text.
            output["next_cursor"] = output["next_cursor"].replace(placeholder, new_token, 1)
        return output

    if entries is None and fragment_offset is None:
        output = {**base, "result": value}
        if next_state is not None:
            output["next_cursor"] = continuation()
        if sized(output):
            return finish(output)
    elif entries is not None and fragment_offset is None:
        if offset > len(entries):
            raise HTTPException(422, "cursor exceeds the available results")
        upper = min(meta["limit"], len(entries) - offset) if meta["limit"] is not None else len(entries) - offset
        def list_result(selected):
            end = offset + len(selected)
            return {**base, "result": selected if key is None else {**value, key: selected},
                    "summary_only": meta["summary_only"],
                    "total_count": meta.get("total_count", len(entries)),
                    "returned_count": len(selected), "source_cap_reached": bool(meta.get("source_cap_reached")),
                    "next_cursor": continuation(end=end) if end < len(entries) else continuation()}
        selected = []
        empty = list_result(selected)
        sized(empty)
        # Reserve a few bytes for growing integer fields/cursor offsets.
        used = text_wire_bytes(empty) + 32
        for index in range(offset, offset + upper):
            entry = entries[index]
            cost = text_wire_bytes(entry) - 2 + (1 if selected else 0)
            if used + cost > budget:
                break
            selected.append(entry)
            used += cost
        # Check actual wire serialization, rather than relying on estimates.
        while selected:
            trial = list_result(selected)
            if sized(trial):
                return finish(trial)
            selected.pop()
        if offset == len(entries) and sized(empty):
            return finish(empty)

    # An individual oversized record uses lossless fragments; once it is
    # complete, continue with the following record. Never build the entire
    # remaining list just to fragment one large record.
    next_record = None
    if entries is not None:
        if offset >= len(entries):
            raise HTTPException(422, "cursor exceeds the available results")
        value = _batch_page(value, entries, key, offset, 1)
        next_record = offset + 1 if offset + 1 < len(entries) else None
    raw = compact_json(value)
    char_offset = fragment_offset or 0
    if char_offset > len(raw):
        raise HTTPException(422, "cursor exceeds the available JSON fragment")
    low, high, best = 0, min(len(raw) - char_offset, budget), None
    while low <= high:
        mid = (low + high) // 2
        nxt = char_offset + mid
        trial = {**base, "result": {"encoding": "json-fragment", "fragment": raw[char_offset:nxt]},
                 "returned_count": mid, "total_count": len(raw),
                 "fragment_list_offset": offset if entries is not None else None,
                 "next_cursor": continuation(char=nxt) if nxt < len(raw) else continuation(end=next_record),
                 "response_format": "json-fragment"}
        if sized(trial):
            best, low = trial, mid + 1
        else:
            high = mid - 1
    if best and (best["returned_count"] or char_offset == len(raw)):
        return finish(best)
    return {**base, "ok": False, "status_code": 413,
            "error": {"code": "response_budget_exceeded",
                      "message": "Response metadata exceeds this page's byte budget; retry this item alone or request a larger page",
                      "budget_bytes": budget}, "response_bytes": 0}


@app.post("/ha/read-batch", dependencies=[Depends(authorize)])
def read_batch(request: dict[str, Any]):
    started = time.perf_counter()
    all_items = request.get("requests")
    if not isinstance(all_items, list) or not all_items:
        raise HTTPException(422, "requests must contain at least one item")
    max_concurrency = _batch_int(request, "max_concurrency", 8, 1, 12)
    # Old clients requesting 4 MiB automatically get the new transport page.
    max_bytes = min(BATCH_MAX_BYTES, _batch_int(request, "max_response_bytes", DEFAULT_RESPONSE_BYTES, 8192, None))
    default_item = max_bytes if "max_response_bytes" in request else DEFAULT_ITEM_BYTES
    per_item_bytes = min(max_bytes, _batch_int(request, "max_item_bytes", default_item, 4096, None))
    payload_budget = max_bytes - min(ENVELOPE_RESERVE, max_bytes // 8)
    request_offset = _batch_int(request, "request_offset", 0, 0, len(all_items) - 1)
    # The number of requests in a batch is limited only by the input byte
    # budget. If even their response metadata will not fit, return a continuation
    # offset into the same request list without executing the deferred suffix.
    items = []
    metadata_budget = 0
    for item in all_items[request_offset:]:
        raw_id = item.get("request_id") or item.get("id") or "" if isinstance(item, dict) else ""
        if not isinstance(raw_id, str) or len(raw_id) > 256:
            raise HTTPException(422, "request_id must be a string of at most 256 characters")
        estimate = 1024 + text_wire_bytes(raw_id)
        if items and metadata_budget + estimate > payload_budget - 1200:
            break
        items.append(item)
        metadata_budget += estimate
    next_request_offset = request_offset + len(items)
    if next_request_offset == len(all_items):
        next_request_offset = None
    request_id = uuid.uuid4().hex[:16]
    shared_cache = _BatchSharedCache()
    snapshot_cache = {}

    def worker(item: dict[str, Any]):
        t = time.perf_counter()
        _BATCH_LOCAL.shared = shared_cache
        try:
            if not isinstance(item, dict):
                raise HTTPException(422, "Every batch item must be an object")
            cursor = _batch_cursor(item)
            if cursor["snapshot"]:
                owner, token = "batch:" + cursor["fingerprint"], cursor["snapshot"]
                indexed = READ_SNAPSHOTS.record_header(owner, token)
                if indexed is not None:
                    header, count = indexed
                    data = header if cursor["temporal"] else (header, _BatchRecordView(owner, token, count))
                else:
                    data = json.loads(READ_SNAPSHOTS.get(owner, token))
                if cursor["temporal"]:
                    if item.get("type") not in {"history", "logbook"} or not isinstance(data, dict) or not data.get("next_state"):
                        raise HTTPException(422, "Invalid time continuation")
                    data = _batch_temporal_page(item, data["next_state"])
            else:
                data = _batch_read_one(item)
            return True, data, round((time.perf_counter() - t) * 1000, 2)
        except HTTPException as exc:
            return False, (exc.status_code, exc.detail), round((time.perf_counter() - t) * 1000, 2)
        except Exception as exc:
            return False, (500, "Internal batch operation failed"), round((time.perf_counter() - t) * 1000, 2)
        finally:
            try:
                del _BATCH_LOCAL.shared
            except AttributeError:
                pass

    def computed_items():
        start = 0
        while start < len(items):
            with _batch_worker_window(min(max_concurrency, len(items) - start)) as granted:
                with concurrent.futures.ThreadPoolExecutor(max_workers=granted) as pool:
                    from contextvars import copy_context
                    futures = [pool.submit(copy_context().run, worker, item) for item in items[start:start + granted]]
                    completed = [future.result() for future in futures]
            # Release admission before serializing/paginating the results.
            yield from completed
            start += granted

    response: dict[str, Any] = {"request_id": request_id, "count": len(all_items),
                               "request_offset": request_offset, "returned_requests": len(items),
                               "next_request_offset": next_request_offset,
                               "parallel": True, "duration_ms": 0,
                               "max_response_bytes": max_bytes, "response_bytes": 0,
                               "cache_hits": 0, "cache_misses": 0,
                               "ws_commands": 0, "ha_core_http_requests": 0, "estimated_result_tokens": 0,
                               "token_estimate_method": "compact_result_bytes_divided_by_4_not_model_tokenization",
                               "results": []}
    used_bytes = text_wire_bytes(response)
    for index, (item, computed_item) in enumerate(zip(items, computed_items())):
        ok, payload, duration = computed_item
        ident = (item.get("request_id") or item.get("id") or f"r{request_offset+index+1}") if isinstance(item, dict) else f"r{request_offset+index+1}"
        kind = item.get("type") if isinstance(item, dict) else None
        remaining = len(items) - index
        # Fair share of the remaining wire budget. Small results donate their
        # unused bytes to later results; large early reads cannot starve the rest.
        allowance = min(per_item_bytes, max(256, (payload_budget - used_bytes - 1024) // remaining - 2))
        if ok:
            try:
                result = _batch_item(item, payload, ident, duration, allowance, snapshot_cache)
            except HTTPException as exc:
                result = {"id": ident, "type": kind, "ok": False, "duration_ms": duration,
                          "status_code": exc.status_code, "error": exc.detail}
            except Exception as exc:
                result = {"id": ident, "type": kind, "ok": False, "duration_ms": duration,
                          "status_code": 500, "error": "Internal batch response failed"}
        else:
            status, error = payload
            result = {"id": ident, "type": kind, "ok": False, "duration_ms": duration,
                      "status_code": status, "error": error}
        if not result.get("response_bytes"):
            _batch_set_response_bytes(result)
        if not result.get("ok") and text_wire_bytes(result) > allowance:
            # Diagnostic details, unlike read data, may be shortened explicitly.
            result["error"] = "Read failed; repeat this item alone for full error details"
            result["error_detail_truncated"] = True
            _batch_set_response_bytes(result)
        response["results"].append(result)
        used_bytes += text_wire_bytes(result) + 1

    response["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
    response["slowest_reads"] = [
        {"id": item["id"], "type": item["type"], "duration_ms": item["duration_ms"]}
        for item in sorted(response["results"], key=lambda x: x.get("duration_ms", 0), reverse=True)[:3]
        if item.get("duration_ms", 0) >= 250]
    response["performance_hint"] = ("Continue using next_cursor and/or next_request_offset"
                                    if next_request_offset is not None or any(x.get("next_cursor") for x in response["results"])
                                    else "batch complete")
    response["cache_hits"] = shared_cache.hits
    response["cache_misses"] = shared_cache.misses
    # Per-request logical upstream dispatches, not a global metric delta
    # (which wrongly counts unrelated concurrent requests or health probes).
    response["ws_commands"] = shared_cache.ws_commands
    response["ha_core_http_requests"] = shared_cache.http_requests
    response["estimated_result_tokens"] = (sum(r["response_bytes"] for r in response["results"]) + 3) // 4
    _batch_set_response_bytes(response)
    if text_wire_bytes(response) > payload_budget:
        response.pop("slowest_reads", None)
        response.pop("performance_hint", None)
        _batch_set_response_bytes(response)
    if text_wire_bytes(response) > payload_budget:
        # Never discard successful read data to fit a transport envelope.
        raise HTTPException(413, "Batch metadata does not fit this response budget; request a larger page")
    print(f"HA-GPT batch request_id={request_id} duration_ms={response['duration_ms']} "
          f"response_bytes={response['response_bytes']} reads={len(items)} "
          f"failures={sum(not x['ok'] for x in response['results'])}", flush=True)
    return response


# Zigbee2MQTT file logs are exposed read-only through an explicit allowlisted
# mount, not the Docker daemon socket. The MCP bridge enforces OAuth read scope.
if __package__:
    from .z2m_logs import Z2MLogRequest, read_z2m_logs, configured_log_root, supervisor_tail
else:
    from z2m_logs import Z2MLogRequest, read_z2m_logs, configured_log_root, supervisor_tail


def _ha_supervisor_log_tail(slug,count):
    # Only the actual inventoried app may reach HA's authenticated log proxy.
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}",slug) or type(count) is not int or not 1<=count<=1000:
        raise HTTPException(422,"Invalid app log selection")
    path="/api/hassio/addons/"+slug+"/logs";deadline=time.monotonic()+12;raw=bytearray()
    try:
        with httpx.Client(timeout=10,follow_redirects=False,trust_env=False) as client:
            with client.stream("GET",HA_URL+path,params={"lines":count,"no_colors":""},headers={**ha_headers(),"Accept":"text/plain"}) as response:
                if response.status_code not in (200,206) or "text/" not in response.headers.get("content-type","").lower():
                    raise HTTPException(503,"Home Assistant app log source unavailable")
                for chunk in response.iter_bytes():
                    if len(raw)+len(chunk)>2*1024*1024 or time.monotonic()>deadline:
                        raise HTTPException(413,"App log source exceeded bounded window; request fewer lines")
                    raw.extend(chunk)
    except httpx.HTTPError:raise HTTPException(503,"Home Assistant app log transport unavailable") from None
    return raw.decode("utf-8",errors="replace")

@app.post("/ha/zigbee2mqtt/logs", dependencies=[Depends(authorize)], include_in_schema=False)
def zigbee2mqtt_logs(request: Z2MLogRequest):
    policy=service_admin.z2m_log_policy(BACKUP_ROOT)
    if request.source=="live" and not policy["live"]:raise HTTPException(403,"Live Zigbee2MQTT logs disabled")
    if (request.source=="history" or request.cursor or request.app_slug) and not policy["history"]:raise HTTPException(403,"Saved Zigbee2MQTT logs disabled")
    live=getattr(app.state,"z2m_live_logs",None) if policy["live"] else None
    if request.source=="live" and (request.cursor or request.app_slug):
        raise HTTPException(422,"Live MQTT logs do not support file cursors or Supervisor app selection")
    recent=None
    if not request.cursor and not request.app_slug and request.source!="history":
        if live:
            recent=live.read(request)
            if request.source=="live" or recent.get("returned",0):
                recent["lines"]=[_redact_known_secrets(line) for line in recent["lines"]]
                return recent
        elif request.source=="live":
            return {"status":"unavailable","source":"zigbee2mqtt-mqtt-live","lines":[],"returned":0,"coverage_complete":False}
    if not policy["history"]:
        if recent is not None:
            recent["lines"]=[_redact_known_secrets(line) for line in recent["lines"]];recent["history_available"]=False
            return recent
        raise HTTPException(403,"Saved Zigbee2MQTT logs disabled")
    if __package__:
        from . import host_extension_client
    else:
        import host_extension_client
    if request.cursor and request.cursor.startswith(host_extension_client.PREFIX):
        cfg=host_extension_client.load(BACKUP_ROOT)
        if not cfg or request.app_slug is not None:raise HTTPException(409,"Host extension source no longer configured")
        return host_extension_client.read_logs(cfg,request)
    if request.app_slug is None:
        result=read_z2m_logs(request,configured_log_root(CONFIG_ROOT))
        if result.get("status")=="ok":return result
    else:result={"status":"not_installed","source":"haos-supervisor-app-log","lines":[],"returned":0}
    if __package__:
        from .supervisor_apps import select_log_app
    else:
        from supervisor_apps import select_log_app
    slug=select_log_app(lambda:ha_request("GET","/api/config",timeout=10),ha_ws_command,"zigbee2mqtt",request.app_slug)
    if slug:return supervisor_tail(request,slug,_ha_supervisor_log_tail,_redact_known_secrets)
    if request.app_slug is None and not request.cursor:
        cfg=host_extension_client.load(BACKUP_ROOT)
        if cfg:return host_extension_client.read_logs(cfg,request)
    if recent is not None and recent.get("status")=="ok":
        recent["history_available"]=False
        return recent
    return result


# Internal MCP operation routing. These authenticated REST handlers remain
# until MCP tools call application services directly. No arbitrary URL targets.

def _normalize_mcp_dispatch(value, reserved):
    if not isinstance(value, dict):
        return value
    data = dict(value)
    if "action" in data:
        action = data.pop("action")
        if "operation" in data and data["operation"] != action:
            raise ValueError("Conflicting action and operation")
        data["operation"] = action
    payload = data.get("payload", {})
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    payload = dict(payload)
    for key in list(data):
        if key not in reserved:
            item = data.pop(key)
            if key in payload and payload[key] != item:
                raise ValueError(f"Conflicting parameter: {key}")
            payload[key] = item
    data["payload"] = payload
    return data


def _validate_mcp_dispatch_payload(model, payload):
    if set(payload) - set(model.model_fields):
        raise HTTPException(422, "Unsupported payload fields")
    try:
        return model.model_validate(payload)
    except ValueError as exc:
        raise HTTPException(422, "Invalid operation payload") from exc


class MCPRegistryRequest(BaseModel):
    operation: Literal["capabilities", "get", "update", "list", "create"]
    kind: Literal["entity", "device", "area", "category", "label", "floor"] = "entity"
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def normalize(cls, value):
        return _normalize_mcp_dispatch(
            value, {"operation", "kind", "payload"}
        )


@app.post("/ha/manage-registry", dependencies=[Depends(authorize)])
def manage_mcp_registry(request: MCPRegistryRequest):
    payload = request.payload

    if request.operation == "capabilities":
        if payload:
            raise HTTPException(422, "Unexpected payload")
        return {
            "operations": ["capabilities", "get", "update", "list", "create"],
            "update_kinds": ["entity", "device", "area", "category", "label", "floor"],
            "create_kinds": ["category", "label", "floor"],
            "category_operations": ["list", "create", "update"],
            "get_kinds": ["entity", "device", "area", "label", "floor"],
            "list_kinds": ["entity", "device", "area", "category", "label", "floor"],
            "list_via": "manage_registry or read_batch",
        }

    if request.kind == "category":
        return manage_category(request.operation, payload)
    if request.operation in {"get", "list"}:
        # All of these native registries already have safe read paths. Use a
        # single interface and preserve the separate narrow write contracts.
        keys = {"entity": "entity_id", "device": "id", "area": "area_id", "label": "label_id", "floor": "floor_id"}
        key = keys[request.kind]
        if request.operation == "get":
            input_key = "device_id" if request.kind == "device" else key
            ident = payload.get(input_key)
            if set(payload) != {input_key} or not isinstance(ident, str) or not ident:
                raise HTTPException(422, f"Exact {input_key} required")
            if request.kind == "entity":
                return get_entity_registry(ident)
        else:
            if set(payload) - {"q"} or ("q" in payload and not isinstance(payload["q"], str)):
                raise HTTPException(422, "Only q is supported for registry lists; use response_cursor for pagination")
        rows = (_entity_registry_list_snapshot() if request.kind == "entity" else
                ha_ws_command({"type": f"config/{request.kind}_registry/list"}))
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise HTTPException(502, "Invalid native registry response")
        if request.operation == "get":
            matches = [row for row in rows if row.get(key) == ident]
            if len(matches) != 1:
                raise HTTPException(404 if not matches else 409, "Registry entry missing or ambiguous")
            return _redact_sensitive(matches[0])
        q = payload.get("q", "").casefold()
        return _redact_sensitive([row for row in rows if not q or q in json.dumps(row, ensure_ascii=False).casefold()])
    if request.kind in {"label", "floor"}:
        return _manage_named_registry(request.kind, request.operation, payload)
    if request.operation != "update" or request.kind not in {"entity", "device", "area"}:
        raise HTTPException(422, "Unsupported registry write operation")

    handlers = {
        "entity": (EntityRegistryUpdateRequest, update_entity_registry),
        "device": (DeviceRegistryUpdateRequest, update_device_registry),
        "area": (AreaRegistryUpdateRequest, update_area_registry),
    }
    model, handler = handlers[request.kind]
    return handler(_validate_mcp_dispatch_payload(model, payload))


_NAMED_REGISTRY_LOCK = threading.RLock()


def _manage_named_registry(kind, operation, payload):
    """Native non-destructive create/update, with fresh snapshot and readback."""
    if kind not in {"label", "floor"} or operation not in {"create", "update"}:
        raise HTTPException(422, "Unsupported registry operation")
    key = kind + "_id"
    fields = {"name", "icon"} | ({"color", "description"} if kind == "label" else {"level", "aliases"})
    allowed = fields | ({key} if operation == "update" else set())
    if set(payload) - allowed or not (set(payload) & fields):
        raise HTTPException(422, "Unsupported registry fields")
    ident = payload.get(key)
    if operation == "update" and (not isinstance(ident, str) or not ident):
        raise HTTPException(422, "Exact registry ID required")
    if operation == "create" or "name" in payload:
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 255:
            raise HTTPException(422, "Registry name required")
    for field in ("icon", "color", "description"):
        if field in payload and payload[field] is not None and not isinstance(payload[field], str):
            raise HTTPException(422, "Invalid registry text field")
    if "level" in payload and payload["level"] is not None and type(payload["level"]) is not int:
        raise HTTPException(422, "Floor level must be an integer or null")
    if "aliases" in payload:
        aliases = payload["aliases"]
        if not isinstance(aliases, list) or any(not isinstance(alias, str) or not alias.strip() for alias in aliases):
            raise HTTPException(422, "Floor aliases must be nonempty strings")
        payload = {**payload, "aliases": sorted({alias.strip() for alias in aliases})}
    _validate_mdi_icon(payload.get("icon"))
    prefix = f"config/{kind}_registry/"
    def snapshot():
        rows = ha_ws_command({"type": prefix + "list"})
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get(key), str) for row in rows):
            raise HTTPException(502, "Invalid native registry response")
        if len({row[key] for row in rows}) != len(rows):
            raise HTTPException(502, "Duplicate registry IDs")
        return rows
    with _NAMED_REGISTRY_LOCK:
        before = snapshot()
        if operation == "update" and ident not in {row[key] for row in before}:
            raise HTTPException(404, "Unknown registry ID")
        if "name" in payload and any(row[key] != ident and str(row.get("name", "")).casefold() == payload["name"].casefold() for row in before):
            raise HTTPException(409, "Registry name already exists")
        backup = backup_json(kind + "_registry", ident or "create", before)
        details = {"backup": str(backup.relative_to(BACKUP_ROOT))}
        try:
            result = ha_ws_command({"type": prefix + operation, **payload})
            after = snapshot()
            if operation == "create":
                ident = result.get(key) if isinstance(result, dict) else None
                if not isinstance(ident, str) or ident in {row[key] for row in before}:
                    raise HTTPException(409, "Registry create result lacks new ID")
            matches = [row for row in after if row[key] == ident]
            if len(matches) != 1 or any((sorted(matches[0].get(k) or []) if k == "aliases" else matches[0].get(k)) != v for k, v in payload.items()):
                raise HTTPException(409, "Registry verification mismatch")
            event = audit_event(kind + "_registry_" + operation, ident, "success", details)
            return {kind: matches[0], "verified": True, "audit_event_id": event["event_id"]}
        except Exception as exc:
            audit_event(kind + "_registry_" + operation, ident or "create", "failed", details, error=exc)
            raise


def manage_category(operation, payload):
    scope = payload.get("scope")
    if not isinstance(scope, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", scope):
        raise HTTPException(422, "Valid scope required")
    command = {"type": "config/category_registry/list", "scope": scope}
    before = ha_ws_command(command) or []
    if operation == "list" and set(payload) == {"scope"}:
        return before
    allowed = {"scope", "name", "icon"} | ({"category_id"} if operation == "update" else set())
    if operation not in {"create", "update"} or set(payload) - allowed:
        raise HTTPException(422, "Unsupported category operation or fields")
    _validate_mdi_icon(payload.get("icon"))
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 255:
        raise HTTPException(422, "Category name required")
    ident = payload.get("category_id")
    if operation == "update" and ident not in {x.get("category_id") for x in before}:
        raise HTTPException(404, "Unknown category")
    if any(x.get("name", "").casefold() == name.casefold() and x.get("category_id") != ident for x in before):
        raise HTTPException(409, "Category name already exists")
    backup = backup_json("category_registry", scope, before)
    try:
        result = ha_ws_command({"type": "config/category_registry/" + operation, **payload})
        after = ha_ws_command(command) or []
        matches = [x for x in after if x.get("name") == name and (operation == "create" or x.get("category_id") == ident)]
        if len(matches) != 1 or ("icon" in payload and matches[0].get("icon") != payload["icon"]):
            raise HTTPException(409, "Category verification mismatch")
        event = audit_event("category_registry_" + operation, scope, "success", {"backup": str(backup.relative_to(BACKUP_ROOT)), "category_id": matches[0].get("category_id")})
        return {"category": matches[0], "verified": True, "audit_event_id": event["event_id"]}
    except Exception as exc:
        audit_event("category_registry_" + operation, scope, "failed", {"backup": str(backup.relative_to(BACKUP_ROOT))}, error=exc)
        raise


if __package__:
    from .nodered import NodeRedRequest, manage as manage_nodered
else:
    from nodered import NodeRedRequest, manage as manage_nodered


@app.post("/ha/nodered", dependencies=[Depends(authorize)])
def nodered_action(request: NodeRedRequest):
    result=manage_nodered(request, BACKUP_ROOT, backup_json, audit_event)
    if request.operation!="runtime_logs" or result.get("status")!="not_captured" or instance_settings.get("FORGE_DEPLOYMENT_KIND")!="native":
        return result
    if __package__:
        from . import nodered as nr
        from .supervisor_apps import setup_candidates,discover
    else:
        import nodered as nr
        from supervisor_apps import setup_candidates,discover
    cfg=nr.settings(BACKUP_ROOT)
    raw=nr.native_log_file(CONFIG_ROOT)
    if raw is not None:return nr.native_log_rows(cfg,request,raw,"nodered-ha-config-log")
    # A Supervisor log source must be bound to the same configured Node-RED
    # origin, never silently read logs from a different installed app.
    config_read=lambda:ha_request("GET","/api/config",timeout=10)
    inventory=discover(config_read,ha_ws_command)
    if inventory.get("status")=="inventory_read":
        candidates=setup_candidates([r for r in inventory.get("candidates",[]) if r.get("service")=="nodered"],ha_ws_command)
        matches=[r for r in candidates if r.get("suggested_url") and cfg["url"].rstrip("/")==r["suggested_url"].rstrip("/")]
        if len(matches)==1:
            raw=_ha_supervisor_log_tail(matches[0]["slug"],500)
            return nr.native_log_rows(cfg,request,raw,"nodered-supervisor-app-log")
    return result


# Shared-scan migrations: one reference snapshot per phase, one backup and reload.
# Retain the single-entity API unchanged. Batch plans are deliberately disjoint
# (no chains/swaps), and do not infer entity mappings from names or hardware.
class BatchMigrationPlanRequest(BaseModel):
    model_config = {"extra": "forbid"}
    migrations: list[EntityMigrationPlanRequest] = Field(min_length=1)


class BatchMigrationExecuteRequest(BaseModel):
    model_config = {"extra": "forbid"}
    plan_hash: str
    confirm_write: Literal[True]


# Lookahead also finds sensor.foo in states.sensor.foo.state. Do not replace
# substrings of other entity IDs, or cascade replacements into new IDs.
_BATCH_ENTITY_TOKEN = re.compile(r"(?<![a-z0-9_])(?=([a-z][a-z0-9_]*\.[a-z0-9_]+)(?![a-z0-9_]))")


def _batch_entity_replace(text: str, mapping: dict[str, str]) -> str:
    parts = []
    end = 0
    for match in _BATCH_ENTITY_TOKEN.finditer(text):
        token = match.group(1)
        if token not in mapping:
            continue
        start, stop = match.span(1)
        if start < end:
            raise HTTPException(409, "Overlapping entity references; manual review required")
        parts.extend((text[end:start], mapping[token]))
        end = stop
    if not parts:
        return text
    parts.append(text[end:])
    return "".join(parts)


def _batch_document_replace(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return _batch_entity_replace(value, mapping)
    if isinstance(value, list):
        return [_batch_document_replace(item, mapping) for item in value]
    if isinstance(value, dict):
        if any(isinstance(key, str) and _batch_entity_replace(key, mapping) != key for key in value):
            raise HTTPException(409, "Entity reference in a JSON object key requires manual review")
        return {key: _batch_document_replace(item, mapping) for key, item in value.items()}
    return value


def _batch_migration_mapping(requests: list[EntityMigrationPlanRequest]) -> dict[str, str]:
    mapping = {}
    targets = set()
    for item in requests:
        old, new = item.old_entity_id, item.new_entity_id
        _validate_entity_id_text(old)
        _validate_entity_id_text(new)
        if old == new or old.split('.')[0] != new.split('.')[0]:
            raise HTTPException(422, "Migration must rename an entity within its existing domain")
        if old in mapping or new in targets:
            raise HTTPException(422, "Duplicate migration source or destination")
        mapping[old] = new
        targets.add(new)
    if targets.intersection(mapping):
        raise HTTPException(422, "Migration chains and swaps require separate plans")
    return mapping


def _batch_registry_snapshot() -> dict[str, dict[str, Any]]:
    rows = ha_ws_command({"type": "config/entity_registry/list"})
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("entity_id"), str) for row in rows):
        raise HTTPException(502, "Invalid entity registry snapshot")
    entries = {row["entity_id"]: row for row in rows}
    if len(entries) != len(rows):
        raise HTTPException(502, "Duplicate entity registry entries")
    return entries


def _batch_registry_identity(entry: dict[str, Any] | None) -> tuple | None:
    if not entry:
        return None
    if entry.get("id"):
        return ("id", entry["id"])
    if entry.get("platform") and entry.get("unique_id"):
        return ("unique", entry["platform"], entry["unique_id"], entry.get("config_entry_id"))
    return None


def _batch_same_registry_entry(original, current):
    identity = _batch_registry_identity(original)
    return identity is not None and identity == _batch_registry_identity(current)


def _batch_helper_payload(entry, kind, flow, mapping):
    """Use only the existing safe entity/template selector policy."""
    if not isinstance(flow, dict):
        raise HTTPException(409, "Invalid helper flow")
    # The descriptor recovers current values even without a reference match.
    first = _describe_helper_flow(entry, kind, flow, next(iter(mapping)))
    before = first.get("current_payload", {})
    if flow.get("type") != "form":
        if any(_contains_entity_token(flow, old) for old in mapping):
            raise HTTPException(409, "Reference outside a simple helper form")
        return before, before
    desired = copy.deepcopy(before)
    # Inspect only IDs actually present in current form values, not the list of
    # possible choices exposed by an entity selector.
    candidate_ids = {m.group(1) for m in _BATCH_ENTITY_TOKEN.finditer(json.dumps(before, ensure_ascii=False)) if m.group(1) in mapping}
    for old in sorted(candidate_ids):
        desc = _describe_helper_flow(entry, kind, flow, old)
        if not desc.get("safe"):
            raise HTTPException(409, "Reference in helper field is not safely writable")
        for field in desc["safe_fields"]:
            name = field["name"]
            if field.get("match_type") == "template_string":
                desired[name] = _replace_template_refs(desired[name], old, mapping[old])
            else:
                desired[name] = _replace_exact_ref(desired[name], old, mapping[old])
    return before, desired


def _batch_migration_snapshot(mapping, watch_helpers=()):
    """Scan each registry, YAML file, dashboard and helper flow once per phase."""
    entries = _batch_registry_snapshot()
    blockers = []
    files = {}
    dashboards = {}
    helpers = {}
    watched = {}
    for path in _allowed_yaml_paths():
        if path.stat().st_size > MAX_FILE_SIZE:
            if any(_scan_yaml_literal(path, needle)[0] for needle in mapping):
                blockers.append({"component": "yaml", "target": str(path.relative_to(CONFIG_ROOT)),
                                 "reason": "possible reference exceeds safe write size"})
            continue
        original = path.read_text(encoding="utf-8")
        desired = _batch_entity_replace(original, mapping)
        if original != desired:
            relative = str(path.relative_to(CONFIG_ROOT))
            # Migration retains its existing reference-only access to included
            # YAML, but may not alter a protected/dynamic action or include.
            if len(desired.encode('utf-8')) > MAX_FILE_SIZE:
                blockers.append({"component": "yaml", "target": relative, "reason": "file size limit"})
            try:
                if _yaml_protected_blocks(original) != _yaml_protected_blocks(desired):
                    blockers.append({"component": "yaml", "target": relative, "reason": "protected YAML block would change"})
            except HTTPException:
                blockers.append({"component": "yaml", "target": relative, "reason": "cannot safely parse YAML"})
            files[relative] = (original, desired)
    default_read = False
    for path in _dashboard_paths_for_scan():
        if path == "lovelace" and default_read:
            continue
        try:
            original = _read_dashboard(path)
            if path == "default":
                default_read = True
            desired = _batch_document_replace(original, mapping)
            if desired != original:
                dashboards[path] = (original, desired)
        except Exception as exc:
            if not _default_dashboard_absent(path, exc):
                blockers.append({"component": "dashboard", "target": path, "reason": "unreadable or unsupported reference"})
    watched_keys = set(watch_helpers)
    for entry in _helper_config_entries():
        for kind, supported in (("options", "supports_options"), ("reconfigure", "supports_reconfigure")):
            if not entry.get(supported):
                continue
            key = (entry["entry_id"], kind)
            flow_id = None
            try:
                flow = _init_helper_flow(entry, kind)
                flow_id = flow.get("flow_id") if isinstance(flow, dict) else None
                before, after = _batch_helper_payload(entry, kind, flow, mapping)
                if key in watched_keys:
                    watched[key] = config_hash(before)
                if before != after:
                    helpers[key] = (entry, before, after)
            except Exception:
                blockers.append({"component": "helper", "target": entry["entry_id"], "kind": kind,
                                 "reason": "unreadable or unsupported helper reference"})
            finally:
                _abort_flow(kind, flow_id)
    return {"registry": entries, "yaml": files, "dashboards": dashboards, "helpers": helpers,
            "watched": watched, "blockers": blockers}


def _batch_migration_manifest(snapshot, mapping):
    entries = snapshot["registry"]
    return {
        "registry": {old: [config_hash(entries.get(old)), config_hash(entries.get(new))] for old, new in mapping.items()},
        "yaml": {path: [text_hash(before), text_hash(after)] for path, (before, after) in snapshot["yaml"].items()},
        "dashboards": {path: [config_hash(before), config_hash(after)] for path, (before, after) in snapshot["dashboards"].items()},
        "helpers": {entry_id + ":" + kind: [config_hash(before), config_hash(after)]
                    for (entry_id, kind), (_, before, after) in snapshot["helpers"].items()},
    }


def _batch_migration_blockers(snapshot, mapping):
    blockers = list(snapshot["blockers"])
    for old, new in mapping.items():
        if not _batch_registry_identity(snapshot["registry"].get(old)):
            blockers.append({"component": "registry", "target": old, "reason": "source missing or identity unavailable"})
        if new in snapshot["registry"]:
            blockers.append({"component": "registry", "target": new, "reason": "destination already exists"})
    return blockers


def _batch_migration_summary(snapshot):
    return {"yaml_files": len(snapshot["yaml"]), "dashboards": len(snapshot["dashboards"]), "helper_flows": len(snapshot["helpers"])}


def plan_batch_migration(request: BatchMigrationPlanRequest):
    mapping = _batch_migration_mapping(request.migrations)
    with MIGRATION_LOCK, YAML_WRITE_LOCK, _DASHBOARD_MUTATION_LOCK:
        snapshot = _batch_migration_snapshot(mapping)
        blockers = _batch_migration_blockers(snapshot, mapping)
        manifest = _batch_migration_manifest(snapshot, mapping)
        plan = {"kind": "batch_v1", "migrations": [item.model_dump() for item in request.migrations],
                "snapshot_hash": config_hash(manifest), "executable": not blockers, "blockers": blockers}
        plan_hash = _save_migration_plan(plan)
        summary = _batch_migration_summary(snapshot)
        audit = audit_event("entity_migration_batch_plan", plan_hash, "success", {"count": len(mapping), **summary, "blockers": blockers})
    return {"plan_hash": plan_hash, "count": len(mapping), "executable": not blockers, **summary,
            "blocker_count": len(blockers), "blockers": blockers[:20], "audit_event_id": audit["event_id"],
            "scope": "registry, allowed YAML, dashboards, supported helper flows; integration-specific references require separate review"}


def _batch_apply_helper(entry, kind, mapping, before, after):
    flow_id = None
    try:
        flow = _init_helper_flow(entry, kind)
        flow_id = flow.get("flow_id") if isinstance(flow, dict) else None
        current, desired = _batch_helper_payload(entry, kind, flow, mapping)
        if current == after and flow.get("type") == "form":
            return
        if current != before or desired != after or flow.get("type") != "form" or not flow_id:
            raise RuntimeError("Helper flow changed or is no longer safely writable")
        result = ha_request("POST", _flow_paths(kind, flow_id), after)
        if not isinstance(result, dict) or result.get("type") != "create_entry":
            raise RuntimeError("Helper flow did not finish in one reviewed step")
    finally:
        _abort_flow(kind, flow_id)


def _batch_rename_checked(old, new, original):
    if isinstance(original,dict) and original.get("entity_entry",original).get("platform")=="ha_mcp_forge":raise HTTPException(403,"HA MCP Forge settings are local administrator only")
    if not _batch_same_registry_entry(original, _try_get_registry_entry(old)) or _try_get_registry_entry(new) is not None:
        raise RuntimeError("Registry identity or destination changed")
    ha_ws_command({"type": "config/entity_registry/update", "entity_id": old, "new_entity_id": new})


def _batch_migration_restore(snapshot, mapping, attempted):
    """Restore only known intended states. Never overwrite an external edit."""
    failures = []
    restored = 0

    def restore(component, target, fn):
        nonlocal restored
        try:
            fn()
            restored += 1
        except Exception:
            failures.append({"component": component, "target": target, "status": "unconfirmed"})

    def registry(old, new):
        original = snapshot["registry"][old]
        old_entry, new_entry = _try_get_registry_entry(old), _try_get_registry_entry(new)
        if _batch_same_registry_entry(original, old_entry) and new_entry is None:
            return
        if old_entry is not None or not _batch_same_registry_entry(original, new_entry):
            raise RuntimeError("Registry rollback identity conflict")
        _batch_rename_checked(new, old, original)
        if not _batch_same_registry_entry(original, _try_get_registry_entry(old)) or _try_get_registry_entry(new) is not None:
            raise RuntimeError("Registry rollback unconfirmed")

    for old in reversed(attempted["registry"]):
        restore("registry", old, lambda old=old: registry(old, mapping[old]))
    reverse = {new: old for old, new in mapping.items()}
    for key in reversed(attempted["helpers"]):
        entry, before, after = snapshot["helpers"][key]
        def helper():
            _batch_apply_helper(entry, key[1], reverse, after, before)
            flow = _init_helper_flow(entry, key[1])
            try:
                actual, _ = _batch_helper_payload(entry, key[1], flow, reverse)
                if actual != before:
                    raise RuntimeError("Helper rollback unconfirmed")
            finally:
                _abort_flow(key[1], flow.get("flow_id"))
        restore("helper", key[0] + ":" + key[1], helper)
    for path in reversed(attempted["dashboards"]):
        before, after = snapshot["dashboards"][path]
        def dashboard():
            actual = _read_dashboard(path)
            if actual == before:
                return
            if actual != after:
                raise RuntimeError("Dashboard rollback conflict")
            _save_dashboard(path, before)
            if _read_dashboard(path) != before:
                raise RuntimeError("Dashboard rollback unconfirmed")
        restore("dashboard", path, dashboard)
    for path in reversed(attempted["yaml"]):
        before, after = snapshot["yaml"][path]
        def yaml_file():
            file = safe_path(path)
            actual = file.read_text(encoding="utf-8")
            if actual != before:
                _atomic_yaml_replace(file, after, before)
            if file.read_text(encoding="utf-8") != before:
                raise RuntimeError("YAML rollback unconfirmed")
        restore("yaml", path, yaml_file)
    if any(attempted.values()) and not failures:
        def reload():
            if check_config().get("result") != "valid":
                raise RuntimeError("Restored configuration not valid")
            ha_request("POST", "/api/services/homeassistant/reload_all", {})
        restore("reload", "homeassistant", reload)
    return {"status": "unconfirmed" if failures else "completed", "restored": restored,
            "failure_count": len(failures), "failures": failures}


def execute_batch_migration(request: BatchMigrationExecuteRequest):
    with MIGRATION_LOCK, YAML_WRITE_LOCK, _DASHBOARD_MUTATION_LOCK:
        plan = _load_migration_plan(request.plan_hash)
        if plan.get("kind") != "batch_v1" or config_hash(plan) != request.plan_hash:
            raise HTTPException(409, "Invalid batch migration plan")
        if not plan.get("executable"):
            raise HTTPException(409, "Batch migration plan has blockers")
        mapping = _batch_migration_mapping([EntityMigrationPlanRequest.model_validate(item) for item in plan["migrations"]])
        snapshot = _batch_migration_snapshot(mapping)
        if _batch_migration_blockers(snapshot, mapping) or config_hash(_batch_migration_manifest(snapshot, mapping)) != plan["snapshot_hash"]:
            raise HTTPException(409, "Batch migration plan is stale; create a new plan before writing")
        backup = backup_json("migration_batches", request.plan_hash, {
            "migrations": plan["migrations"], "registry": {old: snapshot["registry"][old] for old in mapping},
            "yaml": {path: before for path, (before, _) in snapshot["yaml"].items()},
            "dashboards": {path: before for path, (before, _) in snapshot["dashboards"].items()},
            "helpers": [{"entry": entry, "kind": key[1], "before": before} for key, (entry, before, _) in snapshot["helpers"].items()],
        })
        os.chmod(backup, 0o600)
        backup_ref = str(backup.relative_to(BACKUP_ROOT))
        attempted = {"yaml": [], "dashboards": [], "registry": [], "helpers": []}
        phase = "yaml"
        try:
            for path, (before, after) in snapshot["yaml"].items():
                attempted["yaml"].append(path)
                _atomic_yaml_replace(safe_path(path), before, after)
            phase = "dashboards"
            for path, (before, after) in snapshot["dashboards"].items():
                if _read_dashboard(path) != before:
                    raise RuntimeError("Dashboard changed after plan verification")
                attempted["dashboards"].append(path)
                _save_dashboard(path, after)
                if _read_dashboard(path) != after:
                    raise RuntimeError("Dashboard write not confirmed")
            phase = "registry"
            for old, new in mapping.items():
                attempted["registry"].append(old)
                _batch_rename_checked(old, new, snapshot["registry"][old])
            phase = "helpers"
            for key, (entry, before, after) in snapshot["helpers"].items():
                attempted["helpers"].append(key)
                _batch_apply_helper(entry, key[1], mapping, before, after)
            phase = "validation_reload"
            if check_config().get("result") != "valid":
                raise RuntimeError("Home Assistant configuration invalid")
            ha_request("POST", "/api/services/homeassistant/reload_all", {})
            phase = "verification"
            final = _batch_migration_snapshot(mapping, watch_helpers=snapshot["helpers"])
            if any(final[key] for key in ("blockers", "yaml", "dashboards", "helpers")):
                raise RuntimeError("Remaining references or incomplete reference inspection")
            if any(old in final["registry"] or not _batch_same_registry_entry(snapshot["registry"][old], final["registry"].get(new))
                   for old, new in mapping.items()):
                raise RuntimeError("Registry verification failed")
            if any(safe_path(path).read_text(encoding="utf-8") != after for path, (_, after) in snapshot["yaml"].items()):
                raise RuntimeError("YAML verification failed")
            if any(_read_dashboard(path) != after for path, (_, after) in snapshot["dashboards"].items()):
                raise RuntimeError("Dashboard verification failed")
            if any(final["watched"].get(key) != config_hash(after) for key, (_, _, after) in snapshot["helpers"].items()):
                raise RuntimeError("Helper verification failed")
        except Exception as exc:
            rollback = _batch_migration_restore(snapshot, mapping, attempted)
            audit = audit_event("entity_migration_batch_execute", request.plan_hash, "failed",
                                {"phase": phase, "backup": backup_ref, "attempted": {k: len(v) for k, v in attempted.items()}, "rollback": rollback})
            # Keep detailed rollback failures in the local audit, not a huge MCP replay.
            raise HTTPException(502, {"message": "Batch migration failed; inspect rollback before retrying", "phase": phase,
                                      "backup": backup_ref, "rollback": {**rollback, "failures": rollback["failures"][:20]},
                                      "audit_event_id": audit["event_id"]}) from exc
        summary = _batch_migration_summary(snapshot)
        audit = audit_event("entity_migration_batch_execute", request.plan_hash, "success",
                            {"count": len(mapping), **summary, "backup": backup_ref, "migrations": plan["migrations"]})
        return {"status": "success", "count": len(mapping), "plan_hash": request.plan_hash, **summary,
                "backup": backup_ref, "config_checks": 1, "reloads": 1, "verified": True, "audit_event_id": audit["event_id"]}


class MCPMigrationRequest(BaseModel):
    operation: Literal["capabilities", "plan", "execute", "batch_plan", "batch_execute"]
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def normalize(cls, value):
        return _normalize_mcp_dispatch(value, {"operation", "payload"})


@app.post("/ha/manage-migration", dependencies=[Depends(authorize)])
def manage_mcp_migration(request: MCPMigrationRequest):
    if request.operation == "capabilities":
        if request.payload:
            raise HTTPException(422, "Unexpected payload")
        return {
            "operations": ["capabilities", "plan", "execute", "batch_plan", "batch_execute"],
            "batch_plan_fields": ["migrations"],
            "batch_execute_fields": ["plan_hash", "confirm_write"],
            "plan_fields": ["old_entity_id", "new_entity_id"],
            "execute_fields": ["plan_hash"],
        }

    if request.operation == "batch_plan":
        return plan_batch_migration(_validate_mcp_dispatch_payload(BatchMigrationPlanRequest, request.payload))
    if request.operation == "batch_execute":
        return execute_batch_migration(_validate_mcp_dispatch_payload(BatchMigrationExecuteRequest, request.payload))
    if request.operation == "plan":
        return plan_entity_migration(
            _validate_mcp_dispatch_payload(
                EntityMigrationPlanRequest, request.payload
            )
        )

    return execute_entity_migration(
        _validate_mcp_dispatch_payload(
            EntityMigrationExecuteRequest, request.payload
        )
    )


# Ordered general writes. Each child goes through its original authenticated
# REST handler. The outer MCP operation ID reserves the entire package; no
# automatic retry of any possibly committed child is permitted.
class WriteBatchItem(BaseModel):
    model_config = {"extra": "forbid"}
    action: Literal["nodered", "registry", "config_flow", "helper", "system_config", "repairs",
                    "integration", "service", "dashboard_patch", "dashboard_manage", "helper_references",
                    "entity_migration", "file_patch"]
    payload: dict[str, Any]


class WriteBatchRequest(BaseModel):
    model_config = {"extra": "forbid"}
    confirm_write: Literal[True]
    requests: list[WriteBatchItem] = Field(min_length=1)


_WRITE_BATCH_LOCK = threading.Lock()


def _batch_write_preview(results):
    # Keep the initial write response compact; the complete report remains
    # accessible via a paginated, read-only audit request.
    preview = []
    size = 0
    for item in results:
        length = _batch_json_bytes(item) + 1
        if size + length > 12000:
            break
        preview.append(item)
        size += length
    return preview


def _validate_static_write_policy(action, validated, *, check_yaml_content=True):
    """Pure checks only; never invoke HA or a write handler. Return coverage."""
    if action == "service":
        domain, service = _validate_service_policy(validated)
        if (domain, service) == ("update", "install"):
            return "explicit_firmware_target_shape; runtime_device_and_version_check_required"
        return "service_policy"
    if action == "file_patch":
        file = safe_path(validated.path)
        if file.relative_to(CONFIG_ROOT).as_posix() not in _writable_yaml_policy():
            raise HTTPException(403, "System YAML must be edited locally; additional automation YAML requires local policy")
        if check_yaml_content:
            with YAML_WRITE_LOCK:
                _prepare_yaml_patch(validated)
            return "yaml_path_and_current_content_policy"
        # Ordered batches may intentionally edit the same file more than once.
        # Each child validates its then-current content at dispatch.
        return "protected_yaml_path_policy"
    if action == "system_config" and validated.component == "recorder":
        if validated.operation == "native_prepend":
            _validate_native_prepend_envelope(validated.payload)
            return "native_prepend_confirmation_and_window; runtime_plan_verification_required"
        if validated.operation == "native_prepend_rollback":
            _validate_native_rollback_envelope(validated.payload)
            return "native_rollback_confirmation_and_target; persisted_plan_verification_required"
    if action in {"helper", "config_flow"} and validated.operation == "delete":
        # A critical approval is not a substitute for a valid deletion
        # envelope. Reject missing/contradictory intent before notifying HA.
        # Preserve the existing top-level or legacy nested payload form.
        def deletion_field(key):
            value = getattr(validated, key, None)
            supplied = key in validated.model_fields_set
            if key in validated.payload:
                nested = validated.payload[key]
                if supplied and value != nested:
                    raise HTTPException(422, f"Conflicting {key} in payload and request")
                return value if supplied else nested
            return value
        if deletion_field("confirm_delete") is not True:
            raise HTTPException(403, "Deletion requires confirm_delete=true")
        identity = deletion_field("item_id")
        revision = deletion_field("expected_hash")
        if not isinstance(identity, str) or not identity or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
            raise HTTPException(422, "Deletion requires an exact item_id and expected_hash")
        if action == "helper":
            if validated.helper_type not in {"native", "native_helper"}:
                raise HTTPException(422, "Use config-flow deletion for config-entry helpers")
            if deletion_field("domain") not in NATIVE_HELPER_DOMAINS:
                raise HTTPException(422, "Unsupported native helper deletion domain")
        elif not isinstance(deletion_field("integration_domain"), str) or not deletion_field("integration_domain"):
            raise HTTPException(422, "Config entry deletion requires integration_domain")
        return "confirmed_exact_deletion_envelope"
    if action == "helper" and validated.operation in {"create", "patch"} and validated.helper_type in {"native", "native_helper"}:
        for key in ("domain", "changes"):
            value = getattr(validated, key)
            if value is not None and key in validated.payload and validated.payload[key] != value:
                raise HTTPException(422, f"Conflicting {key} in payload and request")
        domain = validated.domain or validated.payload.get("domain")
        changes = validated.changes if validated.changes is not None else validated.payload.get("changes")
        if not isinstance(domain, str) or not domain or not isinstance(changes, dict) or not changes:
            raise HTTPException(422, "Native helper domain and changes required")
        _validate_native_helper_fields(domain, changes)
        _validate_native_known_values(domain, changes)
        return "native_known_field_policy"
    if action=="integration" and validated.domain in native_management.DOMAINS:
        if validated.command not in native_management.DOMAINS[validated.domain] or not validated.command.endswith("_apply") or not validated.confirm_write or not isinstance(validated.payload.get("plan_hash"),str) or not re.fullmatch(r"[a-f0-9]{64}",validated.payload["plan_hash"]):
            raise HTTPException(422,"Exact native management plan and confirmation required")
        return "native_management_plan_required"
    if action=="integration" and validated.domain=="forge_config_history":
        if validated.command!="@config_restore_apply" or not validated.confirm_write or not isinstance(validated.payload.get("plan_hash"),str) or not re.fullmatch(r"[a-f0-9]{64}",validated.payload["plan_hash"]):
            raise HTTPException(422,"Exact configuration restore plan required")
        return "config_restore_plan_required"
    if action=="integration" and validated.domain=="forge_files":
        if validated.command!="@asset_apply" or not validated.confirm_write or not isinstance(validated.payload.get("plan_hash"),str) or not re.fullmatch(r"[a-f0-9]{64}",validated.payload["plan_hash"]):
            raise HTTPException(422,"Exact asset plan required")
        return "asset_plan_required"
    if action=="integration" and validated.domain=="forge_knowledge":
        if validated.command!="@knowledge_apply" or not validated.confirm_write or not isinstance(validated.payload.get("plan_hash"),str) or not re.fullmatch(r"[a-f0-9]{64}",validated.payload["plan_hash"]):
            raise HTTPException(422,"Exact knowledge plan required")
        return "knowledge_plan_required"
    if action=="integration" and validated.domain=="forge_workflows":
        if validated.command!="@workflow_apply" or not validated.confirm_write or not isinstance(validated.payload.get("plan_hash"),str) or not re.fullmatch(r"[a-f0-9]{64}",validated.payload["plan_hash"]):
            raise HTTPException(422,"Exact saved workflow plan required")
        return "saved_workflow_plan_required"
    if action == "integration" and validated.domain == "forge_journal":
        if validated.command!="@review" or not validated.confirm_write or set(validated.payload)!={"journal_id","audit_event_id","plan_hash"}:
            raise HTTPException(422,"Exact verified journal review plan required")
        return "journal_review_verified_plan"
    if action == "integration" and validated.domain in {"matter_hub", "external_services"}:
        raise HTTPException(403, "External service adapter is read-only; use integration reads")
    if action == "integration" and validated.command in {"@critical_prepare", "@critical_execute"}:
        _critical_static(validated.domain, validated.command, validated.payload, validated.confirm_write)
        return "critical_plan_payload_policy_only"
    if action == "write_batch":
        _validate_batch_policy(validated)
        return "child_schemas_and_service_policy"
    return None


def _independent_batch_config_delete(item):
    return (item.action=="integration" and item.payload.get("domain") in native_management.CONFIG_DOMAINS
            and item.payload.get("command")=="@config_apply" and (item.payload.get("payload") or {}).get("action")=="delete")


def _validate_batch_policy(request: WriteBatchRequest):
    if __package__:
        from .mcp_bridge import _action_route_model
    else:
        from mcp_bridge import _action_route_model
    from pydantic import TypeAdapter, ValidationError
    # Validate all child schemas and known static policies before dispatch.
    config_delete_domains=set()
    recorder_targets=set()
    for index, item in enumerate(request.requests):
        if set(item.payload).intersection({"target_server", "operation_id", "dry_run"}):
            raise HTTPException(422, {"index": index, "message": "Child target, operation ID or dry_run is not permitted"})
        model = _action_route_model(app, MCP_ACTIONS[item.action])
        if model is None:
            raise HTTPException(422, {"index": index, "message": "No validated schema for child action"})
        try:
            validated = TypeAdapter(model).validate_python(item.payload)
        except ValidationError as exc:
            raise HTTPException(422, {"index": index, "message": "Invalid child payload",
                                      "fields": [{"field": ".".join(map(str, e["loc"])), "type": e["type"]} for e in exc.errors()[:10]]}) from exc
        if _independent_batch_config_delete(item):
            # Each exact native delete binds the full file revision. Multiple
            # deletions in the same file need a composite plan; never approve
            # a batch that would necessarily stale its second child.
            if validated.domain in config_delete_domains:
                raise HTTPException(409,{"index":index,"message":"Multiple deletes from one configuration file require a composite plan"})
            config_delete_domains.add(validated.domain)
        elif (item.action == "integration" and (validated.domain in {"forge_journal","forge_workflows","forge_files","forge_config_history"} or validated.domain in native_management.DOMAINS or validated.command in {"@critical_prepare", "@critical_execute"})) or (item.action == "nodered" and validated.operation in {"module_install", "module_upgrade", "module_remove", "context_persistent"}):
            raise HTTPException(403, {"index": index, "message": "Critical actions require individual confirmation; no batch execution"})
        try:
            _validate_static_write_policy(item.action, validated, check_yaml_content=False)
            if item.action=="system_config" and validated.component=="recorder" and validated.operation=="native_prepend":
                target=validated.payload["migration"]["target"]
                if target in recorder_targets:raise HTTPException(409,"Recorder batch must use distinct target statistics")
                recorder_targets.add(target)
        except HTTPException as exc:
            raise HTTPException(exc.status_code, {"index": index, "message": exc.detail}) from exc


@app.post("/ha/write-batch", dependencies=[Depends(authorize)])
async def write_batch(request: WriteBatchRequest, http_request: Request):
    if __package__:
        from .mcp_bridge import _action_route_model
    else:
        from mcp_bridge import _action_route_model
    if __package__:
        from .mcp_verify import verify_service_write
    else:
        from mcp_verify import verify_service_write
    from pydantic import TypeAdapter, ValidationError
    from starlette.concurrency import run_in_threadpool

    _validate_batch_policy(request)
    if any(_independent_batch_config_delete(item) for item in request.requests):
        # The public MCP bridge already claimed the exact combined approval;
        # direct REST or an inactive policy cannot dispatch these plans.
        if not http_request.scope.get("ha_gpt_internal_mcp") or not http_request.scope.get("ha_gpt_batch_recovery_id") or not getattr(app.state,"critical_policy",None):
            raise HTTPException(403,"Native deletion batch requires exact combined MCP authorization")
    if not _WRITE_BATCH_LOCK.acquire(blocking=False):
        raise HTTPException(409, "Another write batch is in progress")
    results = []
    failed = None
    batch_hash = config_hash(request.model_dump())
    headers = {"Authorization": f"Bearer {API_KEY}"}
    try:
        # The bridge sets this only in the trusted internal ASGI scope.
        # Never accept a caller-supplied header as an operation identity.
        recovery_id = http_request.scope.get("ha_gpt_batch_recovery_id")
        start = await run_in_threadpool(audit_event, "write_batch", batch_hash, "started",
            {"count": len(request.requests), "recovery_id": recovery_id}, durable=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ha-gpt-internal", timeout=120.0) as client:
            for index, item in enumerate(request.requests):
                record = {"index": index, "action": item.action}
                # Intent must reach disk before dispatch. A missing completion
                # is deliberately ambiguous, never permission to replay.
                progress = {"start_event_id": start["event_id"], "recovery_id": recovery_id,
                            "index": index, "action": item.action}
                await run_in_threadpool(audit_event, "write_batch_child", batch_hash, "dispatching", progress, durable=True)
                try:
                    response = await client.post(MCP_ACTIONS[item.action], json=item.payload, headers=headers)
                    data = response.json()
                    record["http_status"] = response.status_code
                    if response.status_code >= 400:
                        record["status"] = "outcome_unknown" if response.status_code >= 500 else "rejected_or_partial"
                        failed = (index, response.status_code, record["status"])
                    elif isinstance(data, dict) and (data.get("status") in ("failed", "error", "partial", "outcome_unknown") or data.get("verified") is False):
                        record["status"] = "outcome_unknown" if data.get("status")=="outcome_unknown" or data.get("outcome_unknown") is True else "not_confirmed"
                        failed = (index, 502, record["status"])
                    else:
                        verification = await verify_service_write(app, item.action, item.payload, headers)
                        status = verification.get("status")
                        if status == "not_supported" and isinstance(data, dict) and data.get("verified") is True:
                            status = "confirmed"
                        record["verification"] = status
                        if status in {"not_confirmed", "unavailable"}:
                            record["status"] = "not_confirmed"
                            failed = (index, 502, record["status"])
                        else:
                            record["status"] = "confirmed" if status == "confirmed" else "accepted_unverified"
                    if isinstance(data, dict):
                        detail = data.get("detail")
                        if failed is not None:
                            message = detail.get("message", detail.get("code")) if isinstance(detail, dict) else detail
                            if isinstance(message, str):
                                record["error"] = "[withheld: potentially sensitive]" if _SENSITIVE_TEXT_RE.search(message) else _redact_known_secrets(message[:480])
                        for key in ("audit_event_id", "backup", "plan_hash", "rev", "item_id", "entity_id"):
                            value = data.get(key, detail.get(key) if isinstance(detail, dict) else None)
                            if isinstance(value, str) and len(value) <= 512:
                                record[key] = _redact_known_secrets(value)
                except Exception:
                    record["status"] = "outcome_unknown"
                    failed = (index, 502, record["status"])
                await run_in_threadpool(audit_event, "write_batch_child", batch_hash, record["status"],
                                         {**progress, "result": record}, durable=True)
                results.append(record)
                if failed is not None:
                    break
        confirmed = sum(item["status"] == "confirmed" for item in results)
        accepted = sum(item["status"] in {"confirmed", "accepted_unverified"} for item in results)
        audit = await run_in_threadpool(audit_event, "write_batch", batch_hash, "partial" if failed else "success",
                            {"start_event_id": start["event_id"], "recovery_id": recovery_id, "count": len(request.requests), "results": results,
                             "not_attempted": len(request.requests) - len(results)}, durable=True)
        preview = _batch_write_preview(results)
        report = {"status": "partial" if failed else "success", "count": len(request.requests),
                  "accepted": accepted, "confirmed": confirmed, "attempted": len(results),
                  "not_attempted": len(request.requests) - len(results), "verified": confirmed == len(request.requests),
                  "results": preview, "results_omitted": len(results) - len(preview), "audit_event_id": audit["event_id"]}
        if report["results_omitted"]:
            report["full_results_request"] = {"type": "audit", "event_id": audit["event_id"], "summary_only": False}
        if failed:
            report["failed_index"], report["failed_http_status"], report["failure"] = failed
            # No blanket rollback of arbitrary HA services: the original handler
            # is authoritative. A failed child may itself have partially changed
            # state; inspect before resuming the unattempted suffix.
            raise HTTPException(502 if failed[1] >= 500 else 409, report)
        return report
    finally:
        _WRITE_BATCH_LOCK.release()


MCP_ACTIONS = {
    "write_batch": "/ha/write-batch",
    "nodered": "/ha/nodered",
    "registry": "/ha/manage-registry",
    "config_flow": "/ha/config-flow",
    "helper": "/ha/helper-config",
    "system_config": "/ha/system-config",
    "repairs": "/ha/repairs",
    "integration": "/ha/integrations/action",
    "service": "/ha/service",
    "dashboard_patch": "/ha/dashboard/patch",
    "dashboard_manage": "/ha/dashboard/manage",
    "helper_references": "/ha/helper-references",
    "entity_migration": "/ha/manage-migration",
    "file_patch": "/config/patch",
    "read_batch": "/ha/read-batch",
    "health": "/health/deep",
    "z2m_logs": "/ha/zigbee2mqtt/logs",
    "image_read": "/ha/images",
    "assist_audio": "/ha/assist-audio",
}


# MCP transport reuses the authenticated internal API handlers.
if __package__:
    from .oauth_bridge import register_oauth
else:
    from oauth_bridge import register_oauth
if __package__:
    from .mcp_bridge import register_mcp
else:
    from mcp_bridge import register_mcp
_public_prefix=instance_settings.get("MCP_PUBLIC_PREFIX","")
_mcp_authorize = register_oauth(app, API_KEY, authorize, BACKUP_ROOT,public_prefix=_public_prefix)
register_mcp(app, _mcp_authorize, MCP_ACTIONS, API_KEY, static_policy=_validate_static_write_policy,public_prefix=_public_prefix)



def activate_critical_policy():
    """Only call after a trusted local administrator channel is available.
    No unconfigured legacy installation loses its existing supported writes.
    """
    if __package__:
        from .risk_policy import RiskPolicy
    else:
        from risk_policy import RiskPolicy
    app.state.critical_policy=RiskPolicy(BACKUP_ROOT)
    if __package__:
        from . import render_profiles
    else:import render_profiles
    app.state.critical_policy.render_profile_policy=lambda changes:render_profiles.approvals_mode(BACKUP_ROOT.parent,changes)
    return app.state.critical_policy

def admin_risk_snapshot():
    return app.state.critical_policy.snapshot()

def admin_risk_archive(before,limit):
    return app.state.critical_policy.archive(before,limit)
app.state.admin_risk_archive=admin_risk_archive
app.state.admin_risk_archive_search_targets=lambda: app.state.critical_policy.archive_search_targets()
app.state.admin_risk_archive_page=lambda offset,limit,query,outcome,client,days,match_labels=None,match_clients=None,match_targets=None,search_limited=False: app.state.critical_policy.archive_page(offset,limit,query,outcome,client,days,match_labels,match_clients,match_targets,search_limited)
def admin_risk_archive_detail(ident):
    item=app.state.critical_policy.archive_detail(ident)
    changes=item.get("changes",[])
    # A later read can confirm the target state, but it does not prove which
    # request caused it. Keep the durable historical outcome unchanged.
    if item.get("outcome") in {"accepted","not_confirmed","outcome_unknown"} and len(changes)==1:
        c=changes[0]
        if c.get("kind")=="supervisor_app_update" and isinstance(c.get("app_slug"),str) and isinstance(c.get("version"),str):
            try:
                value=_integration_execute("supervisor_apps","@app_info",{"slug":c["app_slug"]},require_read=True)["result"]["app"]
                if value.get("slug")==c["app_slug"] and value.get("version")==c["version"]:
                    item["postcondition"]={"status":"target_verified","name":value.get("name"),"version":value.get("version"),"state":value.get("state"),"causality_verified":False}
            except Exception:pass
    return item
app.state.admin_risk_archive_detail=admin_risk_archive_detail
app.state.admin_risk_count=lambda: app.state.critical_policy.pending_count() if getattr(app.state,"critical_policy",None) else 0


def admin_risk_set(group,mode):
    if group not in {"restart","host_restart","service_restart","updates","installations","destructive","security"} or mode not in {"allow","confirm","block"}:
        raise ValueError("Invalid policy")
    audit_event("critical_policy",group,"intent",{"mode":mode},durable=True)
    result=app.state.critical_policy.update(group,mode)
    audit_event("critical_policy",group,"updated",{"mode":mode},durable=True)
    return result

def admin_restart_after_update(enabled):
    if type(enabled) is not bool:raise ValueError("Boolean required")
    audit_event("critical_policy","restart_after_update","intent",{"enabled":enabled},durable=True)
    result=app.state.critical_policy.set_restart_after_update(enabled)
    audit_event("critical_policy","restart_after_update","updated",{"enabled":enabled},durable=True)
    return result

def admin_client_profile(client,label,read_only,entities=None):
    if __package__:
        from .oauth_admin import set_oauth_client_profile
    else:
        from oauth_admin import set_oauth_client_profile
    if not isinstance(client,str) or not re.fullmatch(r"[a-f0-9]{20}",client) or type(read_only) is not bool:raise ValueError("Invalid client profile")
    audit_event("oauth_client_profile",client,"intent",{"read_only":read_only},durable=True)
    result=set_oauth_client_profile(BACKUP_ROOT,client,label,read_only,entities)
    audit_event("oauth_client_profile",client,"updated",result,durable=True)
    return result

def admin_risk_import(expected,profile):
    if not isinstance(profile,dict) or set(profile)!={"format","version","groups"} or profile["format"]!="ha-mcp-forge-policy" or type(profile["version"]) is not int or profile["version"] not in (1,2,3):
        raise ValueError("Unsupported Forge permission profile")
    groups=profile["groups"]
    if isinstance(groups,dict) and profile["version"]==1 and set(groups)=={"restart","updates","destructive"}:
        groups={**groups,"host_restart":groups["restart"],"service_restart":groups["restart"],"security":groups["destructive"]}
    if isinstance(groups,dict) and profile["version"] in (1,2) and set(groups)=={"restart","host_restart","service_restart","updates","destructive","security"}:
        groups={**groups,"installations":"block" if groups["updates"]=="block" else "confirm"}
    if not isinstance(groups,dict) or set(groups)!={"restart","host_restart","service_restart","updates","installations","destructive","security"} or any(not isinstance(m,str) or m not in {"allow","confirm","block"} for m in groups.values()):raise ValueError("Invalid permission profile")
    audit_event("critical_policy","permission_profile","intent",{"groups":groups},durable=True)
    result=app.state.critical_policy.replace_groups(expected,groups)
    audit_event("critical_policy","permission_profile","updated",{"groups":groups},durable=True)
    return result

def admin_risk_decide(plan_id,approve):
    if not isinstance(plan_id,str) or not re.fullmatch(r"[a-f0-9]{64}",plan_id) or type(approve) is not bool:
        raise ValueError("Invalid approval")
    audit_event("critical_approval","MCP operation","intent",{"approve":approve,"plan_reference":plan_id[:16]},durable=True)
    result=app.state.critical_policy.decide(plan_id,approve)
    audit_event("critical_approval","MCP operation","approved" if approve else "denied",{"plan_reference":plan_id[:16]},durable=True)
    return result

app.state.activate_critical_policy=activate_critical_policy
app.state.admin_risk_snapshot=admin_risk_snapshot
app.state.admin_risk_set=admin_risk_set
app.state.admin_restart_after_update=admin_restart_after_update
app.state.admin_risk_import=admin_risk_import
app.state.admin_client_profile=admin_client_profile
app.state.admin_risk_decide=admin_risk_decide


def close_native_runtime():
    """Called only after the native host drains its admitted requests."""
    _INTEGRATION_WARMUP_STOP.set()
    if _INTEGRATION_WARMUP_THREAD and _INTEGRATION_WARMUP_THREAD.is_alive():
        _INTEGRATION_WARMUP_THREAD.join(timeout=10)
        if _INTEGRATION_WARMUP_THREAD.is_alive():
            raise RuntimeError("Forge source warmup still active")
    slots=[]
    try:
        for _ in range(HA_WS_POOL_SIZE):
            slots.append(_HA_WS_POOL.get_nowait())
        for slot in slots:slot.close()
        _HA_HTTP_CLIENT.close()
    except queue.Empty:
        raise RuntimeError("Forge WebSocket pool is still active") from None
    finally:
        for slot in slots:_HA_WS_POOL.put(slot)

if instance_settings.get("FORGE_DEPLOYMENT_KIND")=="docker":
    if __package__:
        from .admin_control import install_docker_admin
    else:
        from admin_control import install_docker_admin
    install_docker_admin(app,CONFIG_ROOT,BACKUP_ROOT,instance_settings)


def admin_activity_audit(ref):
    if not isinstance(ref,str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}",ref):
        raise ValueError("Invalid audit reference")
    event=_read_audit_event(ref)
    if not isinstance(event,dict):raise ValueError("Audit record unavailable")
    result={k:_redact_known_secrets(event[k])[:256] for k in ("event_id","timestamp","action","target","status","journal_id") if isinstance(event.get(k),str)}
    # This route is reachable exclusively through local, authenticated HA-admin
    # management; reuse the persisted audit (never live request/response data).
    # Redact again in case a secret was rotated or a record predates redaction.
    def safe_text(value):
        value=_redact_known_secrets(value)
        value=re.sub(r"-----BEGIN [^-\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)","[Private key withheld]",value)
        value=re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}","Bearer ***REDACTED***",value)
        value=re.sub(r"(?i)https?://[^/\s@]+@",lambda m:m.group(0).split("://",1)[0]+"://***REDACTED***@",value)
        value=re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b","***REDACTED***",value)
        value=re.sub(r"(?i)(\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|token|authorization|cookie|credential)[ \t]*[\"']?[ \t]*[:=][ \t]*)([^\n\r]+)",r"\1***REDACTED***",value)
        return value
    def display_value(value,depth=0):
        if depth>16:return "[Further nesting withheld]"
        if isinstance(value,dict):
            forbidden=SENSITIVE_KEYWORDS|{"credential","cookie","private_key","privatekey","auth_header","client_secret","access_key","session_key","signing_key"}
            return {safe_text(str(k)):("***REDACTED***" if any(word in str(k).casefold() for word in forbidden) else display_value(v,depth+1)) for k,v in value.items()}
        if isinstance(value,list):return [display_value(v,depth+1) for v in value]
        if isinstance(value,str):return safe_text(value)
        return value
    details=event.get("details")
    if isinstance(details,dict):
        targets=details.get("target")
        if isinstance(targets,dict):
            value=targets.get("entity_id");values=[value] if isinstance(value,str) else value if isinstance(value,list) else []
            result["entity_ids"]=[_redact_known_secrets(x) for x in values[:20] if isinstance(x,str) and re.fullmatch(r"[a-z0-9_]{1,63}\.[a-z0-9_]{1,127}",x)]
        data=details.get("service_data")
        if isinstance(data,dict):
            import math
            safe_numeric={"brightness","brightness_pct","color_temp_kelvin","temperature","target_temp_high","target_temp_low","percentage","volume_level","position","tilt_position","transition","backup"}
            fields=safe_numeric|{"value","item","summary","description","due_date","due_datetime","message","title","hvac_mode","preset_mode","option","effect","rgb_color"}
            result["changed_fields"]=sorted(set(data)&fields)
            result["parameters"]={k:v for k,v in data.items() if k in safe_numeric and (type(v) is bool or type(v) in (int,float) and -1e9<=v<=1e9 and math.isfinite(v))}
    if details is not None:
        visible=display_value(_redact_sensitive(details));encoded=json.dumps(visible,ensure_ascii=False,indent=2)
        if len(encoded.encode("utf-8"))<=192*1024:result["audit_details"]=visible
        else:
            result["audit_details_text"]=encoded.encode("utf-8")[:192*1024].decode("utf-8",errors="ignore")
            result["details_truncated"]=True
    if event.get("diff_file"):
        try:
            path=_audit_diff_path(event)
            if path.is_file() and path.stat().st_size<=128*1024:result["diff"]=safe_text(_safe_audit_diff(path.read_text(encoding="utf-8")))
            else:result["diff_unavailable"]=True
        except (OSError,ValueError,HTTPException):result["diff_unavailable"]=True
    if event.get("error") is not None:
        error=json.dumps(display_value(_redact_sensitive(event["error"])),ensure_ascii=False)
        result["error_detail"]=error[:4096]
    return result
app.state.admin_activity_audit=admin_activity_audit

def _journal_audit_summary(event):
    """Human-readable, bounded metadata; original audit is retained separately."""
    info={k:_redact_known_secrets(event[k])[:160] for k in ("action","target","status","event_id") if isinstance(event.get(k),str)}
    details=event.get("details")
    if not isinstance(details,dict):return info
    action=event.get("action")
    if action=="service_call":
        service=details.get("service_data")
        if isinstance(service,dict):
            cmd=service.get("command")
            if isinstance(cmd,str) and re.fullmatch(r"[A-Za-z0-9._/-]{1,100}",cmd):info["operation"]=cmd
            if isinstance(service.get("device_id"),str):info["device_id"]=service["device_id"]
            params=service.get("params")
            if isinstance(params,dict):
                if type(params.get("id")) is int:info["channel"]=params["id"]
                if isinstance(params.get("config"),dict) and type(params["config"].get("enable")) is bool:info["enabled"]=params["config"]["enable"]
            target=details.get("target")
            if isinstance(target,dict):
                entities=target.get("entity_id");entities=[entities] if isinstance(entities,str) else entities
                if isinstance(entities,list):info["entities"]=[v for v in entities[:12] if isinstance(v,str) and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",v)]
    elif action in {"area_registry_update","device_registry_update","entity_registry_update"}:
        request=details.get("request")
        if isinstance(request,dict):
            safe={k:v for k,v in request.items() if k in {"area_id","device_id","entity_id","temperature_entity_id","humidity_entity_id","name","new_entity_id","disabled_by","hidden_by","floor_id","icon"} and isinstance(v,(str,type(None),bool))}
            info["changes"]=_redact_sensitive(safe)
        if isinstance(info.get("target"),str) and re.fullmatch(r"[a-f0-9]{32,64}",info["target"]):info.pop("target",None)
    elif action=="integration_action":
        payload=details.get("payload")
        if isinstance(payload,dict) and isinstance(payload.get("config"),dict):
            config=payload["config"]
            if isinstance(config.get("name"),str):info["configuration"]=_redact_known_secrets(config["name"])[:120]
            if isinstance(config.get("buttons"),list):info["button_count"]=len(config["buttons"])
    elif action=="write_batch":
        info.pop("target",None)
        for key in ("count","not_attempted"):
            if type(details.get(key)) is int:info[key]=details[key]
    return info


def _shelly_config_read(payload):
    """Fixed read-only Shelly RPC subset; never a general command proxy."""
    if not isinstance(payload,dict) or set(payload)-{"device_id","command","params"} or not isinstance(payload.get("device_id"),str) or not re.fullmatch(r"[a-f0-9]{32}",payload["device_id"]):
        raise HTTPException(422,"Exact Shelly device registry ID required")
    command=payload.get("command");params=payload.get("params",{})
    if not ((command=="Zigbee.GetConfig" and params=={}) or (command=="Switch.GetConfig" and isinstance(params,dict) and set(params)=={"id"} and type(params["id"]) is int and 0<=params["id"]<=32)):
        raise HTTPException(403,"Only fixed read-only Shelly configuration RPCs are supported")
    msg={"type":"call_service","domain":"shelly","service":"command","return_response":True,"service_data":{"device_id":payload["device_id"],"command":command}}
    if params:msg["service_data"]["params"]=params
    result=ha_ws_command(msg,timeout=15)
    data=result.get("response") if isinstance(result,dict) else None
    if not isinstance(data,dict):raise HTTPException(502,"Shelly configuration response unavailable")
    fields=("enable",) if command=="Zigbee.GetConfig" else ("id","name","initial_state","auto_on","auto_on_delay","auto_off","auto_off_delay","in_mode")
    config={k:v for k,v in data.items() if k in fields and isinstance(v,(str,int,float,bool,type(None)))}
    if command=="Zigbee.GetConfig" and type(config.get("enable")) is not bool:raise HTTPException(502,"Shelly Zigbee enable state unavailable")
    if command=="Switch.GetConfig" and config.get("id")!=params["id"]:raise HTTPException(502,"Shelly output identity not verified")
    return {"device_id":payload["device_id"],"command":command,"config":_redact_sensitive(config)}

def _journal_review_plan(payload):
    """Re-check exact correlated evidence; no original write is ever called."""
    if not isinstance(payload,dict) or set(payload)!={"journal_id","audit_event_id"}:
        raise HTTPException(422,"Exact journal and correlated audit event IDs required")
    key,ref=payload["journal_id"],payload["audit_event_id"]
    if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{64}",key) or not isinstance(ref,str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}",ref):
        raise HTTPException(422,"Invalid journal or audit identity")
    row=next((x for x in app.state.write_guard.unresolved() if x["journal_id"]==key),None)
    if row is None or row["status"]!="uncertain":raise HTTPException(409,"Only unresolved uncertain operations may be reviewed")
    event=_read_audit_event(ref)
    if not isinstance(event,dict) or event.get("journal_id")!=key or event.get("status") not in {"failed","uncertain","verified","success","rollback_verified"}:
        raise HTTPException(409,"A correlated terminal audit record is required; nearby events are not proof")
    summary=_journal_audit_summary(event)
    result={"journal_id":key,"audit_event_id":ref,"operation":summary,"eligible":False,"assessment":"needs_review","original_write_not_retried":True}
    details=event.get("details")
    if not isinstance(details,dict):return result
    if row["action"]=="write_batch":
        parent=_read_audit_event(row["evidence"].get("audit_event_id",""))
        report=parent.get("details") if isinstance(parent,dict) and parent.get("journal_id")==key and parent.get("action")=="write_batch" and parent.get("status")=="partial" else None
        if not isinstance(report,dict) or type(report.get("count")) is not int or report.get("not_attempted")!=report["count"]-1 or not isinstance(report.get("results"),list) or len(report["results"])!=1 or not isinstance(report["results"][0],dict) or report["results"][0].get("index")!=0 or event.get("action") not in {"area_registry_update","entity_registry_update","device_registry_update"}:
            return result
        # The sole attempted child must be its actual corresponding registry action.
        if report["results"][0].get("action")!="registry":return result
        result["not_attempted"]=report["not_attempted"]
    if event.get("action")=="service_call" and event.get("target")=="shelly.command" and row["action"]=="service":
        data=details.get("service_data")
        if isinstance(data,dict) and isinstance(data.get("device_id"),str) and details.get("return_response") is True and not set(data)-{"device_id","command","params"}:
            params=data.get("params",{})
            command=data.get("command")
            if (command=="Zigbee.GetConfig" and params=={}) or (command=="Switch.GetConfig" and isinstance(params,dict) and set(params)=={"id"} and type(params["id"]) is int and params["id"]>=0):
                result.update(eligible=True,assessment="read_only_no_effect")
            elif command=="Zigbee.SetConfig" and isinstance(params,dict) and set(params)=={"config"} and isinstance(params["config"],dict) and set(params["config"])=={"enable"} and type(params["config"]["enable"]) is bool:
                try:observed=_shelly_config_read({"device_id":data["device_id"],"command":"Zigbee.GetConfig"})
                except HTTPException:observed={}
                if observed.get("config",{}).get("enable") is params["config"]["enable"]:
                    result.update(eligible=True,assessment="desired_state_observed",verified_fields=["enable"])
    elif event.get("action")=="area_registry_update":
        request=details.get("request")
        if isinstance(request,dict) and isinstance(request.get("area_id"),str) and len(request)>1 and not set(request)-{"area_id","temperature_entity_id","humidity_entity_id","name","aliases","labels","icon","floor_id","picture"}:
            live=ha_ws_command({"type":"config/area_registry/list"},timeout=15)
            match=next((x for x in live if isinstance(x,dict) and x.get("area_id")==request["area_id"]),None) if isinstance(live,list) else None
            if match is not None and all(k in match and match[k]==v for k,v in request.items()):
                result.update(eligible=True,assessment="desired_state_observed",verified_fields=sorted(set(request)-{"area_id"}))
    elif event.get("action")=="integration_action" and event.get("target")=="switch_manager:switch_manager/config/save" and row["action"]=="integration":
        original=details.get("payload")
        config=original.get("config") if isinstance(original,dict) else None
        if isinstance(config,dict) and isinstance(config.get("id"),str) and isinstance(config.get("buttons"),list) and isinstance(config.get("name"),str):
            live=_integration_execute("switch_manager","switch_manager/configs",{"config_id":config["id"]},require_read=True)
            data=live.get("result") if isinstance(live,dict) else None
            current=data.get("config") if isinstance(data,dict) else None
            # Ignore volatile runtime metadata; verify actual submitted actions,
            # binding, enable state and blueprint identity, never just the name.
            keys=("id","name","identifier","variables","rotate","buttons","enabled")
            def blueprint_id(value):
                return value.get("id") if isinstance(value,dict) else value
            if isinstance(current,dict) and all(k in config and k in current and config[k]==current[k] for k in keys) and isinstance(blueprint_id(config.get("blueprint")),str) and blueprint_id(config.get("blueprint"))==blueprint_id(current.get("blueprint")):
                result.update(eligible=True,assessment="desired_state_observed",verified_fields=[*keys,"blueprint_id"])
    if result["eligible"]:
        result["plan_hash"]=config_hash(result)
    return result


def _journal_integration_execute(command,payload,confirm_write,require_read):
    if command=="@review_plan":
        if confirm_write:raise HTTPException(422,"Review plan is read-only")
        return {"status":"ok","domain":"forge_journal","command":command,"access":"read","result":_journal_review_plan(payload)}
    if command!="@review":raise HTTPException(404,"Unknown Forge journal command")
    if require_read or not confirm_write:raise HTTPException(403,"Journal review requires authorized write confirmation")
    if not isinstance(payload,dict) or set(payload)!={"journal_id","audit_event_id","plan_hash"}:raise HTTPException(422,"Exact review plan required")
    plan=_journal_review_plan({k:payload[k] for k in ("journal_id","audit_event_id")})
    if not plan["eligible"] or plan.get("plan_hash")!=payload["plan_hash"]:raise HTTPException(409,"Original outcome remains unresolved or review evidence changed")
    key=plan["journal_id"]
    token=AUDIT_JOURNAL_ID.set(key)
    try:
        event=audit_event("journal_review",key,"review_requested",{
            "review_source":"mcp_verified_plan","assessment":plan["assessment"],
            "correlated_audit_event_id":plan["audit_event_id"],"plan_hash":plan["plan_hash"],
            "verified_fields":plan.get("verified_fields",[]),"original_outcome_remains_unknown":True,
            "original_write_not_retried":True},durable=True)
    finally:AUDIT_JOURNAL_ID.reset(token)
    reviewed=app.state.write_guard.resolve_reviewed(key,"reviewed",event["event_id"])
    return {"status":"ok","domain":"forge_journal","command":command,"access":"write","verified":True,"audit_event_id":event["event_id"],"result":{**reviewed,"assessment":plan["assessment"],"original_outcome_remains_unknown":True,"original_write_not_retried":True}}


def _journal_commands():
    return [
        {"domain":"forge_journal","name":"@review_plan","type":"@review_plan","transport":"integration_read","access":"read","required_fields":["journal_id","audit_event_id"],"optional_fields":[],"streaming":False,"call":{"type":"integration","domain":"forge_journal","command":"@review_plan"}},
        {"domain":"forge_journal","name":"@review","type":"@review","transport":"integration_action","access":"write","required_fields":["journal_id","audit_event_id","plan_hash"],"optional_fields":[],"streaming":False,"call":{"tool":"ha_integration","body":{"domain":"forge_journal","command":"@review","confirm_write":True}}}
    ]

def admin_journal_snapshot():
    """Local admin inventory. Time-adjacent audit candidates are not proof."""
    _reconcile_observed_restart()
    rows=app.state.write_guard.unresolved()
    result=[]
    by_key={}
    by_ref={}
    nearby={}
    action_map={"service":"service_call","integration":"integration_action","write_batch":"write_batch"}
    for row in rows[:50]:
        item={k:row[k] for k in ("journal_id","status","created_at","action","reason")}
        item["evidence"]=row["evidence"]
        result.append(item);by_key[item["journal_id"]]=item
        ref=row["evidence"].get("audit_event_id")
        if ref:by_ref[ref]=item
        candidate_action=action_map.get(item["action"])
        if candidate_action:
            try:stamp=datetime.fromisoformat(item["created_at"])
            except (TypeError,ValueError):continue
            for offset in range(-2,4):
                second=(stamp+timedelta(seconds=offset)).strftime("%Y%m%dT%H%M%S")
                nearby.setdefault(second,[]).append((item,candidate_action))
    if result and AUDIT_FILE.exists():
        # One streaming pass only when the admin explicitly opens this view.
        # The event ID is first in current audit lines; legacy lines with a
        # different ordering can still match their exact journal identity.
        needles=tuple(k.encode() for k in (*by_ref,*by_key))
        with AUDIT_FILE.open("rb") as handle:
            for line in handle:
                match=re.match(rb'\s*\{\s*"event_id"\s*:\s*"([0-9]{8}T[0-9]{6})',line)
                candidates=nearby.get(match.group(1).decode()) if match else None
                if not candidates and not any(needle in line for needle in needles):continue
                try:event=json.loads(line)
                except (ValueError,TypeError,RecursionError):continue
                if not isinstance(event,dict):continue
                if event.get("action")=="journal_review":continue
                info=_journal_audit_summary(event)
                error=event.get("error")
                nested=error.get("error") if isinstance(error,dict) else None
                if isinstance(nested,dict):
                    kind=nested.get("translation_key") or nested.get("code")
                    if kind in ("service_device_not_found","device_communication_error","invalid_format","unknown_error","service_validation_error"):
                        info["error_kind"]=kind
                    placeholders=nested.get("translation_placeholders")
                    device=placeholders.get("device") if isinstance(placeholders,dict) else None
                    if isinstance(device,str):info["device"]=_redact_known_secrets(device)[:120]
                exact=by_key.get(event.get("journal_id")) if isinstance(event.get("journal_id"),str) else None
                if exact is not None:
                    if exact["action"]=="write_batch" and event.get("action") in {"area_registry_update","device_registry_update","entity_registry_update","service_call","integration_action"}:
                        child=exact.setdefault("related_changes",[])
                        if len(child)<5:child.append(info)
                    # Prefer the exact audit reference over other correlated
                    # records; otherwise the latest correlated record wins.
                    expected=exact["evidence"].get("audit_event_id")
                    if expected==event.get("event_id") or exact.get("audit",{}).get("event_id")!=expected or not expected:
                        exact["audit"]=info
                for item,expected_action in candidates or ():
                    if item is exact or event.get("action")!=expected_action:continue
                    entries=item.setdefault("audit_candidates",[])
                    if len(entries)<3:entries.append(info)
    display_rows=[]
    for item in result:
        if item.get("audit"):item.pop("audit_candidates",None)
        if item.get("audit"):display_rows.append(item["audit"])
        display_rows.extend(item.get("audit_candidates",[]))
        display_rows.extend(item.get("related_changes",[]))
    device_ids={x["device_id"] for x in display_rows if isinstance(x.get("device_id"),str) and not x.get("device")}
    if device_ids:
        try:
            devices=ha_ws_command({"type":"config/device_registry/list"},timeout=10)
            names={v["id"]:v.get("name_by_user") or v.get("name") for v in devices if isinstance(v,dict) and v.get("id") in device_ids} if isinstance(devices,list) else {}
            for x in display_rows:
                name=names.get(x.get("device_id"))
                if not x.get("device") and isinstance(name,str):x["device"]=_redact_known_secrets(name)[:120]
        except (HTTPException,OSError,ValueError,TypeError):
            pass
    return {"items":result,"total":len(rows)}

def admin_journal_review(key):
    """A local operator can acknowledge uncertainty, never assert success or replay."""
    if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{64}",key):
        raise ValueError("Invalid journal identity")
    row=next((x for x in app.state.write_guard.unresolved() if x["journal_id"]==key),None)
    if row is None or row["status"]!="uncertain":
        raise ValueError("Only an uncertain operation may be reviewed")
    # Persist explicit evidence of the *operator review*, not of a successful
    # original write. Old records may lack a correlated terminal audit.
    token=AUDIT_JOURNAL_ID.set(key)
    try:
        event=audit_event("journal_review",key,"review_requested",{
            "original_status":"uncertain","original_evidence":row["evidence"],"original_action":row["action"],"original_reason":row["reason"],
            "operator_review":True,"original_outcome_remains_unknown":True,
            "original_write_not_retried":True},durable=True)
    finally:
        AUDIT_JOURNAL_ID.reset(token)
    return app.state.write_guard.resolve_reviewed(key,"reviewed",event["event_id"])

app.state.admin_journal_snapshot=admin_journal_snapshot
app.state.admin_journal_review=admin_journal_review


if __package__:
    from . import service_admin
else:
    import service_admin

def _admin_image_policy():
    if __package__:
        from .image_reads import read_policy,ImageReadError
        from . import image_access as ia
    else:
        from image_reads import read_policy,ImageReadError
        import image_access as ia
    folder=BACKUP_ROOT.parent
    try:cfg=ia.load_go2rtc(folder)
    except ImageReadError:cfg={}
    return {**read_policy(folder/"image-reads.json"),**ia.visible_scope(ia.read_scope(folder),cfg)}


def _renderer_supervisor_app():
    """Use only the exact, known local renderer test-app identity."""
    try:
        rows=_integration_execute("supervisor_apps","@apps",{},require_read=True)["result"]["apps"]
        slugs={"local_ha_mcp_forge_dashboard_renderer","local_forge_dashboard_renderer"}
        known=[r for r in rows if r.get("slug") in slugs and r.get("name")=="HA MCP Forge Dashboard Renderer"]
        if len(known)!=1:return None  # Never start a second renderer during migration.
        slug=known[0]["slug"]
        row=_integration_execute("supervisor_apps","@app_info",{"slug":slug},require_read=True)["result"]["app"]
        if row.get("slug")==slug and row.get("name")=="HA MCP Forge Dashboard Renderer" and row.get("repository")=="local" and row.get("protected") is True:
            return {"slug":row["slug"],"state":row.get("state"),"version":row.get("version")}
    except (HTTPException,OSError,ValueError,TypeError,KeyError):pass
    return None


def admin_start_renderer():
    app_info=_renderer_supervisor_app()
    if not app_info or app_info["state"]!="stopped":raise HTTPException(409,"Installed local renderer is not stopped")
    payload={"action":"start","slug":app_info["slug"]}
    plan=_integration_execute("supervisor_apps","@app_plan",payload,require_read=True)["result"]
    if plan.get("before",{}).get("name")!="HA MCP Forge Dashboard Renderer" or plan.get("before",{}).get("version")!=app_info["version"]:raise HTTPException(409,"Renderer app changed before starting")
    result=_integration_execute("supervisor_apps","@app_apply",{**payload,"plan_hash":plan["plan_hash"]},confirm_write=True)
    if not result.get("verified"):return {"started":False,"status":"unconfirmed"}
    for _ in range(20):
        status=service_admin.renderer_status(BACKUP_ROOT)
        if status["local_renderer_detected"]:
            if not status["configured"]:admin_pair_renderer()
            return {"started":True,"paired":service_admin.renderer_status(BACKUP_ROOT)["reachable"]}
        time.sleep(.5)
    return {"started":True,"paired":False}

def admin_image_inventory():
    if __package__:
        from .image_reads import ENTITY,DASHBOARD,ImageReadError
        from . import image_access as ia
    else:
        from image_reads import ENTITY,DASHBOARD,ImageReadError
        import image_access as ia
    policy=_admin_image_policy()
    native=getattr(app.state,"native_image_inventory",None)
    limited=False
    if native is not None:
        inventory_rows=native()
        states=inventory_rows["states"];limited=inventory_rows["limited"]
    else:states=ha_request("GET","/api/states",timeout=15)
    if not isinstance(states,list):raise ValueError("Entity inventory unavailable")
    entities={}
    state_ids={r.get("entity_id") for r in states if isinstance(r,dict)}
    for row in states:
        entity=row.get("entity_id") if isinstance(row,dict) else None
        if isinstance(entity,str) and ENTITY.fullmatch(entity):
            attr=row.get("attributes",{});name=attr.get("friendly_name") if isinstance(attr,dict) else None
            entities[entity]={"entity_id":entity,"name":str(name or entity)[:120],"state":str(row.get("state","unknown"))[:64],"disabled":False}
    # Disabled registry entries are meaningful even without runtime state.
    # Read only metadata; do not activate them or fetch an image.
    try:
        if native is not None:
            registry=inventory_rows["registry"];devices=inventory_rows["devices"]
        else:
            registry=ha_ws_command({"type":"config/entity_registry/list"},timeout=8) or []
            devices=ha_ws_command({"type":"config/device_registry/list"},timeout=8) or []
        device_names={r["id"]:str(r.get("name_by_user") or r.get("name") or "")[:120] for r in devices if isinstance(r,dict) and isinstance(r.get("id"),str)}
        for row in registry:
            entity=row.get("entity_id") if isinstance(row,dict) else None
            if not isinstance(entity,str) or not ENTITY.fullmatch(entity):continue
            item=entities.setdefault(entity,{"entity_id":entity,"name":str(row.get("name") or row.get("original_name") or entity)[:120],"state":"not_loaded","disabled":False})
            item.update(platform=str(row.get("platform") or "")[:80],device=device_names.get(row.get("device_id"),""),disabled=bool(row.get("disabled_by")),loaded=entity in state_ids)
    except (HTTPException,OSError,ValueError,TypeError):pass
    inventory=_dashboard_listing()["dashboards"]
    dashboards=[{"url_path":"default","title":"","aliases":[]}]
    for row in inventory:
        path=row.get("url_path") if isinstance(row,dict) else None
        if isinstance(path,str) and DASHBOARD.fullmatch(path) and path!="default":dashboards.append({"url_path":path,"title":str(row.get("title") or path)[:120],"admin_only":row.get("require_admin") is True,"aliases":[]})
    # Get metadata in bounded parallel reads (not rendered screenshots).
    # Above this per-request budget the explicit dashboard list remains and
    # its individual view inventory can be opened on demand.
    documents={}
    def read_row(row):
        try:return row["url_path"],ha_ws_command(_dashboard_command("lovelace/config",row["url_path"]),timeout=5)
        except HTTPException as exc:
            if _default_dashboard_absent(row["url_path"],exc):return row["url_path"],{"_forge_generated_default":True}
            return row["url_path"],None
        except (OSError,ValueError,TypeError):return row["url_path"],None
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        documents=dict(pool.map(read_row,dashboards[:24]))
    if documents.get("default") is not None and documents.get("lovelace") is not None and config_hash(documents["default"])==config_hash(documents["lovelace"]):
        alias=next(r for r in dashboards if r["url_path"]=="lovelace")
        dashboards[0].update(title=alias["title"],aliases=["lovelace"],admin_only=alias["admin_only"])
        dashboards.remove(alias)
    candidates=[];remaining_views=512
    for row in dashboards[:256]:
        config=documents.get(row["url_path"])
        views=ia.view_rows(config)
        row["generated"]=isinstance(config,dict) and config.get("_forge_generated_default") is True
        row["views_available"]=isinstance(config,dict) and not row["generated"] and len(views)<=remaining_views
        row["views"]=views if row["views_available"] else []
        remaining_views-=len(row["views"])
        if config is not None:candidates.extend(ia.candidate_cards(config))
    cfg={};go=[];reachable=False
    try:
        cfg=ia.load_go2rtc(BACKUP_ROOT.parent)
        if cfg:
            names=ia.streams(cfg);reachable=True;titles={r["stream"]:r["title"] for r in candidates if r["url"]==cfg["url"]}
            go=[{"stream":name,"title":titles.get(name,name)} for name in names]
    except (ImageReadError,OSError,ValueError):pass
    renderer=service_admin.renderer_status(BACKUP_ROOT)
    if not renderer["local_renderer_detected"]:renderer["app"]=_renderer_supervisor_app()
    renderer["dashboard_rendering_available"]=bool(renderer["dashboard_rendering_available"] and getattr(app.state,"renderer_token_scope",None))
    if __package__:
        from . import render_profiles as rp
    else:import render_profiles as rp
    picker=getattr(app.state,"renderer_profiles",None)
    try:profile_rows=picker() if picker else []
    except Exception:profile_rows=[]
    return {"policy":policy,"renderer":renderer,"profiles":profile_rows,"profile_rules":rp.load(BACKUP_ROOT.parent),"entities":sorted(entities.values(),key=lambda x:(x.get("device", ""),x["name"],x["entity_id"]))[:500],"dashboards":dashboards[:256],"screenshot_renderer":renderer["dashboard_rendering_available"],"browser_sessions":0,"go2rtc":{"configured":bool(cfg),"reachable":reachable,"streams":go,"candidates":list(dict.fromkeys(r["url"] for r in candidates))[:8],"discovered":list({(r["url"],r["stream"]):r for r in candidates}.values())[:128]},"inventory_limited":limited or len(entities)>500 or len(dashboards)>256}


def admin_image_profile_set(profile_id,dashboard,view,mode,sidebar):
    if __package__:
        from . import render_profiles as rp
    else:import render_profiles as rp
    if not rp.valid(profile_id,dashboard,view):raise ValueError("Invalid dashboard/profile")
    if mode!="block":
        picker=getattr(app.state,"renderer_profiles",None)
        if not picker:raise ValueError("Native renderer profile access unavailable")
        profile=picker(profile_id)
        meta=_dashboard_find_meta(url_path="lovelace" if dashboard=="default" else dashboard)
        if meta and meta.get("require_admin") and not profile.get("is_admin"):raise ValueError("Dashboard requires an administrator profile")
        try:document=_read_dashboard(dashboard)
        except HTTPException as exc:
            if not _default_dashboard_absent(dashboard,exc) or view is not None:raise
            document=None
        rp.project_dashboard(document,view,profile_id)
    result=rp.set_rule(BACKUP_ROOT.parent,profile_id,dashboard,view,mode,sidebar)
    audit_event("image_profile_permission",dashboard,"updated",{"profile_id":profile_id,"view":view,"mode":mode,"sidebar":sidebar},durable=True)
    return result
app.state.admin_image_profile_set=admin_image_profile_set


def admin_image_dashboard(target):
    if __package__:
        from .image_reads import DASHBOARD,ImageReadError
        from . import image_access as ia
    else:
        from image_reads import DASHBOARD,ImageReadError
        import image_access as ia
    if not isinstance(target,str) or not DASHBOARD.fullmatch(target):raise ImageReadError(422,"Invalid dashboard")
    try:config=_read_dashboard(target)
    except HTTPException as exc:
        if _default_dashboard_absent(target,exc):
            return {"url_path":target,"views":[],"views_available":False,"generated":True}
        raise
    return {"url_path":target,"views":ia.view_rows(config),"views_available":isinstance(config,dict),"generated":False}


def admin_image_change(category,target,enabled):
    if __package__:
        from .image_admin import set_policy_entry,ADMIN_IMAGE_LOCK
        from . import image_access as ia
    else:
        from image_admin import set_policy_entry,ADMIN_IMAGE_LOCK
        import image_access as ia
    folder=BACKUP_ROOT.parent
    if category=="assets" and enabled:raise ValueError("Manual image file grants are no longer supported")
    if category in ia.CATEGORIES:
        aliases=[];cfg=None
        if category=="go2rtc_streams":cfg=ia.load_go2rtc(folder) if enabled else None
        else:
            if not ia.view_key(target):raise ia.ImageReadError(422,"Exact named dashboard view required")
            dashboard,view=target.split("/");document=_read_dashboard(dashboard) if enabled else None
            if enabled:ia.exact_view(document,view)
            aliases=_image_dashboard_aliases(dashboard,document)
        ia.set_scope(folder,category,target,enabled,cfg,aliases)
    else:
        aliases=_image_dashboard_aliases(target) if category in {"dashboards","screenshots"} else []
        with ADMIN_IMAGE_LOCK:
            set_policy_entry(folder/"image-reads.json",category,target,enabled,aliases)
            if category=="screenshots" and not enabled:ia.remove_dashboard_views(folder,[target,*aliases])
    audit_event("image_permission",target,"updated",{"category":category,"enabled":enabled},durable=True)
    return _admin_image_policy()


def admin_image_snapshot(dashboard,data,mime):
    if __package__:
        from .image_admin import store_snapshot
        from .image_reads import read_policy
        from . import image_access as ia
    else:
        from image_admin import store_snapshot
        from image_reads import read_policy
        import image_access as ia
    folder=BACKUP_ROOT.parent
    if ia.view_key(dashboard):
        target,view=dashboard.split("/");document=_read_dashboard(target);ia.exact_view(document,view)
        aliases=_image_dashboard_aliases(target,document);policy=read_policy(folder/"image-reads.json");scope=ia.read_scope(folder)
        result=ia.store_view_snapshot(folder,dashboard,data,mime,lambda:ia.scoped_allowed(policy,scope,"screenshots",aliases,view),lambda:read_policy(folder/"image-reads.json")==policy and ia.read_scope(folder)==scope and config_hash(_read_dashboard(target))==config_hash(document) and _image_dashboard_aliases(target,document)==aliases)
    else:
        # Preserve the exact existing legacy storage/import contract. If a
        # deduplicated alias is selected, import under the actual grant.
        policy=read_policy(folder/"image-reads.json");aliases=_image_dashboard_aliases(dashboard)
        key=dashboard if dashboard in policy["screenshots"] else next((d for d in aliases if d in policy["screenshots"]),dashboard)
        result=store_snapshot(folder/"image-reads.json",key,data,mime)
    audit_event("dashboard_snapshot_import",dashboard,"verified",result,durable=True)
    return result
app.state.admin_image_inventory=admin_image_inventory
app.state.admin_image_dashboard=admin_image_dashboard
app.state.admin_image_change=admin_image_change
app.state.admin_image_snapshot=admin_image_snapshot



def _external_log_descriptors():
    return [{"domain":"external_services","name":name,"transport":"integration_read",
             "evidence":"locally_approved_log_file","access":"read","required_fields":required,
             "optional_fields":optional,"call":{"type":"integration","domain":"external_services","command":name}}
            for name,required,optional in (("@log_sources",[],[]),("@log_tail",["id"],["lines","search"]))]


def admin_log_change(action,ident,name,path):
    result=service_admin.log_change(BACKUP_ROOT,action,ident,name,path)
    audit_event("external_log_approval",result["id"],"verified",{"operation":action},durable=True)
    return result


app.state.admin_log_change=admin_log_change
app.state.admin_log_candidates=lambda:service_admin.log_candidates(BACKUP_ROOT,CONFIG_ROOT)
app.state.admin_z2m_log_policy=lambda:service_admin.z2m_log_policy(BACKUP_ROOT)

def admin_z2m_log_set(source,enabled):
    value=service_admin.z2m_log_set(BACKUP_ROOT,source,enabled)
    audit_event("z2m_log_access",source,"verified",{"enabled":enabled},durable=True)
    return value
app.state.admin_z2m_log_set=admin_z2m_log_set


def admin_service_inventory():
    result=service_admin.inventory(BACKUP_ROOT,lambda:ha_request("GET","/api/config",timeout=10),ha_ws_command,CONFIG_ROOT)
    result["external_logs"]=service_admin.log_sources(BACKUP_ROOT,admin=True)
    result["z2m_log_policy"]=service_admin.z2m_log_policy(BACKUP_ROOT)
    if __package__:
        from . import image_access as ia
    else:
        import image_access as ia
    try:
        document=ha_ws_command(_dashboard_command("lovelace/config","default"),timeout=5)
        candidates=list(dict.fromkeys(row["url"] for row in ia.candidate_cards(document)))[:8]
        if candidates:result["connections"]["go2rtc"]["candidates"]=candidates
    except (HTTPException,ValueError,TypeError,OSError):pass
    return result
def admin_service_configure(name,fields):
    if name not in service_admin.NAMES:raise ValueError("Invalid service")
    audit_event("optional_connection",name,"intent",{"operation":"configure"},durable=True)
    result=service_admin.configure(BACKUP_ROOT,name,fields)
    audit_event("optional_connection",name,"verified",result,durable=True)
    return result
def admin_service_disconnect(name):
    if name not in service_admin.NAMES:raise ValueError("Invalid service")
    audit_event("optional_connection",name,"intent",{"operation":"disconnect"},durable=True)
    result=service_admin.disconnect(BACKUP_ROOT,name)
    audit_event("optional_connection",name,"disconnected",result,durable=True)
    return result
app.state.admin_service_inventory=admin_service_inventory
app.state.admin_service_configure=admin_service_configure
app.state.admin_service_disconnect=admin_service_disconnect
def admin_pair_renderer():
    result=service_admin.pair_local_renderer(BACKUP_ROOT)
    audit_event("optional_connection","dashboard_renderer","verified",result,durable=True)
    return result
app.state.admin_pair_renderer=admin_pair_renderer
app.state.admin_start_renderer=admin_start_renderer




def _ordinary_test_run(config):
    if not isinstance(config,dict) or "use_blueprint" in config:return False
    actions=config.get("actions",config.get("action"))
    if not isinstance(actions,list) or not actions:return False
    allowed={"light.turn_on","light.turn_off","light.toggle","input_boolean.turn_on","input_boolean.turn_off","input_boolean.toggle","input_number.set_value","input_select.select_option","input_text.set_value","counter.increment","counter.decrement","timer.start","timer.cancel"}
    for row in actions:
        if not isinstance(row,dict):return False
        service=row.get("action",row.get("service"))
        if not isinstance(service,str) or service not in allowed and not re.fullmatch(r"notify\.[a-z0-9_]+",service):return False
        if set(row)-{"action","service","target","data","alias","enabled","continue_on_error"}:return False
        if service.startswith("notify."):
            message=(row.get("data") or {}).get("message") if isinstance(row.get("data") or {},dict) else None
            if not isinstance(message,str) or "{{" in message or "{%" in message or message.strip().casefold().startswith("command_"):return False
            continue
        targets=row.get("target",{}) if isinstance(row.get("target",{}),dict) else {}
        data=row.get("data",{}) if isinstance(row.get("data",{}),dict) else {}
        ids=targets.get("entity_id",data.get("entity_id"))
        ids=[ids] if isinstance(ids,str) else ids
        domain=service.split(".",1)[0]
        if set(targets)-{"entity_id"} or any(k in data for k in ("area_id","device_id","floor_id","label_id")) or "entity_id" in targets and "entity_id" in data or not isinstance(ids,list) or not ids or len(ids)>32 or any(not isinstance(ident,str) or not re.fullmatch(re.escape(domain)+r"\.[a-z0-9_]+",ident) for ident in ids):return False
    return True


def _effect_changes(action,body,changes):
    if not changes:return changes
    kind=changes[0]["kind"]
    if kind=="button_press":
        target=body.get("target") or {};data=body.get("service_data") or {}
        if set(target)-{"entity_id"} or set(data)-{"entity_id"} or ("entity_id" in target and "entity_id" in data):
            raise HTTPException(422,"Button actions require explicit entity IDs so effects can be checked")
        ids=target.get("entity_id",data.get("entity_id"));ids=[ids] if isinstance(ids,str) else ids
        if not isinstance(ids,list) or not ids or len(ids)>32 or len(set(str(x) for x in ids))!=len(ids) or any(not isinstance(x,str) or not re.fullmatch(r"button\.[a-z0-9_]+",x) for x in ids):
            raise HTTPException(422,"Button actions require unique explicit button entities")
        result=[]
        from importlib import import_module
        words=import_module((__package__+"." if __package__ else "")+"risk_policy")._impact_words
        for ident in sorted(ids):
            registry=get_entity_registry(ident);state=get_state(ident)
            if not isinstance(registry,dict) or registry.get("entity_id")!=ident or registry.get("disabled_by") or not isinstance(state,dict) or state.get("entity_id")!=ident:
                raise HTTPException(409,"Button identity could not be verified")
            attrs=state.get("attributes") or {};platform=registry.get("platform")
            classes={attrs.get("device_class"),registry.get("original_device_class"),registry.get("device_class")}-{None,""}
            metadata=words(ident)|words(registry.get("original_name"))|words(registry.get("name"))|words(attrs.get("friendly_name"))|words(attrs.get("icon"))|words(registry.get("original_icon"))
            restart=bool(classes&{"restart"} or metadata&{"restart","reboot","shutdown","poweroff","neustart","herunterfahren"} or {"neu","starten"}<=metadata or {"power","off"}<=metadata or {"shut","down"}<=metadata)
            update=bool(classes&{"update"} or metadata&{"firmware","update","upgrade","aktualisieren"})
            destructive=bool(metadata&{"reset","factory","wipe","erase","delete","remove","purge","format","löschen","zurücksetzen","resetten","werkseinstellungen"})
            if restart:group="host_restart" if platform in {"omv","hassio","supervisor","homeassistant_os"} else "restart"
            elif update:group="updates"
            else:group="destructive"
            # Unidentified infrastructure buttons are not assumed ordinary;
            # normal identified device actions (e.g. identify) remain usable.
            ordinary=not (restart or update or destructive) and isinstance(platform,str) and bool(platform) and bool(registry.get("device_id")) and platform not in {"omv","hassio","supervisor","homeassistant","homeassistant_os","template"} and (not classes or classes=={"identify"})
            result.append({"group":group,"kind":"button_press","targets":[ident],"ordinary_verified":ordinary,"identity":config_hash({"entity":ident,"platform":platform,"device":registry.get("device_id"),"unique_id":registry.get("unique_id"),"classes":sorted(classes),"metadata":sorted(metadata)})})
        return result
    if kind=="repair_start":
        req=RepairsRequest.model_validate(body)
        issues=ha_ws_command({"type":"repairs/list_issues"})
        rows=issues.get("issues",[]) if isinstance(issues,dict) else []
        issue=next((x for x in rows if isinstance(x,dict) and x.get("domain")==req.domain and x.get("issue_id")==req.issue_id and x.get("is_fixable") is True),None)
        if not issue:raise HTTPException(409,"The exact repair is not available")
        from importlib import import_module
        words=import_module((__package__+"." if __package__ else "")+"risk_policy")._impact_words
        impact=words(issue.get("issue_id"))|words(issue.get("translation_key"))
        if impact&{"restart","reboot","shutdown","poweroff"}:changes[0]["group"]="host_restart" if req.domain in {"omv","hassio","supervisor","homeassistant_os"} else "restart"
        elif not impact&{"delete","remove","orphaned","purge","cleanup","unused"}:
            changes.append({"group":"restart","kind":"repair_start","targets":changes[0]["targets"]})
        for change in changes:change["identity"]=config_hash({k:issue.get(k) for k in ("domain","issue_id","created","translation_key","is_fixable")})
        return changes
    if kind=="repair_submit":
        req=RepairsRequest.model_validate(body)
        flow=ha_request("GET",f"/api/repairs/issues/fix/{quote(req.flow_id or '',safe='')}")
        if not isinstance(flow,dict) or flow.get("flow_id")!=req.flow_id or flow.get("type")!="form":raise HTTPException(409,"The repair form is not available")
        # HA's public form does not always contain the original issue ID.
        # Bind the actual form and recover the exact initiation audit, if any.
        rows=list_audit_events(limit=20,action="repairs_fix_start",status="success",q=req.flow_id,include_diff=False,event_id=None,since=None,until=None,journal_id=None)
        origin=next((x.get("details") for x in rows if isinstance(x.get("details"),dict) and x["details"].get("flow_id")==req.flow_id and x["details"].get("domain")==flow.get("handler")),None)
        from importlib import import_module
        words=import_module((__package__+"." if __package__ else "")+"risk_policy")._impact_words
        if origin and words(origin.get("issue_id"))&{"restart","reboot","shutdown","poweroff"}:
            changes[0]["group"]="host_restart" if origin.get("domain") in {"omv","hassio","supervisor","homeassistant_os"} else "restart"
        elif not origin:
            # Unknown origin cannot defeat either restart or destructive rules.
            changes.append({"group":"restart","kind":"repair_submit","targets":[req.flow_id]})
        for change in changes:
            change["identity"]=config_hash({"flow":flow,"origin":origin})
            if origin:change["targets"]=[origin["domain"],origin["issue_id"]]
        return changes
    return changes


def _bind_effect_changes(action,body,changes):
    if changes and changes[0]["kind"] in {"button_press","repair_start","repair_submit","infrastructure_command","restart_service"}:
        model=ServiceCallRequest if action=="service" else RepairsRequest
        key=config_hash(model.model_validate(body).model_dump(exclude_none=True))
        for change in changes:change["effect_key"]=key
    return changes


def _require_effect_authorization(action,body):
    from importlib import import_module
    policy=import_module((__package__+"." if __package__ else "")+"risk_policy")
    raw=policy.classify(action,body)
    if not raw or raw[0]["kind"] not in {"button_press","repair_start","repair_submit","infrastructure_command","restart_service"}:return
    # The HA-native and Docker MCP transports share the same exact evidence.
    # Direct REST cannot forge the request-scoped authorization marker.
    changes=_bind_effect_changes(action,body,_effect_changes(action,body,raw))
    if getattr(app.state,"critical_policy",None) is not None:
        evidence=policy.APPROVED_EFFECTS.get()
        if (evidence or any(policy.needs_approval(c) for c in changes)) and policy.digest(changes) not in evidence:raise HTTPException(403,"Device or repair effect changed or requires an approved Forge request")


def _approval_title(value):
    """Bounded human-readable trusted metadata; never display known secrets."""
    if not isinstance(value,str) or _SENSITIVE_TEXT_RE.search(value):
        return None
    return _redact_known_secrets(" ".join(value.split()))[:160] or None


def _approval_config_overview(config):
    """Explain actual declarative effects without storing free-form payloads."""
    if not isinstance(config,dict):return {}
    overview={}
    for key,source in (("triggers",config.get("triggers",config.get("trigger"))),
                       ("actions",config.get("actions",config.get("action",config.get("sequence"))))):
        rows=source if isinstance(source,list) else [source] if isinstance(source,dict) else []
        items=[]
        for row in rows[:8]:
            if not isinstance(row,dict):continue
            kind=row.get("trigger",row.get("platform")) if key=="triggers" else row.get("action",row.get("service"))
            if not isinstance(kind,str) or not re.fullmatch(r"[a-z0-9_]+(?:\.[a-z0-9_]+)?",kind):
                kind=next((k for k in ("delay","wait_template","wait_for_trigger","condition","choose","if","repeat","parallel","sequence","event","device_id") if k in row),"complex")
            target=row.get("target",{}) if isinstance(row.get("target"),dict) else {}
            entities=target.get("entity_id",row.get("entity_id"))
            entities=[entities] if isinstance(entities,str) else entities if isinstance(entities,list) else []
            ids=[v for v in entities[:8] if isinstance(v,str) and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",v)]
            item={"kind":kind,"entities":ids}
            value=row.get("to") if key=="triggers" else row.get("delay")
            if isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9_: .-]{1,48}",value) and not _SENSITIVE_TEXT_RE.search(value):
                item["value"]=value
            items.append(item)
        if rows:overview[key]={"count":len(rows),"items":items}
    if isinstance(config.get("entities"),dict):
        overview["scene_entities"]={"count":len(config["entities"]),"items":[x for x in config["entities"] if isinstance(x,str) and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+",x)][:8]}
    return overview


def risk_preview_changes(action,body):
    """Live read-only evidence for firmware; other original routes keep their
    own exact expected_hash/plan/backup and runtime validation contracts."""
    if __package__:
        from .risk_policy import classify,ordinary_radio_parameter
    else:
        from risk_policy import classify,ordinary_radio_parameter
    if action=="write_batch":
        result=[]
        for item in body.get("requests",[]):
            result.extend(risk_preview_changes(item["action"],item["payload"]))
        return result
    changes=_bind_effect_changes(action,body,_effect_changes(action,body,classify(action,body)))
    if changes and action=="dashboard_manage" and body.get("operation")=="delete":
        path=body["url_path"];meta=_dashboard_manage_meta(path);document=_read_dashboard(path)
        if config_hash(document)!=body.get("expected_hash"):raise HTTPException(409,"Dashboard changed before approval")
        views=document.get("views",[]) if isinstance(document,dict) else []
        changes[0].update(object_name=_approval_title(meta.get("title")),location=path,
                          view_count=len(views) if isinstance(views,list) else 0,backup_planned=True)
    if changes and action=="helper" and body.get("operation")=="delete":
        req=HelperConfigRequest.model_validate(body)
        fields={**req.payload,**req.model_dump(include={"item_id","expected_hash","domain"},exclude_none=True)}
        current=_native_helper_get(fields["domain"],fields["item_id"])
        if config_hash(current)!=fields["expected_hash"]:raise HTTPException(409,"Helper changed before approval")
        changes[0].update(object_name=_approval_title(current.get("name")),location=fields["domain"],
                          entity_id=fields["domain"]+"."+fields["item_id"],backup_planned=True)
    if changes and action=="integration" and body.get("domain")=="forge_config_history":
        payload=body.get("payload",{});proposed={k:v for k,v in payload.items() if k!="plan_hash"}
        if payload.get("config_domain")=="dashboard":
            preview,_,current=_dashboard_history_plan(proposed)
            changes[0].update(object_name=_approval_title(preview["metadata"].get("title") or preview["config_key"]),location=preview["config_key"],backup_planned=current is not None,backup_id=preview["backup_id"],view_count=preview["views"])
        else:
            preview=_config_history().plan(proposed)
            config=preview["config"];changes[0].update(object_name=_approval_title(config.get("alias") or config.get("name")),location=preview["config_domain"],backup_planned=preview["before"] is not None,backup_id=preview["backup_id"],configuration_overview=_approval_config_overview(config))
        if preview["plan_hash"]!=payload.get("plan_hash"):raise HTTPException(409,"Restore plan changed")
    if changes and action=="integration" and body.get("domain")=="forge_files":
        payload=body.get("payload",{});preview=_assets().plan({k:v for k,v in payload.items() if k!="plan_hash"})[0]
        if preview["plan_hash"]!=payload.get("plan_hash"):raise HTTPException(409,"Asset plan changed")
        changes[0].update(object_name=_approval_title(preview["before"]["path"]),location=preview["before"]["path"],backup_planned=preview["backup_planned"],
                          before_sha256=preview["before"]["sha256"],after_sha256=preview["after"]["sha256"],before_bytes=preview["before"]["bytes"],after_bytes=preview["after"]["bytes"])
    if changes and action=="integration" and body.get("domain")=="forge_workflows":
        payload=body.get("payload",{});preview=_workflows().plan({k:v for k,v in payload.items() if k!="plan_hash"})
        if preview["plan_hash"]!=payload.get("plan_hash"):raise HTTPException(409,"Workflow plan changed")
        changes[0].update(object_name=_approval_title((preview.get("before") or {}).get("title")),location="forge-workflows.json",backup_planned=True)
    if changes and action=="integration" and body.get("domain") in native_management.DOMAINS:
        domain=body["domain"];command=body["command"];payload=body.get("payload",{})
        plan_command=command.replace("_apply","_plan")
        preview=_integration_execute(domain,plan_command,{k:v for k,v in payload.items() if k not in {"plan_hash","confirm_third_party_code"}},require_read=True)["result"]
        if preview.get("plan_hash")!=payload.get("plan_hash"):raise HTTPException(409,"Native management plan changed")
        if domain=="calendar" and isinstance(preview.get("before"),dict):
            event=preview["before"];changes[0]["event"]={k:str(event[k])[:256] for k in ("summary","start","end") if k in event}
        if domain=="recorder_admin" and payload.get("action")=="adjust_sum":
            changes[0]["statistic_id"]=preview.get("statistic_id");changes[0]["start_time"]=preview.get("start_time");changes[0]["adjustment"]=preview.get("adjustment");changes[0]["unit"]=preview.get("unit")
        if domain=="backup" and command=="@restore_selection_apply":
            changes[0]["restore_database"]=preview.get("restore_database");changes[0]["restore_addons"]=preview.get("restore_addons");changes[0]["restore_folders"]=preview.get("restore_folders");changes[0]["recovery_backup_id"]=preview.get("recovery_backup_id")
        if domain=="yaml_files":
            changes[0]["path"]=preview.get("path");changes[0]["reload_required"]=True
        if domain=="frontend_modules":
            changes[0].update(path=preview["path"],old_url=preview["old_url"],new_url=preview["new_url"],after_sha256=preview["module_sha256"],backup_planned=True,third_party_code=True,restart_required=True)
        if domain=="system_updates":
            changes[0]["component"]=preview.get("component");changes[0]["version"]=preview.get("version")
            changes[0]["native_backup"]=preview.get("native_backup");changes[0]["connection_may_interrupt"]=True
        if domain=="radio_network":
            changes[0]["radio"]=preview.get("radio");changes[0]["seconds"]=preview.get("seconds")
            if payload.get("action") in {"network_restore","nvm_restore"}:
                changes[0]["backup_id"]=preview.get("backup_id");changes[0]["backup_planned"]=True
                changes[0]["network_may_be_interrupted"]=True
            if payload.get("action")=="set_parameter":
                changes[0]["parameter_before"]=preview.get("parameter");changes[0]["parameter_after"]=preview.get("value")
                changes[0]["ordinary_verified"]=ordinary_radio_parameter(preview.get("parameter"))
        if domain=="supervisor_apps":
            if command=="@repository_apply":
                changes[0]["object_name"]=_approval_title((preview.get("repository") or {}).get("name") or preview.get("url"))
                changes[0]["location"]=preview.get("url") or (preview.get("repository") or {}).get("source")
            changes[0]["object_name"]=_approval_title((preview.get("before") or {}).get("name") or preview.get("slug"))
            changes[0]["previous_version"]=(preview.get("before") or {}).get("version")
            changes[0]["app_slug"]=preview.get("slug")
            changes[0]["version"]=preview.get("version")
            changes[0]["third_party_code"]=preview.get("third_party_code")
            changes[0]["backup_before_update"]=preview.get("backup_before_update")
            if payload.get("action")=="configure_options":changes[0]["option_changes"]=preview.get("changes")
        if domain=="registry_admin":
            changes[0]["registry_kind"]=preview.get("kind")
            changes[0]["related_count"]=len(preview.get("related",[]))
            changes[0]["related"]=preview.get("related",[])[:15]
        if domain in native_management.CONFIG_DOMAINS:
            changes[0]["config_key"]=preview.get("config_key")
            changes[0]["entity_id"]=preview.get("entity_id")
            changes[0]["reference_count"]=len(preview.get("references",[]))
            changes[0]["references"]=preview.get("references",[])[:15]
            config=preview.get("before") or preview.get("config") or {}
            changes[0].update(object_name=_approval_title(config.get("alias") or config.get("name")),
                              location={"automation":"automations.yaml","script":"scripts.yaml","scene":"scenes.yaml"}.get(domain),
                              configuration_overview=_approval_config_overview(config),
                              backup_planned=payload.get("action") in ("create","update","delete"))
            if payload.get("review_protected_conditions") is True:
                conditions=preview.get("protected_condition_changes")
                if not isinstance(conditions,list) or not conditions:raise HTTPException(409,"Protected condition review missing")
                changes[0]["protected_condition_changes"]=conditions
                changes[0]["plan_hash"]=preview["plan_hash"]
                changes[0]["config_domain"]=domain
                changes[0]["ordinary_verified"]=preview.get("ordinary_notification_conditions") is True
            if domain=="automation" and payload.get("action")=="run" and payload.get("skip_condition") is True:
                # The exact trusted run plan already rejects protected
                # execution. Only a narrow set of ordinary static actions can
                # skip conditions without the critical-policy prompt.
                config=preview.get("before") or {}
                changes[0]["ordinary_verified"]=_ordinary_test_run(config)
        if domain=="blueprint":
            changes[0]["blueprint_name"]=str(preview.get("name") or "")[:120];changes[0]["reference_count"]=len(preview.get("references",[]))
            changes[0]["references"]=preview.get("references",[])[:15]
    if changes and changes[0]["kind"]=="firmware_install":
        expected=_firmware_update_plan(ServiceCallRequest.model_validate(body))
        versions=[]
        for entity,version in sorted(expected.items()):
            if not isinstance(version,str) or len(version)>256 or any(ord(c)<32 for c in version):
                raise HTTPException(409,"Unsupported firmware version metadata")
            versions.append({"entity_id":entity,"version":version})
        changes[0]["firmware_versions"]=versions
    return changes
app.state.risk_preview_changes=risk_preview_changes
