"""MCP wire compatibility. Never use protocol metadata as authorization.

The legacy handshake and modern per-request metadata share the same tools,
write guard and authentication. No sessions or new transport dependencies.
"""
from __future__ import annotations

import base64
import binascii
from typing import Any

LEGACY_VERSION = "2025-03-26"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", LEGACY_VERSION)
MODERN_VERSION = "2026-07-28"
SUPPORTED_VERSIONS = (MODERN_VERSION, *LEGACY_VERSIONS)
_META = "io.modelcontextprotocol/"


def _header(headers, name: str) -> str | None:
    values = headers.getlist(name)
    if len(values) > 1:
        raise ValueError(f"Duplicate {name} header")
    return values[0] if values else None


def _decode_name(value: str | None) -> str | None:
    if value is None:
        return None
    if value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except (UnicodeError, binascii.Error) as exc:
            raise ValueError("Invalid Mcp-Name encoding") from exc
    if any(ord(c) < 32 or ord(c) > 126 for c in value) or value != value.strip():
        raise ValueError("Invalid Mcp-Name encoding")
    return value


def validate_wire(headers, message: dict[str, Any]) -> tuple[bool, dict | None]:
    """Return modern mode and a safe JSON-RPC error (if invalid)."""
    params = message.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    version = meta.get(_META + "protocolVersion") if isinstance(meta, dict) else None
    modern = (message["method"] == "server/discover" or
              isinstance(meta, dict) and any(key.startswith(_META) for key in meta) or
              MODERN_VERSION in headers.getlist("mcp-protocol-version") or
              bool(headers.getlist("mcp-method") or headers.getlist("mcp-name")))
    try:
        header = _header(headers, "mcp-protocol-version")
        if not modern:
            if header is not None and header not in LEGACY_VERSIONS:
                return False, {"code": -32600, "message": "Unsupported MCP protocol version"}
            return False, None
        if not isinstance(meta, dict) or not isinstance(version, str) or not isinstance(meta.get(_META + "clientCapabilities"), dict):
            return True, {"code": -32602, "message": "Required MCP request metadata missing or invalid"}
        if _header(headers, "mcp-method") != message["method"] or header != version:
            raise ValueError("MCP method or version header mismatch")
        method = message["method"]
        if method in {"tools/call", "resources/read", "prompts/get"}:
            expected = params.get("uri" if method == "resources/read" else "name")
            if not isinstance(expected, str) or _decode_name(_header(headers, "mcp-name")) != expected:
                raise ValueError("MCP name header mismatch")
        if version != MODERN_VERSION:
            return True, {"code": -32022, "message": "Unsupported protocol version",
                          "data": {"supported": list(SUPPORTED_VERSIONS), "requested": version}}
        info = meta.get(_META + "clientInfo")
        if info is not None and (not isinstance(info, dict) or not isinstance(info.get("name"), str) or not isinstance(info.get("version"), str)):
            return True, {"code": -32602, "message": "Invalid MCP client metadata"}
        return True, None
    except ValueError:
        # Do not echo attacker-controlled headers or their values.
        return modern, {"code": -32020 if modern else -32600, "message": "Invalid or mismatched MCP request headers"}


def modern_result(result: dict[str, Any], server_info: dict[str, str]) -> dict[str, Any]:
    # Copy rather than mutating cached tools or persisted write receipts.
    return {**result, "resultType": "complete", "_meta": {
        **result.get("_meta", {}), _META + "serverInfo": server_info}}
