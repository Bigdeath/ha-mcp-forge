"""Optional local Node-RED Admin API v2 integration; no caller-controlled URL."""
from __future__ import annotations

if __package__:
    from .settings import settings as instance_settings
else:
    from settings import settings as instance_settings


import copy
from datetime import datetime, timezone
import math
import socket
import stat
import uuid
import hashlib
import base64
import hmac
import io
import tarfile
import time
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
import websocket
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

LOCK = threading.RLock()
_TOKEN_LOCK = threading.RLock()
_TOKEN_CACHE = {}
MAX_BYTES = 4 * 1024 * 1024
READ_OPERATIONS = frozenset({'capabilities', 'list', 'get', 'export', 'preview',
                             'modules', 'module', 'settings', 'diagnostics', 'runtime_state', 'observe', 'module_update_info', 'copy_plan', 'module_plan', 'runtime_logs', 'alexa_devices', 'context_status'})
MODULE_NAME = re.compile(r'(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*', re.ASCII)
SET_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*', re.ASCII)



class NodeRedRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation: Literal['capabilities', 'list', 'get', 'patch', 'export', 'preview', 'modules', 'module', 'settings', 'diagnostics', 'runtime_state', 'module_enable', 'observe', 'module_update_info', 'copy_plan', 'test_inject', 'runtime_control', 'module_plan', 'module_install', 'module_remove', 'module_upgrade', 'runtime_logs', 'alexa_devices', 'context_status', 'context_persistent']
    node_id: str | None = None
    node_ids: list[str] = Field(default_factory=list)
    destination_flow: str | None = None
    runtime_state: Literal['start', 'stop'] | None = None
    expected_state: Literal['start', 'stop'] | None = None
    expected_rev: str | None = None
    context_store: str | None = Field(default=None,description="Exact existing persistent store from context_status")
    context_source: str | None = Field(default=None,description="Exact currently selected store from context_status")
    query: str | None = Field(default=None,max_length=128,description="Node-RED list: case-insensitive ID, type, name or label filter")
    flow_id: str | None = Field(default=None,max_length=128,description="Node-RED list: exact installed flow or subflow ID")
    updates: list[dict[str, Any]] = Field(default_factory=list)
    additions: list[dict[str, Any]] = Field(default_factory=list)
    removals: list[str] = Field(default_factory=list)
    unset: dict[str, list[str]] = Field(default_factory=dict)
    module: str | None = None
    expected_version: str | None = None
    target_version: str | None = None
    rollback_on_rejection: bool = False
    log_levels: list[Literal['info', 'warn', 'error', 'debug', 'trace', 'fatal', 'unknown']] = Field(default_factory=list)
    log_start: str | None = None
    log_end: str | None = None
    node_set: str | None = None
    enabled: bool | None = None
    expected_enabled: bool | None = None
    capture_seconds: float = Field(default=5, ge=0.1, le=10)
    include_values: bool = False
    deployment: Literal['nodes', 'flows'] = 'nodes'
    confirm_write: bool = False
    offset: int = Field(default=0, ge=0)
    limit: int | None = Field(default=None, ge=1)


def validate_settings(cfg: dict) -> dict:
    try:
        if not isinstance(cfg, dict):
            raise ValueError
        url = urlsplit(cfg['url'])
        if (url.scheme != 'http' or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', url.hostname or '')
                or url.username or url.password or url.query or url.fragment
                or not url.port or '..' in url.path or not isinstance(cfg.get('token', ''), str)
                or bool(cfg.get('username')) != bool(cfg.get('password'))
                or any(not isinstance(cfg.get(k, ''), str) for k in ('username', 'password'))
                or (cfg.get('token') and cfg.get('username'))):
            raise ValueError
        return cfg
    except (ValueError, KeyError, TypeError):
        raise HTTPException(503, 'Invalid local Node-RED configuration') from None


def settings(root: Path) -> dict:
    path = root.parent / 'nodered.json'
    if not path.exists():
        raise HTTPException(503, 'Node-RED not configured; open HA MCP Forge Settings → Optional connections' if instance_settings.get('FORGE_DEPLOYMENT_KIND') == 'native' else 'Node-RED not configured locally; run ha-gpt nodered-setup or configure HAOS options')
    try:
        return validate_settings(json.loads(path.read_text()))
    except (ValueError, OSError):
        raise HTTPException(503, 'Invalid local Node-RED configuration') from None


def _credential_key(cfg):
    return (cfg['url'], cfg.get('username'), hashlib.sha256(cfg.get('password', '').encode()).hexdigest(),
            cfg.get('allow_write') is True)


def _invalidate_token(cfg):
    with _TOKEN_LOCK:
        _TOKEN_CACHE.pop(_credential_key(cfg), None)


def auth_token(cfg, client):
    if not cfg.get('username'):
        return cfg.get('token', '')
    key = _credential_key(cfg)
    with _TOKEN_LOCK:
        existing = _TOKEN_CACHE.get(key)
        if existing and existing[1] > time.monotonic():
            return existing[0]
        # Node-RED's native password grant has no refresh_token. Obtain a new
        # token when needed, never transmit credentials to MCP or in a URL.
        try:
            with client.stream('POST', cfg['url'].rstrip('/') + '/auth/token', data={
                'client_id': 'node-red-admin', 'grant_type': 'password',
                'scope': '*' if cfg.get('allow_write') is True else 'read',
                'username': cfg['username'], 'password': cfg['password'],
            }, headers={'Accept': 'application/json'}) as response:
                if response.status_code != 200:
                    raise HTTPException(502, 'Node-RED authentication failed')
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 8192:
                        raise ValueError('oversized token response')
                    raw.extend(chunk)
            result = json.loads(raw)
            token, expires = result.get('access_token'), result.get('expires_in')
            if not isinstance(token, str) or not token or len(token) > 4096 or not isinstance(expires, (int, float)) or not 1 <= expires <= 366 * 86400:
                raise ValueError('invalid token response')
            # Keep only the current local credential's token in memory.
            _TOKEN_CACHE.clear()
            _TOKEN_CACHE[key] = (token, time.monotonic() + max(0, expires - 60))
            return token
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise HTTPException(502, 'Node-RED authentication unavailable') from None


def has_admin_auth(cfg):
    try:
        with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
            with client.stream('GET', cfg['url'].rstrip('/') + '/auth/login') as response:
                if response.status_code != 200:
                    raise HTTPException(502, 'Node-RED authentication discovery failed')
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 8192:
                        raise ValueError('oversized auth scheme')
                    raw.extend(chunk)
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError('invalid auth scheme')
            return bool(data)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, 'Node-RED authentication discovery unavailable') from None


def is_protected(cfg):
    """Test the actual unauthenticated Admin API, not merely a configured token."""
    try:
        with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
            with client.stream('GET', cfg['url'].rstrip('/') + '/flows', headers={'Node-RED-API-Version': 'v2'}) as res:
                if res.status_code in (401, 403):
                    return True
                if res.status_code == 200:
                    return False
                raise HTTPException(502, f'Node-RED anonymous probe HTTP {res.status_code}')
    except httpx.HTTPError:
        raise HTTPException(502, 'Node-RED anonymous probe unavailable') from None


def call(cfg: dict, method: str, payload=None, *, path="/flows", deployment="nodes", form=False, allow_empty=False):
    headers = {'Node-RED-API-Version': 'v2', 'Accept': 'application/json'}
    if method == 'POST' and path == '/flows':
        headers['Node-RED-Deployment-Type'] = deployment
    try:
        with httpx.Client(timeout=120 if path == "/nodes" and method == "POST" else 15, follow_redirects=False, trust_env=False) as client:
            for attempt in range(2):
                token = auth_token(cfg, client)
                if token:
                    headers['Authorization'] = 'Bearer ' + token
                with client.stream(method, cfg['url'].rstrip('/') + path, headers=headers, **({'data': payload} if form else {'json': payload})) as res:
                    if res.status_code == 401 and cfg.get('username'):
                        _invalidate_token(cfg)
                        # Only a read may be repeated. A flow deploy is never
                        # replayed on an ambiguous upstream result.
                        if method == 'GET' and attempt == 0:
                            continue
                    if res.status_code == 409:
                        raise HTTPException(409, 'Node-RED revision conflict; read again')
                    if res.status_code in (403, 404) and method == 'GET':
                        raise HTTPException(res.status_code, 'Node-RED endpoint unavailable or not permitted')
                    if allow_empty and res.status_code == 204:
                        return {}
                    if res.status_code != 200:
                        raise HTTPException(502, f'Node-RED returned HTTP {res.status_code}; verify before retrying' if method != 'GET' else f'Node-RED returned HTTP {res.status_code}')
                    raw = bytearray()
                    for chunk in res.iter_bytes():
                        if len(raw) + len(chunk) > MAX_BYTES:
                            raise HTTPException(502, 'Node-RED response exceeds size limit')
                        raw.extend(chunk)
                    return {} if allow_empty and not raw else json.loads(raw)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, 'Node-RED unavailable or invalid response; verify before retrying') from None
    raise HTTPException(502, 'Node-RED authentication failed')


def snapshot(cfg):
    data = call(cfg, 'GET')
    if not isinstance(data, dict) or not isinstance(data.get('rev'), str) or not data['rev'] or not isinstance(data.get('flows'), list):
        raise HTTPException(502, 'Node-RED API v2 revision unavailable')
    index(data['flows'])
    return data


def index(nodes):
    result = {}
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get('id'), str) or not node['id'] or node['id'] in result or not isinstance(node.get('type'), str):
            raise HTTPException(422, 'Invalid or duplicate Node-RED node ID/type')
        result[node['id']] = node
    return result


def sensitive(key):
    return bool(re.search(r'password|passwd|secret|token|credential|api.?key|authorization|private.?key', key, re.I))


def redact(value, secrets=()):
    if isinstance(value, dict):
        return {k: '[REDACTED]' if sensitive(k) else redact(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, '[REDACTED]')
        if re.search(r'(?i)bearer\s+\S+|https?://[^/\s]+@|(?:password|token|secret|api[_-]?key)\s*[:=]', value):
            return '[REDACTED]'
    return value


def reject_secrets(value):
    if isinstance(value, dict):
        for k, v in value.items():
            if sensitive(k):
                raise HTTPException(422, 'Credential fields must be configured locally')
            reject_secrets(v)
    elif isinstance(value, list):
        for v in value:
            reject_secrets(v)
    elif isinstance(value, str) and '[REDACTED]' in value:
        raise HTTPException(422, 'Do not write redacted placeholders')


def _native_reference_errors(nodes):
    ids = index(nodes)
    errors = set()
    for node in nodes:
        ident, kind = node['id'], node['type']
        field = 'nodes' if kind == 'group' else 'links' if kind in ('link in', 'link out', 'link call') else None
        if field and field in node:
            refs = node[field]
            if not isinstance(refs, list):
                errors.add((ident, field, 'invalid list'))
            else:
                for ref in refs:
                    if not isinstance(ref, str) or ref not in ids:
                        errors.add((ident, field, json.dumps(ref, sort_keys=True)))
        if kind == 'subflow':
            for field in ('in', 'out', 'status'):
                ports = node.get(field, [])
                if field == 'status' and isinstance(ports, dict):
                    ports = [ports]
                if not isinstance(ports, list):
                    errors.add((ident, field, 'invalid ports'))
                    continue
                for port in ports:
                    refs = port.get('wires', []) if isinstance(port, dict) else None
                    if not isinstance(refs, list):
                        errors.add((ident, field, 'invalid wires'))
                        continue
                    for wire in refs:
                        ref = wire.get('id') if isinstance(wire, dict) else None
                        if not isinstance(ref, str) or ref not in ids or (ref != ident and ids[ref].get('z') != ident):
                            errors.add((ident, field, json.dumps(wire, sort_keys=True)))
        if kind.startswith('subflow:'):
            ref = kind.removeprefix('subflow:')
            if ref not in ids or ids[ref]['type'] != 'subflow':
                errors.add((ident, 'subflow', ref))
    return errors


def patched(nodes, request):
    result = copy.deepcopy(nodes)
    by_id = index(result)
    touched = set()
    for changes in request.updates:
        reject_secrets(changes)
        ident = changes.get('id')
        if not isinstance(ident, str) or ident not in by_id or ident in touched or 'type' in changes:
            raise HTTPException(422, 'Update requires existing unique ID; type changes are not allowed')
        if by_id[ident]['type'] == 'exec' and set(changes) - {'id', 'name', 'x', 'y', 'z', 'g', 'wires', 'd'}:
            raise HTTPException(422, 'Shell execution configuration must be edited locally')
        touched.add(ident)
        by_id[ident].update(changes)
    for ident, fields in request.unset.items():
        if ident not in by_id or not fields or len(set(fields)) != len(fields):
            raise HTTPException(422, 'Unset requires existing ID and unique properties')
        for field in fields:
            if field in ('id', 'type', 'z', 'wires') or sensitive(field) or field not in by_id[ident] or by_id[ident]['type'] == 'exec':
                raise HTTPException(422, 'Cannot unset identity, credential or missing property')
            by_id[ident].pop(field)
        touched.add(ident)
    for node in request.additions:
        reject_secrets(node)
        ident = node.get('id')
        if not isinstance(ident, str) or ident in by_id or ident in touched:
            raise HTTPException(422, 'Addition requires unused ID')
        if node.get('type') == 'exec':
            raise HTTPException(422, 'Shell execution nodes must be configured locally')
        touched.add(ident)
        result.append(copy.deepcopy(node))
    for ident in request.removals:
        if ident not in by_id or ident in touched:
            raise HTTPException(422, 'Removal requires existing unique ID')
        if by_id[ident]['type'] in ('tab', 'subflow'):
            raise HTTPException(422, 'Deleting complete tabs or subflow definitions is blocked')
        touched.add(ident)
    removed = set(request.removals)
    result = [n for n in result if n['id'] not in removed]
    ids = index(result)
    # Block emptying an existing non-empty tab/subflow as a whole, including moves.
    old_parents = {n['z'] for n in nodes if isinstance(n.get('z'), str) and n['z']}
    new_parents = {n['z'] for n in result if isinstance(n.get('z'), str) and n['z']}
    if any(p in ids and ids[p]['type'] in ('tab', 'subflow') for p in old_parents - new_parents):
        raise HTTPException(422, 'Emptying a complete existing flow is blocked')
    for node in result:
        for field, message in (('z', 'Missing flow/subflow parent'), ('g', 'Missing group')):
            ref = node.get(field)
            if ref is not None and (not isinstance(ref, str) or (ref and (ref not in ids or ids[ref]['type'] not in (('tab', 'subflow') if field == 'z' else ('group',))))):
                raise HTTPException(422, message)
        wires = node.get('wires', [])
        if not isinstance(wires, list) or any(not isinstance(group, list) or any(not isinstance(i, str) or i not in ids for i in group) for group in wires):
            raise HTTPException(422, 'Invalid or dangling wire')
    # Config nodes can be referenced by arbitrary node-specific property names.
    # Reject exact remaining references to any removed ID, including nested fields.
    def contains_removed(value):
        if isinstance(value, str):
            return value in removed
        if isinstance(value, list):
            return any(contains_removed(v) for v in value)
        if isinstance(value, dict):
            return any(contains_removed(v) for v in value.values())
        return False
    if removed and any(contains_removed({k: v for k, v in n.items() if k != 'id'}) for n in result):
        raise HTTPException(422, 'Remaining node configuration references a removed ID')
    # Native Node-RED references beyond wires. Preserve pre-existing defects
    # in unrelated flows, but never introduce a new dangling reference.
    introduced = _native_reference_errors(result) - _native_reference_errors(nodes)
    if introduced:
        raise HTTPException(422, 'Invalid or dangling Node-RED link, group member or subflow reference')
    if len(json.dumps(result).encode()) > MAX_BYTES:
        raise HTTPException(413, 'Node-RED flow configuration exceeds size limit')
    return result


def secret_values(cfg):
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(_credential_key(cfg))
    return (cfg.get('token'), cfg.get('password'), cached[0] if cached else None,
            instance_settings.get('HA_TOKEN'), instance_settings.get('API_KEY'), instance_settings.get('MCP_OAUTH_LOGIN_SECRET'), instance_settings.get('MCP_FORGE_NATIVE_KEY'))


def module_path(request):
    if not request.module or not MODULE_NAME.fullmatch(request.module) or '..' in request.module:
        raise HTTPException(422, 'Exact installed npm module name required')
    path = '/nodes/' + quote(request.module, safe='')
    if request.node_set is not None:
        if not SET_NAME.fullmatch(request.node_set) or '..' in request.node_set:
            raise HTTPException(422, 'Invalid node set name')
        path += '/' + quote(request.node_set, safe='')
    return path


def module_metadata(value):
    # Never forward arbitrary module metadata, paths, credentials or URLs.
    if isinstance(value, list):
        return [module_metadata(v) for v in value]
    if not isinstance(value, dict):
        raise HTTPException(502, 'Invalid Node-RED module response')
    fields = ('id', 'name', 'module', 'version', 'pending_version', 'enabled', 'loaded', 'local', 'user', 'types')
    result = {k: v for k, v in value.items() if k in fields and
              (isinstance(v, (str, bool)) or (k == 'types' and isinstance(v, list) and all(isinstance(t, str) for t in v)))}
    if 'nodes' in value:
        result['nodes'] = module_metadata(value['nodes'])
    return result


def native_read(cfg, request):
    op = request.operation
    if op == 'modules':
        raw = module_metadata(call(cfg, 'GET', path='/nodes'))
        if not isinstance(raw, list):
            raise HTTPException(502, 'Invalid Node-RED node-set inventory')
        grouped = {}
        for node_set in raw:
            # /nodes returns individual node sets, not npm dependency trees.
            name = node_set.get('module') or (node_set.get('name') if 'nodes' in node_set else None)
            if not isinstance(name, str) or not name:
                continue
            entry = grouped.setdefault(name, {'name': name, 'versions': [], 'node_sets': []})
            version = node_set.get('version')
            if isinstance(version, str) and version not in entry['versions']:
                entry['versions'].append(version)
            entry['node_sets'].append(node_set)
        modules = sorted(grouped.values(), key=lambda v: v['name'])
        for entry in modules:
            entry['version'] = entry['versions'][0] if len(entry['versions']) == 1 else None
        return redact({'modules': modules, 'node_sets': raw,
                       'note': 'Admin API palette inventory, not the complete installed npm dependency tree.'}, secret_values(cfg))
    if op == 'module':
        return {'module': redact(module_metadata(read_module(cfg, request)), secret_values(cfg))}
    path = {'settings': '/settings', 'diagnostics': '/diagnostics', 'runtime_state': '/flows/state'}[op]
    raw = call(cfg, 'GET', path=path)
    if not isinstance(raw, dict):
        raise HTTPException(502, 'Invalid Node-RED runtime response')
    if op == 'settings':
        data = {k: raw[k] for k in ('version', 'httpNodeRoot') if isinstance(raw.get(k), str)}
    elif op == 'runtime_state':
        if raw.get('state') not in ('start', 'stop'):
            raise HTTPException(502, 'Unknown Node-RED runtime state')
        data = {'state': raw['state']}
    else:
        # Diagnostics may contain arbitrary user settings. Return only useful
        # runtime facts from the documented report, not context or raw settings.
        data = {}
        for key, fields in {'nodejs': ('version', 'arch', 'platform', 'memoryUsage'),
                            'os': ('containerised', 'totalmem', 'freemem', 'loadavg', 'uptime', 'arch', 'platform'),
                            'runtime': ('version', 'isStarted', 'flows', 'modules')}.items():
            section = raw.get(key)
            if isinstance(section, dict):
                data[key] = {k: section[k] for k in fields if k in section}
    return redact(data, secret_values(cfg))


def read_module(cfg, request):
    result = call(cfg, 'GET', path=module_path(request))
    if not isinstance(result, dict):
        raise HTTPException(502, 'Invalid Node-RED module response')
    if request.node_set is None:
        matched = result.get('name') == request.module
    else:
        matched = result.get('module') == request.module and result.get('name') == request.node_set
    if not matched:
        raise HTTPException(502, 'Node-RED returned a different module or node set')
    return result


def module_enabled(value):
    if isinstance(value, dict) and isinstance(value.get('enabled'), bool):
        return value['enabled']
    nodes = value.get('nodes') if isinstance(value, dict) else None
    if isinstance(nodes, list) and nodes and all(isinstance(n, dict) and isinstance(n.get('enabled'), bool) for n in nodes):
        states = {n['enabled'] for n in nodes}
        if len(states) == 1:
            return states.pop()
    raise HTTPException(409, 'Mixed or unavailable module state; address individual node sets')


def change_module(cfg, request, root, backup, audit):
    if not request.confirm_write or request.enabled is None or request.expected_enabled is None:
        raise HTTPException(422, 'Confirmation, desired and expected module state required')
    path = module_path(request)
    with LOCK:
        before = read_module(cfg, request)
        if module_enabled(before) != request.expected_enabled:
            raise HTTPException(409, 'Module state changed; read again')
        if request.enabled == request.expected_enabled:
            return {'verified': True, 'changed': False, 'enabled': request.enabled}
        current = snapshot(cfg)
        if not request.expected_rev or request.expected_rev != current['rev']:
            raise HTTPException(409, 'Current flow revision required')
        # Reject disabling installed types in use even before Node-RED checks.
        if not request.enabled:
            sets = before.get('nodes', [before]) if isinstance(before, dict) else []
            types = {t for item in sets if isinstance(item, dict) and isinstance(item.get('types'), list) for t in item['types'] if isinstance(t, str)} if isinstance(sets, list) else set()
            if not types:
                raise HTTPException(409, 'Module node types unavailable; cannot safely disable')
            if any(n['type'] in types for n in current['flows']):
                raise HTTPException(409, 'Module node types are in use')
        # A local backup records prior module state and full flow revision.
        saved = backup('nodered', 'module', {'module': request.module, 'node_set': request.node_set,
                      'enabled': request.expected_enabled, 'snapshot': current})
        os.chmod(saved, 0o600)
        details = {'backup': str(saved.relative_to(root)), 'before_rev': current['rev'],
                   'before_enabled': request.expected_enabled, 'enabled': request.enabled}
        audit('nodered_module_enable', request.module, 'dispatching', details, durable=True)
        try:
            call(cfg, 'PUT', {'enabled': request.enabled}, path=path)
            if module_enabled(read_module(cfg, request)) != request.enabled:
                raise HTTPException(502, 'Node-RED module verification mismatch; inspect local backup before retry')
            event = audit('nodered_module_enable', request.module, 'success', details, durable=True)
            return {'verified': True, 'changed': True, 'enabled': request.enabled,
                    'backup': details['backup'], 'audit_event_id': event['event_id']}
        except Exception as exc:
            audit('nodered_module_enable', request.module, 'failed', details, error=exc, durable=True)
            raise


_OBSERVE_LOCK = threading.Lock()


def _frames(raw):
    if not isinstance(raw, (str, bytes)) or not raw or len(raw) > MAX_BYTES:
        raise HTTPException(502, 'Invalid or oversized Node-RED comms frame')
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(502, 'Invalid Node-RED comms message') from None
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list) and all(isinstance(v, dict) for v in data):
        return data
    raise HTTPException(502, 'Unexpected Node-RED comms message')


def _observed_value(value, secrets, full, format_hint=None):
    # Node-RED often string-encodes debug objects. Decode JSON before redaction.
    if isinstance(value, str) and any(secret and secret in value for secret in secrets):
        return {'value_type': 'str', 'value_omitted': True}
    if isinstance(value, str) and format_hint != 'string' and len(value) <= 65536:
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, float) and not math.isfinite(value):
        return {'value_type': 'float', 'value_omitted': True}
    if value is None or isinstance(value, (bool, int, float)):
        return {'value': value, 'value_type': type(value).__name__}
    if full:
        return {'value': redact(value, secrets), 'value_type': type(value).__name__}
    return {'value_type': type(value).__name__, 'value_omitted': True}


def observe(cfg, request):
    if not request.node_id or not re.fullmatch(r'[A-Za-z0-9_.-]+', request.node_id):
        raise HTTPException(422, 'An exact node ID is required for observation')
    if request.include_values and cfg.get('allow_debug_payload') is not True:
        raise HTTPException(403, 'Full debug payloads must be enabled locally')
    if not _OBSERVE_LOCK.acquire(blocking=False):
        raise HTTPException(429, 'A Node-RED observation is already running')
    ws = None
    raw_socket = None
    try:
        current = snapshot(cfg)
        if request.node_id not in index(current['flows']):
            raise HTTPException(404, 'Unknown node')
        if request.expected_rev is not None and current['rev'] != request.expected_rev:
            raise HTTPException(409, 'Node-RED revision changed; read again')
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
            token = auth_token(cfg, client)
        secrets = secret_values(cfg)
        url = urlsplit(cfg['url'])
        # Preconnect directly: websocket-client can otherwise consult proxy
        # environment variables even with http_no_proxy passed.
        raw_socket = socket.create_connection((url.hostname, url.port), timeout=3)
        ws = websocket.create_connection('ws://' + url.netloc + url.path.rstrip('/') + '/comms',
                                         timeout=3, socket=raw_socket, redirect_limit=0)
        if ws.getstatus() != 101:
            raise HTTPException(502, 'Node-RED comms upgrade refused')
        if token:
            ws.send(json.dumps({'auth': token}))
            if not any(frame.get('auth') == 'ok' for frame in _frames(ws.recv())):
                _invalidate_token(cfg)
                raise HTTPException(502, 'Node-RED comms authentication failed')
        ws.send(json.dumps({'subscribe': 'debug'}))
        ws.send(json.dumps({'subscribe': 'status/' + request.node_id}))
        deadline = time.monotonic() + request.capture_seconds
        events, size, stop = [], 0, 'time_window'
        while time.monotonic() < deadline:
            ws.settimeout(max(0.01, deadline - time.monotonic()))
            try:
                frames = _frames(ws.recv())
            except websocket.WebSocketTimeoutException:
                break
            for frame in frames:
                data = frame.get('data')
                if not isinstance(data, dict):
                    continue
                if frame.get('topic') == 'debug' and data.get('id') == request.node_id:
                    event = {'topic': 'debug', 'id': request.node_id}
                    if 'msg' in data:
                        event.update(_observed_value(data['msg'], secrets, request.include_values, data.get('format')))
                    for key in ('level', 'format', 'property'):
                        if isinstance(data.get(key), (int, str)):
                            event[key] = redact(data[key], secrets)
                elif frame.get('topic') == 'status/' + request.node_id:
                    event = {'topic': 'status', 'id': request.node_id,
                             'status': {k: data[k] for k in ('fill', 'shape') if isinstance(data.get(k), str)}}
                    if 'text' in data:
                        event['status'].update(_observed_value(data['text'], secrets, request.include_values, 'string'))
                    event = redact(event, secrets)
                else:
                    continue
                cost = len(json.dumps(event, ensure_ascii=False).encode())
                if size + cost > 512 * 1024:
                    stop = 'byte_budget'
                    break
                events.append(event)
                size += cost
                if request.limit is not None and len(events) >= request.limit:
                    stop = 'requested_limit'
                    break
            if stop != 'time_window':
                break
        return {'rev': current['rev'], 'node_id': request.node_id, 'events': events,
                'ended_by': stop, 'capture_seconds': request.capture_seconds, 'historical': False,
                'full_payloads': request.include_values,
                'note': 'Passive editor events only; no message injection, debug activation or historical log access.'}
    except (websocket.WebSocketException, OSError):
        raise HTTPException(502, 'Node-RED editor comms unavailable') from None
    finally:
        if ws is not None:
            try:
                ws.close(timeout=0)
            except Exception:
                pass
        try:
            if raw_socket is not None:
                raw_socket.close()
        finally:
            _OBSERVE_LOCK.release()


def npm_metadata(module, version, *, archive_info=False):
    # A fixed public registry, no Node-RED credentials, no arbitrary URLs,
    # redirects or npm execution. Only explicit update checks access the registry.
    url = 'https://registry.npmjs.org/' + quote(module, safe='') + '/' + quote(version, safe='')
    try:
        with httpx.Client(timeout=6, follow_redirects=False, trust_env=False) as client:
            with client.stream('GET', url, headers={'Accept': 'application/json'}) as res:
                if res.status_code != 200:
                    raise HTTPException(502, f'npm metadata unavailable (HTTP {res.status_code})')
                raw = bytearray()
                for chunk in res.iter_bytes():
                    if len(raw) + len(chunk) > MAX_BYTES:
                        raise HTTPException(502, 'npm metadata exceeds response size limit')
                    raw.extend(chunk)
        obj = json.loads(raw)
        if not isinstance(obj, dict) or obj.get('name') != module or not isinstance(obj.get('version'), str):
            raise HTTPException(502, 'Unexpected npm metadata')
        result = {'version': obj['version']}
        for k in ('dependencies', 'peerDependencies', 'optionalDependencies', 'engines'):
            v = obj.get(k)
            if isinstance(v, dict):
                result[k] = {name: ver for name, ver in v.items() if isinstance(name, str) and isinstance(ver, str)}
        nr = obj.get('node-red')
        if isinstance(nr, dict) and isinstance(nr.get('version'), str):
            result['node_red_requirement'] = nr['version']
        if archive_info:
            dist = obj.get('dist')
            if not isinstance(dist, dict) or not isinstance(dist.get('integrity'), str):
                raise HTTPException(502, 'npm archive integrity unavailable')
            return result, dist.get('tarball'), dist['integrity']
        return redact(result)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, 'npm metadata unavailable') from None


def _verify_archive_identity(data, module, version):
    # Integrity verifies the registry's bytes, not their package identity.
    # Inspect only the bounded manifest; never extract or execute the archive.
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            count = 0
            expanded = 0
            manifest = None
            for member in archive:
                count += 1
                expanded += member.size
                if count > 20000 or expanded > 128 * 1024 * 1024:
                    raise ValueError('archive expansion budget exceeded')
                if member.name not in ('package/package.json', './package/package.json'):
                    continue
                if manifest is not None or not member.isfile() or not 0 < member.size <= 1024 * 1024:
                    raise ValueError('invalid package manifest')
                with archive.extractfile(member) as stream:
                    manifest = json.load(stream)
            if not isinstance(manifest, dict) or manifest.get('name') != module or manifest.get('version') != version:
                raise ValueError('package identity mismatch')
    except (OSError, EOFError, ValueError, TypeError, tarfile.TarError):
        raise HTTPException(502, 'npm archive package identity or structure invalid') from None


def npm_archive(module, version):
    metadata, url, integrity = npm_metadata(module, version, archive_info=True)
    if metadata['version'] != version or not isinstance(url, str):
        raise HTTPException(502, 'npm archive metadata mismatch')
    parsed = urlsplit(url)
    expected_path = '/' + module + '/-/' + module.rsplit('/', 1)[-1] + '-' + version + '.tgz'
    if (parsed.scheme != 'https' or parsed.netloc != 'registry.npmjs.org' or
            parsed.path != expected_path or parsed.query or parsed.fragment):
        raise HTTPException(502, 'Unexpected npm archive URL')
    match = re.fullmatch(r'sha512-([A-Za-z0-9+/]+={0,2})', integrity)
    if not match:
        raise HTTPException(502, 'SHA-512 npm integrity required')
    try:
        expected = base64.b64decode(match[1], validate=True)
        if len(expected) != 64:
            raise ValueError('digest length')
        data = bytearray()
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
            with client.stream('GET', url) as res:
                if res.status_code != 200:
                    raise HTTPException(502, 'npm archive download failed')
                for chunk in res.iter_bytes():
                    if len(data) + len(chunk) > 16 * 1024 * 1024:
                        raise HTTPException(502, 'npm archive exceeds size budget')
                    data.extend(chunk)
        if not hmac.compare_digest(hashlib.sha512(data).digest(), expected):
            raise HTTPException(502, 'npm archive integrity mismatch')
        _verify_archive_identity(data, module, version)
        return bytes(data)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, 'npm archive unavailable') from None


def module_update_info(cfg, request):
    if request.node_set is not None:
        raise HTTPException(422, 'Update metadata is available for modules, not node sets')
    try:
        installed = read_module(cfg, request)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return {'module': request.module, 'installed': None, 'latest': npm_metadata(request.module, 'latest'),
                'newer_stable_version': None, 'compatibility_verified': False, 'source': 'public npm registry',
                'note': 'Module absent from Admin API; no installed version or compatibility claim.'}
    version = installed.get('version') if isinstance(installed, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r'[0-9A-Za-z.+-]+', version) or '..' in version:
        raise HTTPException(502, 'Installed module version unavailable')
    local = npm_metadata(request.module, version)
    latest = npm_metadata(request.module, 'latest')
    if local['version'] != version:
        raise HTTPException(502, 'npm metadata did not match installed version')
    a, b = version, latest['version']
    stable = lambda v: re.fullmatch(r'\d+\.\d+\.\d+', v)
    newer = (tuple(map(int, b.split('.'))) > tuple(map(int, a.split('.')))) if stable(a) and stable(b) else None
    pending = installed.get('pending_version')
    if pending is not None and not exact_package_version(pending):
        raise HTTPException(502, 'Invalid pending Node-RED module version')
    return {'module': request.module, 'installed': local, 'latest': latest, 'newer_stable_version': newer,
            'pending_version': pending, 'restart_required': pending is not None,
            'compatibility_verified': False, 'source': 'public npm registry',
            'note': 'Declared requirements only; prerelease comparison and actual compatibility are not guaranteed.'}


def flow_digest(current):
    # Same canonical content digest as the local host probe; restart may change rev.
    return hashlib.sha256(json.dumps(sorted(current['flows'], key=lambda n: n['id']),
                                     sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def protected_package(module):
    return module == 'node-red' or module.startswith('@node-red/')


def exact_package_version(version):
    return isinstance(version, str) and len(version) <= 128 and bool(re.fullmatch(
        r'(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?(?:\+[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?', version))


def module_plan(cfg, request):
    if request.node_set is not None:
        raise HTTPException(422, 'Whole module required')
    module_path(request)
    current = snapshot(cfg)
    try:
        installed = read_module(cfg, request)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        installed = None
    types = set()
    known = False
    if installed is not None:
        sets = installed.get('nodes', [])
        known = isinstance(sets, list) and bool(sets) and all(isinstance(n, dict) and isinstance(n.get('types'), list) and all(isinstance(t, str) for t in n['types']) for n in sets)
        if known:
            types = {t for n in sets for t in n['types']}
    used = sorted(n['id'] for n in current['flows'] if n['type'] in types)
    pending = installed.get('pending_version') if installed else None
    if pending is not None and not exact_package_version(pending):
        raise HTTPException(502, 'Invalid pending Node-RED module version')
    result = {'module': request.module, 'rev': current['rev'], 'flow_digest': flow_digest(current),
            'installed': installed is not None, 'version': installed.get('version') if installed else None,
            'pending_version': pending, 'restart_required': pending is not None,
            'types_known': known, 'used_by': used,
            'remove_possible': bool(installed and known and types and not used and not pending and not protected_package(request.module)),
            'local_approval': cfg.get('package_approvals', {}).get(request.module, []) if isinstance(cfg.get('package_approvals'), dict) else [],
            'confirmed_plans_enabled': cfg.get('allow_confirmed_package_changes') is True and cfg.get('allow_write') is True,
            'executed': False}
    if request.target_version is not None:
        version = request.target_version
        if not exact_package_version(version):
            raise HTTPException(422, 'Exact npm version required; no tags or ranges')
        candidate = npm_metadata(request.module, version)
        if candidate['version'] != version:
            raise HTTPException(502, 'npm metadata did not match requested version')
        result.update(target=candidate, version_change_required=result['version'] != version,
                      compatibility_verified=False, versioned_execution_supported=not protected_package(request.module) and (not result['installed'] or result['remove_possible']))
    return result


def package_request(payload):
    """Strict input for the existing critical-plan transport; no paths or URLs."""
    if not isinstance(payload, dict) or payload.get('action') not in ('install', 'upgrade', 'remove'):
        raise HTTPException(422, 'Explicit package action required')
    action = payload['action']
    fields = {'action', 'module'} | ({'version'} if action != 'remove' else set())
    if set(payload) != fields or not isinstance(payload.get('module'), str) or len(payload['module']) > 214:
        raise HTTPException(422, 'Exact package name and action fields required')
    if action != 'remove' and not exact_package_version(payload['version']):
        raise HTTPException(422, 'Exact npm version required; no tags or ranges')
    req = NodeRedRequest(operation='module_' + action, module=payload['module'], target_version=payload.get('version'))
    module_path(req)
    if protected_package(req.module):
        raise HTTPException(403, 'Node-RED core packages are protected')
    return req


def validate_package_change(request, plan):
    action = request.operation.removeprefix('module_')
    if plan['rev'] != request.expected_rev:
        raise HTTPException(409, 'Flow revision changed')
    if plan.get('pending_version'):
        raise HTTPException(409, 'Package already has a pending upgrade; restart and verify before new changes')
    if action == 'install':
        if plan['installed'] or request.expected_version is not None:
            raise HTTPException(409, 'Install requires an absent module; upgrades are not implicit')
    elif not plan['remove_possible'] or not request.expected_version or plan['version'] != request.expected_version:
        raise HTTPException(409, 'Package change requires unused known types and matching installed version')
    if action == 'upgrade' and (not exact_package_version(request.target_version) or request.target_version == plan['version']):
        raise HTTPException(422, 'Upgrade requires a different exact target version')


def package_policy_binding(cfg):
    if cfg.get('allow_write') is not True or cfg.get('allow_confirmed_package_changes') is not True:
        raise HTTPException(403, 'Confirmed package plans are not enabled in HA MCP Forge Settings' if instance_settings.get('FORGE_DEPLOYMENT_KIND') == 'native' else 'Confirmed package plans not enabled locally; use ha-gpt nodered-package-policy enable')
    # Bind to the configured endpoint, without revealing local credentials.
    return hashlib.sha256(json.dumps([cfg['url'], cfg.get('username')], separators=(',', ':')).encode()).hexdigest()


def prepare_package_change(cfg, payload):
    binding = package_policy_binding(cfg)
    req = package_request(payload)
    plan = module_plan(cfg, req)
    req = req.model_copy(update={'expected_rev': plan['rev'], 'expected_version': plan['version']})
    validate_package_change(req, plan)
    # The approval binds public registry archive identity and contents. Native
    # npm itself resolves/downloads the named version; that separate fetch is
    # not independently attested by our archive check.
    archive_digest = hashlib.sha256(npm_archive(req.module, req.target_version)).hexdigest() if req.target_version else None
    return {'package': plan, 'config_binding': binding, 'registry_archive_sha256': archive_digest,
            'requires_full_backup': True, 'requires_nodered_code': req.operation != 'module_remove',
            'restart_may_be_required': req.operation in ('module_install', 'module_upgrade'), 'compatibility_verified': False}


def change_package(cfg, request, root, backup, audit, *, approved_plan=None):
    # approved_plan is an internal, consumed critical-plan capability. It is
    # never accepted from NodeRedRequest or any public JSON body.
    module_path(request)
    if protected_package(request.module):
        raise HTTPException(403, 'Node-RED core packages are protected')
    if request.target_version is not None and request.operation not in ('module_install', 'module_upgrade'):
        raise HTTPException(422, 'Target version is only supported for installation or upgrade')
    action = {'module_install': 'install', 'module_remove': 'remove', 'module_upgrade': 'upgrade'}[request.operation]
    if request.rollback_on_rejection:
        raise HTTPException(422, 'Native upgrades do not remove the old module; automatic archive rollback is no longer supported')
    if approved_plan is None:
        approvals = cfg.get('package_approvals', {})
        allowed = approvals.get(request.module, []) if isinstance(approvals, dict) else []
        if not isinstance(allowed, list) or action not in allowed:
            raise HTTPException(403, 'Exact local package approval or a consumed critical package plan required')
    elif package_policy_binding(cfg) != approved_plan['config_binding']:
        raise HTTPException(409, 'Node-RED package policy or endpoint changed')
    if not request.confirm_write or not request.expected_rev or request.node_set is not None:
        raise HTTPException(422, 'Confirmation and current flow revision required')
    with LOCK:
        plan = module_plan(cfg, request)
        validate_package_change(request, plan)
        if approved_plan is not None and plan != approved_plan['package']:
            raise HTTPException(409, 'Package or flow plan changed; prepare again')
        archive = npm_archive(request.module, request.target_version) if request.target_version is not None else None
        archive_digest = hashlib.sha256(archive).hexdigest() if archive is not None else None
        if approved_plan is not None and archive_digest != approved_plan['registry_archive_sha256']:
            raise HTTPException(409, 'Registry package changed; prepare again')
        fresh = module_plan(cfg, request)
        if fresh != plan:
            raise HTTPException(409, 'Package or usage changed during preparation')
        current = snapshot(cfg)
        if current['rev'] != plan['rev'] or (plan.get('flow_digest') is not None and flow_digest(current) != plan['flow_digest']):
            raise HTTPException(409, 'Flow revision or content changed')
        saved = backup('nodered', 'package', {'plan': plan, 'snapshot': current})
        details = {'backup': str(saved.relative_to(root)), 'before_rev': current['rev'], 'flow_digest': flow_digest(current),
                   'action': action, 'previous_version': plan['version'], 'target_version': request.target_version,
                   'registry_archive_sha256': archive_digest, 'transport': 'native_admin_api'}
        audit('nodered_package', request.module, 'dispatching', details, durable=True)
        try:
            if action == 'remove':
                result = call(cfg, 'DELETE', path=module_path(request), allow_empty=True)
            else:
                payload = {'module': request.module}
                if request.target_version is not None:
                    payload['version'] = request.target_version
                # Native installer appends @version; native upgrades stage the
                # replacement without uninstalling the running module first.
                result = call(cfg, 'POST', payload, path='/nodes')
            after = module_plan(cfg, request)
            if after['rev'] != current['rev'] or snapshot(cfg) != current:
                raise HTTPException(502, 'Package changed but flow verification failed; inspect runtime before retrying')
            if after['installed'] != (action != 'remove') or (action != 'remove' and not after['version']):
                raise HTTPException(502, 'Package verification failed; inspect runtime before retrying')
            pending = after.get('pending_version')
            if pending is not None:
                if (action != 'upgrade' or pending != request.target_version or after['version'] != plan['version']
                        or not isinstance(result, dict) or result.get('pending_version') != pending):
                    raise HTTPException(502, 'Unexpected pending package version; inspect runtime before retrying')
                details['pending_version'] = pending
                event = audit('nodered_package', request.module, 'restart_required', details, durable=True)
                return {'status': 'restart_required', 'verified': False, 'staging_verified': True, 'flows_verified': True,
                        'module': request.module, 'installed': True, 'version': after['version'], 'pending_version': pending,
                        'restart_required': True, 'flow_digest': details['flow_digest'], 'backup': details['backup'],
                        'audit_event_id': event['event_id'], 'note': 'Restart Node-RED separately; verify active version and flow_digest with module_plan.'}
            if isinstance(result, dict) and result.get('pending_version'):
                raise HTTPException(502, 'Native upgrade reported pending but readback did not confirm it; inspect before retrying')
            if request.target_version is not None and after['version'] != request.target_version:
                # A successful native POST and an independently discovered
                # module prove an install occurred, not which bytes/version
                # are active. Node-RED can retain old registry information
                # after uninstall/reinstall until its process restarts.
                # Never turn the discrepancy into a verified install, fake a
                # pending_version, retry npm, or claim the requested version
                # is on disk. A wrong actual version is still possible.
                if (action == 'install' and isinstance(result, dict)
                        and exact_package_version(after['version']) and after.get('types_known')
                        and not after.get('used_by') and result.get('name', request.module) == request.module
                        and result.get('id', request.module) == request.module):
                    details['reported_version'] = after['version']
                    event = audit('nodered_package', request.module, 'verification_required', details, durable=True)
                    return {'status': 'restart_required', 'verified': False, 'staging_verified': False,
                            'flows_verified': True, 'module': request.module, 'installed': True,
                            'version': after['version'], 'requested_version': request.target_version,
                            'pending_version': None, 'restart_required': True,
                            'verification_reason': 'installed_version_mismatch',
                            'flow_digest': details['flow_digest'], 'backup': details['backup'],
                            'audit_event_id': event['event_id'],
                            'note': 'Native install accepted but active version differs; requested on-disk version not verified. Do not repeat installation. Restart separately, then verify requested version and flow_digest with module_plan.'}
                raise HTTPException(502, 'Installed version mismatch; inspect runtime before retrying')
            event = audit('nodered_package', request.module, 'success', details, durable=True)
            return {'verified': True, 'flows_verified': True, 'module': request.module, 'installed': after['installed'],
                    'version': after['version'], 'restart_required': False, 'flow_digest': details['flow_digest'],
                    'backup': details['backup'], 'audit_event_id': event['event_id']}
        except Exception as exc:
            audit('nodered_package', request.module, 'failed', details, error=exc, durable=True)
            raise


def execute_package_change(payload, approved_plan, root, backup, audit):
    cfg = settings(root)
    req = package_request(payload)
    before = approved_plan['package']
    req = req.model_copy(update={'expected_rev': before['rev'], 'expected_version': before['version'], 'confirm_write': True})
    return change_package(cfg, req, root, backup, audit, approved_plan=approved_plan)


def copy_plan(current, request, cfg):
    if not request.expected_rev or request.expected_rev != current['rev']:
        raise HTTPException(409, 'Current flow revision required')
    by_id = index(current['flows'])
    target = by_id.get(request.destination_flow)
    if not target or target['type'] not in ('tab', 'subflow'):
        raise HTTPException(422, 'Existing destination tab or subflow required')
    selected = set(request.node_ids)
    if not selected or len(selected) != len(request.node_ids) or not selected <= by_id.keys():
        raise HTTPException(422, 'Select unique existing nodes')
    if any(by_id[i]['type'] in ('tab', 'subflow', 'exec') or not by_id[i].get('z') for i in selected):
        raise HTTPException(422, 'Copy plan supports workspace nodes/groups, not tabs, definitions, global configs or shell nodes')
    mapping = {i: uuid.uuid4().hex for i in sorted(selected)}
    if set(mapping.values()) & by_id.keys() or len(set(mapping.values())) != len(mapping):
        raise HTTPException(409, 'Generated ID conflict; request another plan')
    def remap(value):
        if isinstance(value, dict):
            return {k: remap(v) for k, v in value.items()}
        if isinstance(value, list):
            return [remap(v) for v in value]
        if isinstance(value, str):
            return mapping.get(value, value)
        return value
    copies = []
    omitted = []
    secrets = secret_values(cfg)
    for node in current['flows']:
        if node['id'] not in selected:
            continue
        # Never copy local credentials or redacted placeholders into new nodes.
        if redact(node, secrets) != node:
            raise HTTPException(422, 'Selected node contains sensitive configuration; copy locally')
        reject_secrets(node)
        new = remap(node)
        new['z'] = request.destination_flow
        for field in ('links', 'nodes'):
            if isinstance(node.get(field), list):
                new[field] = [mapping[v] for v in node[field] if isinstance(v, str) and v in selected]
                if len(new[field]) != len(node[field]):
                    omitted.append({'id': node['id'], 'field': field})
        if 'wires' in node:
            if not isinstance(node['wires'], list) or any(not isinstance(g, list) or any(not isinstance(v, str) for v in g) for g in node['wires']):
                raise HTTPException(422, 'Invalid source wires')
            new['wires'] = [[mapping[v] for v in group if v in selected] for group in node['wires']]
            if sum(map(len, new['wires'])) != sum(map(len, node['wires'])):
                omitted.append({'id': node['id'], 'field': 'wires'})
        if not isinstance(node.get('g'), str) or node.get('g') not in selected:
            new.pop('g', None)
        # Never start copies automatically on import; caller explicitly enables
        # them later. Groups are layout-only and do not have a disabled flag.
        if new['type'] != 'group':
            new['d'] = True
        copies.append(new)
    patched(current['flows'], NodeRedRequest(operation='patch', additions=copies))
    return {'rev': current['rev'], 'id_map': mapping, 'additions': copies,
            'omitted_external_connections': omitted, 'executed': False,
            'note': 'Apply additions with expected_rev and confirm_write; copied nodes start disabled. Existing config references are not duplicated.'}


def change_runtime(cfg, request, root, backup, audit):
    if cfg.get('allow_runtime_control') is not True:
        raise HTTPException(403, 'Global runtime control must be enabled locally')
    if not request.confirm_write or not request.expected_rev or not request.expected_state or not request.runtime_state:
        raise HTTPException(422, 'Confirmation, expected revision, current and desired state required')
    with LOCK:
        current = snapshot(cfg)
        if current['rev'] != request.expected_rev:
            raise HTTPException(409, 'Node-RED revision changed; read again')
        state = native_read(cfg, NodeRedRequest(operation='runtime_state'))['state']
        if state != request.expected_state:
            raise HTTPException(409, 'Runtime state changed; read again')
        if state == request.runtime_state:
            return {'verified': True, 'changed': False, 'state': state}
        saved = backup('nodered', 'runtime', {'snapshot': current, 'state': state})
        details = {'backup': str(saved.relative_to(root)), 'before_rev': current['rev'],
                   'before_state': state, 'state': request.runtime_state}
        audit('nodered_runtime_control', 'runtime', 'dispatching', details, durable=True)
        try:
            call(cfg, 'POST', {'state': request.runtime_state}, path='/flows/state', form=True)
            if native_read(cfg, NodeRedRequest(operation='runtime_state'))['state'] != request.runtime_state:
                raise HTTPException(502, 'Runtime state verification mismatch; verify locally before retrying')
            event = audit('nodered_runtime_control', 'runtime', 'success', details, durable=True)
            return {'verified': True, 'changed': True, 'state': request.runtime_state,
                    'backup': details['backup'], 'audit_event_id': event['event_id']}
        except Exception as exc:
            audit('nodered_runtime_control', 'runtime', 'failed', details, error=exc, durable=True)
            raise


def test_inject(cfg, request, root, backup, audit):
    # The editor's inject route is not a generic message-injection interface.
    # Only an explicitly locally approved *revision* can be used, because
    # arbitrary flows may cause external side effects. No custom payload.
    if not request.confirm_write or not request.expected_rev or not request.node_id or not re.fullmatch(r'[A-Za-z0-9_.-]+', request.node_id):
        raise HTTPException(422, 'Confirmation, current revision and exact inject node ID required')
    allowed = cfg.get('test_inject_revisions', {})
    if not isinstance(allowed, dict) or allowed.get(request.node_id) != request.expected_rev:
        raise HTTPException(403, 'Inject node and exact flow revision must be approved locally')
    with LOCK:
        current = snapshot(cfg)
        if current['rev'] != request.expected_rev:
            raise HTTPException(409, 'Node-RED revision changed; renew local approval')
        nodes = index(current['flows'])
        node = nodes.get(request.node_id)
        if not node or node['type'] != 'inject' or node.get('d') is True or nodes.get(node.get('z'), {}).get('disabled') is True:
            raise HTTPException(422, 'An enabled inject node in an enabled flow is required')
        details = {'rev': current['rev'], 'node_id': request.node_id}
        audit('nodered_test_inject', request.node_id, 'dispatching', details, durable=True)
        try:
            call(cfg, 'POST', {}, path='/inject/' + quote(request.node_id, safe=''), allow_empty=True)
            event = audit('nodered_test_inject', request.node_id, 'success', details, durable=True)
            # Accepted is not proof of downstream action. Observe separately.
            return {'accepted': True, 'verified': False, 'audit_event_id': event['event_id'],
                    'note': 'Inject acknowledged; downstream execution is not proven. Observe the target debug node.'}
        except Exception as exc:
            audit('nodered_test_inject', request.node_id, 'failed', details, error=exc, durable=True)
            raise


def alexa_devices(cfg, request):
    if request.offset and not request.expected_rev:
        raise HTTPException(422, 'Alexa inventory continuation requires inventory_revision as expected_rev')
    current = snapshot(cfg)
    accounts = [n for n in current['flows'] if n.get('type') == 'alexa-home-conf']
    if request.node_id:
        accounts = [n for n in accounts if n.get('id') == request.node_id]
        if not accounts:
            raise HTTPException(404, 'Unknown deployed Alexa account configuration')
    if len(accounts) > 3:
        raise HTTPException(422, 'Select one Alexa account by config node ID')
    results = []
    for account in accounts:
        aid = account['id']
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', aid) or aid in {'.', '..'}:
            raise HTTPException(422, 'Invalid Alexa account ID')
        # The upstream Editor's POST triggers asynchronous provider retrieval
        # and GET returns only a process-local cache. Observe the cache before
        # and after ONE refresh; do not claim freshness for unchanged data.
        def inventory():
            raw = call(cfg, 'GET', path='/alexa-home/devices/' + aid)
            if not isinstance(raw, (dict, list)):
                raise HTTPException(502, 'Invalid Alexa device inventory')
            devices = []
            seen = set()
            for row in (raw.values() if isinstance(raw, dict) else raw):
                if not isinstance(row, dict):
                    continue
                ident, name = row.get('applianceId'), row.get('friendlyName')
                if type(ident) not in (str, int) or not isinstance(name, str) or not name or len(name) > 256 or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', str(ident)) or str(ident) in seen:
                    continue
                seen.add(str(ident))
                devices.append({'device_id': str(ident), 'name': redact(name, secret_values(cfg)),
                    'flow_node_ids': [n['id'] for n in current['flows'] if n.get('type') == 'alexa-home' and n.get('conf') == aid and str(n.get('device')) == str(ident)]})
            return devices
        def fingerprint(rows):
            return sorted((row['device_id'], row['name']) for row in rows)
        try:
            if request.offset:
                devices=inventory()
                observation='cache_read_without_refresh'
            else:
                try:
                    baseline = inventory()
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                    baseline = None
                call(cfg, 'POST', path='/alexa-home/refresh/' + aid, allow_empty=True)
                devices = None
                observation = 'not_observed'
                for pause in (3, 1, 2):
                    time.sleep(pause)
                    try:
                        devices = inventory()
                    except HTTPException as exc:
                        if exc.status_code != 404:
                            raise
                        continue
                    if baseline is None or fingerprint(devices) != fingerprint(baseline):
                        observation = 'cache_appeared_or_changed_after_refresh'
                        break
                    observation = 'cache_unchanged_freshness_unknown'
                if devices is None:
                    raise HTTPException(404, 'Alexa device cache not yet available')
            devices.sort(key=lambda row:row['device_id'])
            results.append({'account_node_id': aid, 'status': 'ok', 'devices': devices, 'cache_observation': observation, 'provider_freshness_verified': False})
        except HTTPException as exc:
            results.append({'account_node_id': aid, 'status': 'unavailable', 'http_status': exc.status_code, 'devices': []})
    # Token-efficient deterministic pages. Bind the revision to both the
    # actual cached device data and deployed flow mappings; do not trigger a
    # second asynchronous provider refresh merely to continue a page.
    results.sort(key=lambda row:row['account_node_id'])
    revision_rows=[{k:row[k] for k in ('account_node_id','status','devices')} for row in results]
    query=(request.query or '').strip().casefold()
    inventory_revision=hashlib.sha256(json.dumps({'rev':current['rev'],'accounts':revision_rows,'query':query},sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    if request.offset and request.expected_rev!=inventory_revision:
        raise HTTPException(409, 'Alexa device inventory or query changed; start at offset zero')
    flat=[];total_devices=0
    for row in results:
        devices=row['devices'];row['device_count']=len(devices);total_devices+=len(devices)
        matching=[d for d in devices if not query or query in d['device_id'].casefold() or query in d['name'].casefold()]
        row['matched_count']=len(matching);flat.extend((row,d) for d in matching);row['devices']=[]
    if request.offset>len(flat):raise HTTPException(422,'Offset exceeds Alexa inventory results')
    end=min(len(flat),request.offset+min(request.limit or 100,500))
    for row,device in flat[request.offset:end]:row['devices'].append(device)
    return {'status': 'ok' if accounts and all(x['status'] == 'ok' for x in results) else 'incomplete',
            'accounts': results, 'total_devices':total_devices,'total_matched':len(flat),'returned_devices':end-request.offset,
            'next_offset':end if end<len(flat) else None,'inventory_revision':inventory_revision,
            'refresh_confirmation': 'cache continuation without provider refresh; freshness not guaranteed' if request.offset else 'provider refresh asynchronous; cache freshness not guaranteed', 'rev': current['rev']}


def runtime_logs(cfg, request, root):
    """Read an explicitly captured host-side snapshot, never a caller path."""
    path = root.parent / 'nodered-runtime-logs.json'
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {'status': 'not_captured', 'rows': [], 'coverage_complete': False,
                'note': 'Host log synchronization is unavailable in this native setup; configure a supported log source.' if instance_settings.get('FORGE_DEPLOYMENT_KIND') == 'native' else 'Run ha-gpt nodered-logs-sync on the host first.'}
    except OSError:
        raise HTTPException(503, 'Unsafe or unavailable runtime log snapshot') from None
    try:
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES or info.st_mode & 0o077:
                raise ValueError('unsafe snapshot')
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('oversized snapshot')
        data = json.loads(raw)
        if data['url'] != cfg['url'] or not re.fullmatch(r'[a-f0-9]{64}', data['container_id']):
            raise ValueError('wrong instance')
        rows = data['rows']
        if not isinstance(rows, list) or len(rows) > 10000:
            raise ValueError('invalid rows')
        if any(not isinstance(row, dict) or set(row) not in ({'timestamp', 'level'}, {'timestamp', 'level', 'message'}) or ('message' in row and (not isinstance(row['message'], str) or len(row['message']) > 1024)) or
               not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z', row['timestamp']) or
               row['level'] not in {'info','warn','error','debug','trace','fatal','unknown'} for row in rows):
            raise ValueError('invalid rows')
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+00:00', data['collected_at']):
            raise ValueError('invalid capture time')
        if type(data['unparsed_lines']) is not int or data['unparsed_lines'] < 0 or type(data['requested_lines']) is not int or not 1 <= data['requested_lines'] <= 10000:
            raise ValueError('invalid capture metadata')
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(503, 'Invalid or mismatched runtime log snapshot; capture again locally') from None
    rev = hashlib.sha256(raw).hexdigest()
    expose = request.include_values and cfg.get('allow_log_messages') is True and data.get('messages_captured') is True
    if request.include_values and not expose:
        raise HTTPException(403, 'Runtime log text requires local opt-in and a fresh snapshot')
    if not expose:
        rows = [{k: v for k, v in row.items() if k != 'message'} for row in rows]
    else:
        rows = [redact(row, secret_values(cfg)) for row in rows]
        rev = hashlib.sha256((rev + ':messages').encode()).hexdigest()
    # Keep nanosecond precision in Docker timestamps for exact half-open windows.
    def log_time(value):
        match = re.fullmatch(r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z', value)
        if not match:
            raise ValueError('UTC timestamp required')
        stamp = datetime.fromisoformat(match.group(1)).replace(tzinfo=timezone.utc)
        return (stamp, int((match.group(2) or '').ljust(9, '0')))
    try:
        start = log_time(request.log_start) if request.log_start is not None else None
        stop = log_time(request.log_end) if request.log_end is not None else None
        if start is not None and stop is not None and start >= stop:
            raise ValueError('invalid window')
    except (ValueError, TypeError):
        raise HTTPException(422, 'Use an increasing UTC log window with Z timestamps') from None
    captured_total = len(rows)
    try:
        rows = [row for row in rows if (not request.log_levels or row['level'] in request.log_levels)
                and (start is None or log_time(row['timestamp']) >= start)
                and (stop is None or log_time(row['timestamp']) < stop)]
    except (ValueError, TypeError):
        raise HTTPException(503, 'Invalid runtime log timestamp') from None
    # Bind filtered pagination to the exact filters as well as the snapshot.
    # Keep existing unfiltered revisions backward compatible.
    if request.log_levels or start is not None or stop is not None:
        rev = hashlib.sha256((rev + json.dumps([sorted(set(request.log_levels)), request.log_start, request.log_end])).encode()).hexdigest()
    if (request.offset and not request.expected_rev) or (request.expected_rev and request.expected_rev != rev):
        raise HTTPException(409, 'Log snapshot or filter revision changed; restart read')
    end = min(len(rows), request.offset + min(request.limit or 1000, 1000))
    return {'status': 'ok', 'rev': rev, 'rows': rows[request.offset:end], 'total': len(rows), 'captured_total': captured_total,
            'next_offset': end if end < len(rows) else None, 'collected_at': data['collected_at'],
            'requested_lines': data['requested_lines'], 'unparsed_lines': data['unparsed_lines'],
            'coverage_complete': False, 'messages_exposed': expose, 'source': 'local_docker_log_snapshot'}


def native_log_file(config_root):
    """Fixed optional read-only log file, never a caller-controlled path."""
    root=Path(config_root)
    path=root/"nodered"/"log"/"node-red.log"
    if not path.exists():return None
    if path.resolve()!=path:raise HTTPException(503,"Unsafe Node-RED log path")
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):raise ValueError("not a regular file")
            start=max(0,info.st_size-256*1024);stream.seek(start);data=stream.read(256*1024)
        if start:
            data=data.split(b"\n",1)[-1] if b"\n" in data else b""
        return data.decode("utf-8",errors="replace")
    except (OSError,ValueError):raise HTTPException(503,"Node-RED native log unavailable") from None


def native_log_rows(cfg,request,raw,source):
    """Bounded recent window; no fabricated timestamps or log completeness."""
    if request.include_values and cfg.get("allow_log_messages") is not True:
        raise HTTPException(403,"Runtime log text requires local opt-in")
    if len(raw.encode("utf-8"))>2*1024*1024:raise HTTPException(413,"Node-RED log window too large")
    levels={"info","warn","error","debug","trace","fatal"}
    rows=[]
    for line in raw.splitlines()[-1000:]:
        stamp=None
        try:
            item=json.loads(line)
            if isinstance(item,dict) and isinstance(item.get("log"),str):
                line=item["log"].rstrip();stamp=item.get("time")
        except ValueError:pass
        match=re.search(r"\[(info|warn|error|debug|trace|fatal)\]",line,re.I)
        level=match.group(1).lower() if match else "unknown"
        if not stamp:
            match=re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+",line)
            if match:stamp=match.group(1)
        if not isinstance(stamp,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z",stamp):stamp=None
        message=re.sub(r"\x1b\[[0-9;]*m","",line)[:1024]
        row={"timestamp":stamp,"level":level}
        if request.include_values:row["message"]=redact(message,secret_values(cfg))
        rows.append(row)
    if request.log_start or request.log_end:
        # Logs without an unambiguous UTC timestamp cannot answer exact time queries.
        if any(row["timestamp"] is None for row in rows):raise HTTPException(422,"This log source does not carry complete UTC timestamps; use level and page filters")
        try:
            def utc(s):
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z",s):raise ValueError("UTC required")
                match=re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z",s)
                return (datetime.fromisoformat(match.group(1)).replace(tzinfo=timezone.utc),int((match.group(2) or "").ljust(9,"0")))
            begin=utc(request.log_start) if request.log_start else None
            end=utc(request.log_end) if request.log_end else None
            if begin and end and begin>=end:raise ValueError
            rows=[r for r in rows if (not begin or utc(r["timestamp"])>=begin) and (not end or utc(r["timestamp"])<end)]
        except (ValueError,TypeError):raise HTTPException(422,"Use an increasing UTC log window") from None
    if request.log_levels:rows=[r for r in rows if r["level"] in request.log_levels]
    rev=hashlib.sha256(json.dumps([source,rows,request.log_levels,request.log_start,request.log_end,request.include_values],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if (request.offset and not request.expected_rev) or (request.expected_rev and request.expected_rev!=rev):raise HTTPException(409,"Log window changed; restart read")
    end=min(len(rows),request.offset+min(request.limit or 100,500))
    return {"status":"ok","source":source,"rev":rev,"rows":rows[request.offset:end],"total":len(rows),"next_offset":end if end<len(rows) else None,"coverage_complete":False,"messages_exposed":request.include_values,
            "note":"Recent bounded window; null timestamps mean the source does not supply an unambiguous UTC timestamp."}


def context_status(cfg):
    """Fixed admin endpoint from the installed HA WebSocket node package."""
    raw=call(cfg,"GET",path="/homeassistant/storage")
    if not isinstance(raw,dict):raise HTTPException(502,"Invalid Node-RED context status")
    result={}
    for key in ("stores","persistentStores","confirmableStores","acknowledgedStores"):
        values=raw.get(key,[])
        if not isinstance(values,list) or len(values)>64 or any(not isinstance(v,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",v) for v in values):
            raise HTTPException(502,"Invalid context store inventory")
        result[key]=values
    for key in ("defaultStore","selectedStore"):
        value=raw.get(key)
        if value is not None and value not in result["stores"]:raise HTTPException(502,"Invalid selected context store")
        result[key]=value
    for key in ("ready","failed","legacyImported","migrationPending","persistenceConfirmed","persistenceAcknowledged","migrationNotificationPending"):
        value=raw.get(key)
        if type(value) is not bool:raise HTTPException(502,"Incomplete context migration status")
        result[key]=value
    if not set(result["persistentStores"])<=set(result["stores"]):raise HTTPException(502,"Invalid persistent store inventory")
    result["rev"]=hashlib.sha256(json.dumps(result,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return result


def context_persistent(cfg,request,root,backup,audit):
    if not request.confirm_write or not request.expected_rev or not request.context_store or not request.context_source:
        raise HTTPException(422,"Explicit context revision, persistent store and confirmation required")
    with LOCK:
        before=context_status(cfg)
        if request.expected_rev!=before["rev"] or request.context_source!=before["selectedStore"]:raise HTTPException(409,"Context store status changed; read again")
        target=request.context_store
        if target not in before["persistentStores"]:raise HTTPException(422,"Select an existing persistent context store")
        if not before["ready"] or before["failed"] or before["migrationPending"]:
            raise HTTPException(409,"Context storage is unavailable or migration is pending")
        if target==before["selectedStore"] and before["persistenceConfirmed"]:
            return {"verified":True,"changed":False,"context":before}
        # Only metadata is backed up; the upstream package owns migration of its
        # context values. No runtime values, Node-RED settings.js, or shell access.
        saved=backup("nodered","context-store",before);os.chmod(saved,0o600)
        details={"before":before["selectedStore"],"target":target,"backup":str(saved.relative_to(root))}
        audit("nodered_context_store",target,"dispatching",details,durable=True)
        try:
            call(cfg,"POST",{"store":target},path="/homeassistant/storage")
            after=context_status(cfg)
            if after["selectedStore"]!=target or not after["ready"] or after["failed"] or after["migrationPending"] or not after["persistenceConfirmed"]:
                raise HTTPException(502,"Context migration not confirmed; inspect status before any retry")
            event=audit("nodered_context_store",target,"success",details,durable=True)
            return {"verified":True,"changed":True,"context":after,"audit_event_id":event["event_id"],"backup":details["backup"]}
        except Exception as exc:
            audit("nodered_context_store",target,"failed",details,error=exc,durable=True)
            raise

def manage(request, root, backup, audit):
    if request.operation!='list' and (request.query is not None or request.flow_id is not None):
        raise HTTPException(422,'query and flow_id are supported only for Node-RED list')
    if request.operation == 'capabilities':
        configured = (root.parent / 'nodered.json').is_file()
        local = settings(root) if configured else {}
        return {'configured': configured, 'write_enabled': local.get('allow_write') is True, 'runtime_control_enabled': local.get('allow_runtime_control') is True, 'full_debug_payload_enabled': local.get('allow_debug_payload') is True, 'log_messages_enabled': local.get('allow_log_messages') is True, 'local_test_approval_required': True, 'confirmed_package_plans_enabled': local.get('allow_write') is True and local.get('allow_confirmed_package_changes') is True, 'package_confirmation': {'tool': 'ha_integration', 'domain': 'nodered', 'prepare': '@critical_prepare', 'execute': '@critical_execute', 'local_policy': 'ha-gpt nodered-package-policy enable'}, 'operations': sorted(READ_OPERATIONS | {'patch', 'module_enable', 'runtime_control', 'test_inject', 'module_install', 'module_remove', 'module_upgrade', 'context_persistent'}), 'deployment': 'nodes', 'deployment_modes': ['nodes', 'flows'], 'blocked': ['delete_tab', 'delete_subflow', 'empty_flow', 'full_deploy', 'shell', 'unapproved_packages', 'implicit_upgrade'], 'requires_revision': True, 'credentials_local_only': True}
    cfg = settings(root)
    if request.operation == 'context_status':
        return context_status(cfg)
    if request.operation == 'runtime_logs':
        return runtime_logs(cfg, request, root)
    if request.operation == 'alexa_devices':
        return alexa_devices(cfg, request)
    if request.operation == 'observe':
        return observe(cfg, request)
    if request.operation == 'module_plan':
        return module_plan(cfg, request)
    if request.operation == 'module_update_info':
        return module_update_info(cfg, request)
    if request.operation in ('modules', 'module', 'settings', 'diagnostics', 'runtime_state'):
        return native_read(cfg, request)
    if request.operation in READ_OPERATIONS:
        current = snapshot(cfg)
        if request.operation == 'copy_plan':
            return copy_plan(current, request, cfg)
        if request.operation == 'preview':
            if not request.expected_rev or request.expected_rev != current['rev']:
                raise HTTPException(409, 'Current flow revision required')
            candidate = patched(current['flows'], request)
            before, after = index(current['flows']), index(candidate)
            return {'rev': current['rev'], 'added': sorted(after.keys() - before.keys()),
                    'removed': sorted(before.keys() - after.keys()),
                    'updated': sorted(k for k in before.keys() & after.keys() if before[k] != after[k]),
                    'deployment': request.deployment, 'executed': False}
        if request.operation == 'export':
            if request.expected_rev is not None and request.expected_rev != current['rev']:
                raise HTTPException(409, 'Node-RED revision changed; restart export')
            nodes = current['flows']
            if request.node_id:
                parent = index(nodes).get(request.node_id)
                if parent is None or parent['type'] not in ('tab', 'subflow'):
                    raise HTTPException(404, 'Unknown tab or subflow')
                nodes = [n for n in nodes if n['id'] == request.node_id or n.get('z') == request.node_id]
            end = request.offset + request.limit if request.limit is not None else len(nodes)
            page = redact(nodes[request.offset:end], secret_values(cfg))
            next_offset = request.offset + len(page)
            return {'rev': current['rev'], 'flows': page, 'total': len(nodes), 'offset': request.offset,
                    'next_offset': next_offset if next_offset < len(nodes) else None,
                    'redacted': True, 'scope': 'selected' if request.node_id else 'all',
                    'note': 'Selected exports omit external dependencies; credentials are not exportable.'}

        with _TOKEN_LOCK:
            cached = _TOKEN_CACHE.get(_credential_key(cfg))
        secrets = (cfg.get('token'), cfg.get('password'), cached[0] if cached else None, instance_settings.get('HA_TOKEN'), instance_settings.get('API_KEY'), instance_settings.get('MCP_OAUTH_LOGIN_SECRET'), instance_settings.get('MCP_FORGE_NATIVE_KEY'))
        if request.operation == 'get':
            if request.expected_rev is not None and request.expected_rev != current['rev']:
                raise HTTPException(409, 'Node-RED revision changed; read again')
            node = index(current['flows']).get(request.node_id)
            if node is None:
                raise HTTPException(404, 'Unknown node')
            return {'rev': current['rev'], 'node': redact(node, secrets)}
        # Compact inventory; callers retrieve individual nodes as needed.
        nodes = current['flows']
        unfiltered_count=len(nodes)
        if request.flow_id is not None:
            parent=index(nodes).get(request.flow_id)
            if not parent or parent['type'] not in ('tab','subflow'):
                raise HTTPException(404,'Unknown flow or subflow')
            nodes=[n for n in nodes if n['id']==request.flow_id or n.get('z')==request.flow_id]
        if request.query:
            q=request.query.casefold()
            nodes=[n for n in nodes if any(q in str(n.get(k,'')).casefold() for k in ('id','type','name','label'))]
        if request.expected_rev is not None and request.expected_rev != current['rev']:
            raise HTTPException(409, 'Node-RED revision changed; restart list read')
        end = request.offset + (request.limit or 100)
        selected = redact([{k: n[k] for k in ('id', 'type', 'z', 'g', 'name', 'label', 'wires') if k in n}
                           for n in nodes[request.offset:end]], secrets)
        next_offset = request.offset + len(selected)
        return {'rev': current['rev'], 'total': len(nodes), 'unfiltered_total':unfiltered_count, 'offset': request.offset,
                'nodes': selected, 'returned': len(selected),
                'next_offset': next_offset if next_offset < len(nodes) else None}
    if cfg.get('allow_write') is not True:
        raise HTTPException(403, 'Node-RED write access has not been enabled locally')
    if request.operation == 'context_persistent':
        return context_persistent(cfg,request,root,backup,audit)
    if request.operation in ('module_install', 'module_remove', 'module_upgrade'):
        return change_package(cfg, request, root, backup, audit)
    if request.operation == 'module_enable':
        return change_module(cfg, request, root, backup, audit)
    if request.operation == 'runtime_control':
        return change_runtime(cfg, request, root, backup, audit)
    if request.operation == 'test_inject':
        return test_inject(cfg, request, root, backup, audit)
    if not request.confirm_write or not request.expected_rev or not (request.updates or request.additions or request.removals or request.unset):
        raise HTTPException(422, 'Explicit confirm_write, expected_rev and changes required')
    with LOCK:
        current = snapshot(cfg)
        if current['rev'] != request.expected_rev:
            raise HTTPException(409, 'Node-RED revision conflict; read again')
        candidate = patched(current['flows'], request)
        if candidate == current['flows']:
            return {'verified': True, 'changed': False, 'rev': current['rev']}
        saved = backup('nodered', 'flows', current)
        os.chmod(saved, 0o600)
        details = {'backup': str(saved.relative_to(root)), 'before_rev': current['rev']}
        audit('nodered_patch', 'flows', 'dispatching', details, durable=True)
        try:
            deployed = call(cfg, 'POST', {'rev': current['rev'], 'flows': candidate}, deployment=request.deployment)
            actual = snapshot(cfg)
            if not isinstance(deployed, dict) or deployed.get('rev') != actual['rev'] or index(actual['flows']) != index(candidate):
                raise HTTPException(502, 'Node-RED verification mismatch; inspect local backup before retry')
            event = audit('nodered_patch', 'flows', 'success', {**details, 'after_rev': actual['rev']}, durable=True)
            return {'verified': True, 'rev': actual['rev'], 'backup': str(saved.relative_to(root)), 'audit_event_id': event['event_id']}
        except Exception as exc:
            audit('nodered_patch', 'flows', 'failed', details, error=exc, durable=True)
            raise
