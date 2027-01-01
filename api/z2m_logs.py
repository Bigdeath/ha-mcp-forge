"""Read-only Zigbee2MQTT log reader with bounded backward scan windows."""
from __future__ import annotations

if __package__:
    from .settings import settings as instance_settings
else:
    from settings import settings as instance_settings


import hashlib
import os
import re
import stat
from collections import deque
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
if __package__:
    from .response_paging import MAX_RESPONSE_BYTES, ENVELOPE_RESERVE, text_wire_bytes, fingerprint
else:
    from response_paging import MAX_RESPONSE_BYTES, ENVELOPE_RESERVE, text_wire_bytes, fingerprint

LOG_ROOT = Path("/z2m-logs")


def configured_log_root(config_root: Path):
    # HAOS may have Z2M file logging in the already-mounted HA config.
    # Do not mount other add-ons' private configs or broaden Supervisor rights.
    if instance_settings.get("Z2M_HA_CONFIG_LOGS") != "1":
        return LOG_ROOT
    candidate = config_root / "zigbee2mqtt" / "log"
    if candidate.resolve() != candidate:
        raise HTTPException(503, "Unsafe Zigbee2MQTT log directory")
    return candidate

# A scan work window is NOT a total file/line limit. next_cursor continues it.
MAX_READ_BYTES = 2 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
SENSITIVE = re.compile(r"(?i)(\b(?:password|token|secret|api[_-]?key|authorization)\b\s*[:=]\s*)[^\s,;]+")


class Z2MLogRequest(BaseModel):
    source: Literal["auto", "live", "history"] = Field(default="auto",description="auto prefers available MQTT live messages; history selects file or Supervisor logs; live returns recent memory-only messages")
    lines: int | None = Field(default=None, ge=1, description="Optional number of lines per page")
    search: str | None = Field(default=None,max_length=1024)
    level: str | None = Field(default=None, pattern=r"^(debug|info|warning|error)$")
    cursor: str | None = Field(default=None, description="Continue the previous next_cursor with the same filters")
    app_slug: str | None = Field(default=None, description="Optional installed HAOS Zigbee2MQTT app identifier")


def _log_files(root: Path):
    if not root.is_dir() or root.is_symlink():
        return []
    candidates = []
    resolved_root = root.resolve()
    for path in root.rglob("*"):
        if path.name not in {"log.txt", "log.log"} or path.is_symlink() or not path.is_file():
            continue
        try:
            if not path.resolve().is_relative_to(resolved_root):
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                continue
            identity = hashlib.sha256(f"{path.relative_to(root)}:{info.st_dev}:{info.st_ino}".encode()).hexdigest()[:24]
            candidates.append((info.st_mtime_ns, identity, path, info))
        except OSError:
            continue
    return sorted(candidates, key=lambda x: (x[0], x[1]), reverse=True)


def _latest_log_file(root: Path) -> Path | None:
    candidates = _log_files(root)
    return candidates[0][2] if candidates else None


def _reverse_lines(stream, end: int):
    """Yield (start offset, line bytes) backwards, preserving line boundaries."""
    if not end:
        return
    stream.seek(end - 1)
    pos = end - 1 if stream.read(1) == b"\n" else end
    pending: list[bytes] = []
    while pos > 0:
        start = max(0, pos - CHUNK_BYTES)
        stream.seek(start)
        data = stream.read(pos - start)
        cut = len(data)
        while True:
            newline = data.rfind(b"\n", 0, cut)
            if newline < 0:
                break
            head = data[newline + 1:cut]
            if pending:
                head = b"".join([head, *reversed(pending)])
                pending.clear()
            yield start + newline + 1, head
            cut = newline
        pending.append(data[:cut])
        pos = start
    yield 0, b"".join(reversed(pending))


def read_z2m_logs(query: Z2MLogRequest, root: Path = LOG_ROOT) -> dict[str, Any]:
    candidates = _log_files(root)
    if not candidates:
        if query.cursor:
            raise HTTPException(409, "Zigbee2MQTT log cursor expired or file removed")
        return {"status": "not_installed", "source": "zigbee2mqtt-file-log", "lines": [],
                "returned": 0, "installation_verified": False, "availability": "log_source_unavailable",
                "reason": "Logverzeichnis nicht eingebunden oder keine log.txt vorhanden; Installation nicht ausgeschlossen"}
    query_hash = fingerprint([query.search, query.level])[:12]
    selected = 0
    end = candidates[0][3].st_size
    if query.cursor:
        match = re.fullmatch(r"([0-9a-f]{24}):(0|[1-9][0-9]*):([0-9a-f]{12})", query.cursor)
        if not match or match.group(3) != query_hash:
            raise HTTPException(422, "Invalid Zigbee2MQTT log cursor for these filters")
        selected = next((i for i, x in enumerate(candidates) if x[1] == match.group(1)), -1)
        if selected < 0:
            raise HTTPException(409, "Zigbee2MQTT log file rotated or removed; restart the read")
        end = int(match.group(2))
    _, ident, path, expected = candidates[selected]
    # Never follow a caller-controlled path or a symlink. Verify the opened file
    # still has the identity used to create its cursor.
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise HTTPException(409, "Zigbee2MQTT log file changed; restart the read") from exc
    result: deque[str] = deque()
    used = 1024
    next_end = end
    level_pattern = re.compile(r"(?i)(?:^|\s|\[)" + re.escape(query.level) + r"(?:\]|:|\s)") if query.level else None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_ino != expected.st_ino or
                info.st_dev != expected.st_dev or end > info.st_size):
            raise HTTPException(409, "Zigbee2MQTT log file changed; restart the read")
        for start, raw in _reverse_lines(stream, end):
            # At least one complete line is consumed, including very long ones.
            # A single oversized line can use the general response-fragment pager.
            if next_end != end and end - start > MAX_READ_BYTES:
                break
            line = raw.rstrip(b"\r").decode("utf-8", errors="replace")
            matches = ((not query.search or query.search.casefold() in line.casefold()) and
                       (level_pattern is None or level_pattern.search(line)))
            if matches:
                line = SENSITIVE.sub(r"\1[REDACTED]", line)
                cost = text_wire_bytes(line) + 1
                if result and used + cost > MAX_RESPONSE_BYTES - ENVELOPE_RESERVE:
                    break
                result.appendleft(line)
                used += cost
            next_end = start
            if (query.lines is not None and len(result) >= query.lines) or end - start >= MAX_READ_BYTES:
                break
    next_cursor = f"{ident}:{next_end}:{query_hash}" if next_end > 0 else None
    if next_cursor is None and selected + 1 < len(candidates):
        older = candidates[selected + 1]
        next_cursor = f"{older[1]}:{older[3].st_size}:{query_hash}"
    return {"status": "ok", "source": "zigbee2mqtt-file-log", "lines": list(result),
            "returned": len(result), "file_id": ident, "scanned_bytes": end - next_end,
            "next_cursor": next_cursor, "truncated_window": next_cursor is not None,
            "max_window_bytes": MAX_READ_BYTES}

def supervisor_tail(query,slug,read,redact):
    if query.cursor:raise HTTPException(409,"This Supervisor log source does not support a file cursor")
    count=min(1000,max(100,query.lines or 1000))
    lines=read(slug,count).splitlines()
    level=re.compile(r"(?i)(?:^|\s|\[)"+re.escape(query.level)+r"(?:\]|:|\s)") if query.level else None
    out=[];used=1024
    for line in reversed(lines):
        if query.search and query.search.casefold() not in line.casefold():continue
        if level and not level.search(line):continue
        clean=redact(SENSITIVE.sub(r"\1[REDACTED]",line));size=text_wire_bytes(clean)+1
        if used+size>MAX_RESPONSE_BYTES-ENVELOPE_RESERVE:break
        out.append(clean);used+=size
        if query.lines is not None and len(out)>=query.lines:break
    return {"status":"ok","source":"haos-supervisor-app-log","app_slug":slug,"lines":list(reversed(out)),
            "returned":len(out),"scanned_lines":len(lines),"requested_window":count,"next_cursor":None,
            "truncated_window":True,"coverage":"recent_window_only","installation_verified":True}
