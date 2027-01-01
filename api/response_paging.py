"""Shared response budget and short-lived, authenticated continuation snapshots.

The 1 MiB page ceiling is a transport budget, not a record-count limit.
Snapshots are temporary disk files (0600), not persistent HA configuration.
The cache has a byte quota and expiry to protect small installations. A lost
snapshot is reported explicitly, never silently replaced by a different page.
"""
from __future__ import annotations

if __package__:
    from .settings import settings as instance_settings
else:
    from settings import settings as instance_settings


import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections import OrderedDict
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException

MAX_RESPONSE_BYTES = 1024 * 1024
# Compact first response; full results remain available via explicit budgets/cursors.
DEFAULT_RESPONSE_BYTES = 32 * 1024
DEFAULT_ITEM_BYTES = 16 * 1024
DEFAULT_LIST_LIMIT = 40
# Reserve space for the outer JSON-RPC envelope, request ID, and metadata.
ENVELOPE_RESERVE = 4096
SNAPSHOT_TTL = 600
SNAPSHOT_MAX_BYTES = 128 * 1024 * 1024
SNAPSHOT_MAX_ENTRIES = 512
SNAPSHOT_INDEX_STRIDE = 65536


@dataclass
class _Snapshot:
    owner: str
    expiry: float
    size: int
    stream: Any
    characters: int
    offsets: tuple[int, ...]
    metadata: Any = None
    records: array | None = None


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def json_bytes(value: Any) -> int:
    return len(compact_json(value).encode("utf-8"))


def text_wire_bytes(value: Any) -> int:
    """Size of JSON encoded as MCP text, including escaping, excluding envelope."""
    return json_bytes(compact_json(value))


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


class SnapshotStore:
    """Bounded ephemeral spool; continuation tokens bind to an exact query.

    Callers must still authenticate/authorize every continuation. Tokens are
    random, not user-controlled paths. No long-lived disk retention.
    """
    def __init__(self, *, max_bytes=SNAPSHOT_MAX_BYTES, ttl=SNAPSHOT_TTL):
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _Snapshot] = OrderedDict()
        self._bytes = 0
        self._max_bytes = max_bytes
        self._ttl = ttl

    def _remove(self, token: str):
        entry = self._entries.pop(token)
        self._bytes -= entry.size
        entry.stream.close()

    def _expire(self):
        now = time.monotonic()
        for token, entry in list(self._entries.items()):
            if entry.expiry <= now:
                self._remove(token)

    def put(self, owner: str, raw: str, *, metadata=None) -> str:
        data = raw.encode("utf-8")
        size = len(data)
        if size > self._max_bytes:
            raise HTTPException(413, "Read snapshot exceeds temporary spool capacity; use time windows or a narrower query")
        with self._lock:
            self._expire()
            if len(self._entries) >= SNAPSHOT_MAX_ENTRIES or self._bytes + size > self._max_bytes:
                raise HTTPException(503, "Read snapshot spool busy; retry after existing cursors expire")
            token = secrets.token_hex(16)
            # Use the existing data/backup mount, not the 64 MiB container
            # tmpfs. Anonymous files disappear even on process termination.
            directory = instance_settings.get("BACKUP_ROOT")
            try:
                if directory:
                    Path(directory).mkdir(parents=True, exist_ok=True)
                stream = tempfile.TemporaryFile(mode="w+b", dir=directory)
                try:
                    # Sparse character-to-byte index; never split UTF-8 codepoints.
                    offsets = [0]
                    for start in range(0, len(raw), SNAPSHOT_INDEX_STRIDE):
                        offsets.append(offsets[-1] + len(raw[start:start + SNAPSHOT_INDEX_STRIDE].encode("utf-8")))
                    stream.write(data)
                    stream.flush()
                except BaseException:
                    stream.close()
                    raise
            except OSError as exc:
                raise HTTPException(503, "Read snapshot storage unavailable; retry the read") from exc
            self._entries[token] = _Snapshot(owner, time.monotonic() + self._ttl, size, stream,
                                             len(raw), tuple(offsets), metadata)
            self._bytes += size
            return token

    def put_records(self, owner: str, header: dict, records) -> str:
        """Store prepared records with byte offsets; no complete JSON re-read.

        The index is charged against the same spool quota as the file bytes.
        A failed allocation never evicts an existing cursor.
        """
        with self._lock:
            self._expire()
            if len(self._entries) >= SNAPSHOT_MAX_ENTRIES:
                raise HTTPException(503, "Read snapshot spool busy; retry after existing cursors expire")
            directory = instance_settings.get("BACKUP_ROOT")
            stream = None
            try:
                if directory:
                    Path(directory).mkdir(parents=True, exist_ok=True)
                stream = tempfile.TemporaryFile(mode="w+b", dir=directory)
                offsets = array("Q", [0])
                def append(value):
                    data = compact_json(value).encode("utf-8")
                    end = offsets[-1] + len(data)
                    size = end + (len(offsets) + 1) * offsets.itemsize
                    if size > self._max_bytes:
                        raise HTTPException(413, "Read snapshot exceeds temporary spool capacity; narrow the query")
                    if self._bytes + size > self._max_bytes:
                        raise HTTPException(503, "Read snapshot spool busy; retry after existing cursors expire")
                    stream.write(data)
                    offsets.append(end)
                append(header)
                for record in records:
                    append(record)
                stream.flush()
                size = offsets[-1] + len(offsets) * offsets.itemsize
                token = secrets.token_hex(16)
                self._entries[token] = _Snapshot(owner, time.monotonic() + self._ttl,
                    size, stream, 0, (), records=offsets)
                self._bytes += size
                return token
            except OSError as exc:
                if stream is not None:
                    stream.close()
                raise HTTPException(503, "Read snapshot storage unavailable; retry the read") from exc
            except BaseException:
                if stream is not None:
                    stream.close()
                raise

    def _record_block(self, entry, first, last):
        offsets = entry.records
        start, end = offsets[first], offsets[last]
        entry.stream.seek(start)
        raw = entry.stream.read(end - start)
        if len(raw) != end - start:
            raise OSError("Incomplete snapshot")
        return [json.loads(raw[offsets[i]-start:offsets[i+1]-start])
                for i in range(first, last)]

    def record_header(self, owner: str, token: str):
        with self._lock:
            entry = self._lookup(owner, token)
            if entry.records is None:
                return None
            try:
                header = self._record_block(entry, 0, 1)[0]
            except (OSError, ValueError) as exc:
                self._remove(token)
                raise HTTPException(409, "Read snapshot unavailable; restart the read") from exc
            self._touch(token, entry)
            return header, len(entry.records) - 2

    def record_block(self, owner: str, token: str, index: int):
        with self._lock:
            entry = self._lookup(owner, token)
            offsets = entry.records
            if offsets is None or index < 0 or index >= len(offsets) - 2:
                raise HTTPException(422, "Invalid record cursor")
            first = index + 1  # header is record zero
            # At most 64 KiB of read-ahead, except a single oversized record.
            last = max(first + 1, bisect_right(offsets, offsets[first] + SNAPSHOT_INDEX_STRIDE) - 1)
            try:
                result = self._record_block(entry, first, last)
            except (OSError, ValueError) as exc:
                self._remove(token)
                raise HTTPException(409, "Read snapshot unavailable; restart the read") from exc
            self._touch(token, entry)
            return result

    def stats(self):
        with self._lock:
            self._expire()
            return {"entries": len(self._entries), "bytes": self._bytes,
                    "max_bytes": self._max_bytes, "max_entries": SNAPSHOT_MAX_ENTRIES}

    def available(self, owner: str, token: str) -> bool:
        """Check ownership and expiry without loading the complete snapshot."""
        with self._lock:
            self._expire()
            entry = self._entries.get(token)
            return entry is not None and secrets.compare_digest(entry.owner, owner)

    def _lookup(self, owner: str, token: str) -> _Snapshot:
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
            raise HTTPException(422, "Invalid response cursor")
        self._expire()
        entry = self._entries.get(token)
        if entry is None or not secrets.compare_digest(entry.owner, owner):
            raise HTTPException(409, "Read cursor expired or does not belong to this query; restart the read")
        return entry

    def _touch(self, token: str, entry: _Snapshot):
        entry.expiry = time.monotonic() + self._ttl
        self._entries.move_to_end(token)

    def get(self, owner: str, token: str) -> str:
        with self._lock:
            entry = self._lookup(owner, token)
            if entry.records is not None:
                raise HTTPException(422, "Invalid snapshot format")
            try:
                entry.stream.seek(0)
                raw = entry.stream.read().decode("utf-8")
            except (OSError, UnicodeError) as exc:
                self._remove(token)
                raise HTTPException(409, "Read snapshot unavailable; restart the read") from exc
            self._touch(token, entry)
            return raw

    def window(self, owner: str, token: str, offset: int, length: int):
        """Return a bounded character window, total character count and metadata.

        Work is proportional to a page plus two index blocks, not snapshot size.
        The lock protects seek/read against concurrent calls and expiry.
        """
        with self._lock:
            entry = self._lookup(owner, token)
            if entry.records is not None:
                raise HTTPException(422, "Invalid snapshot format")
            if offset < 0 or offset > entry.characters or length < 0 or length > MAX_RESPONSE_BYTES:
                raise HTTPException(422, "Invalid response cursor offset or length")
            if offset == entry.characters or not length:
                self._touch(token, entry)
                return "", entry.characters, entry.metadata
            end = min(offset + length, entry.characters)
            first = offset // SNAPSHOT_INDEX_STRIDE
            last = (end + SNAPSHOT_INDEX_STRIDE - 1) // SNAPSHOT_INDEX_STRIDE
            start_byte = entry.offsets[first]
            end_byte = entry.offsets[last]
            try:
                entry.stream.seek(start_byte)
                data = entry.stream.read(end_byte - start_byte)
                if len(data) != end_byte - start_byte:
                    raise OSError("Incomplete snapshot")
                decoded = data.decode("utf-8")
            except (OSError, UnicodeError) as exc:
                self._remove(token)
                raise HTTPException(409, "Read snapshot unavailable; restart the read") from exc
            start = offset - first * SNAPSHOT_INDEX_STRIDE
            self._touch(token, entry)
            return decoded[start:start + end - offset], entry.characters, entry.metadata


# One shared spool per process (rather than a separate quota for each route).
READ_SNAPSHOTS = SnapshotStore()


def fragment_page(raw: str, token: str, offset: int, budget: int = MAX_RESPONSE_BYTES,
                  *, wire_size=text_wire_bytes, window_start: int = 0,
                  total_characters: int | None = None) -> dict[str, Any]:
    """Lossless JSON text fragments for otherwise unpageable response shapes."""
    total = len(raw) if total_characters is None else total_characters
    local = offset - window_start
    if offset < 0 or offset > total or local < 0 or local > len(raw):
        raise HTTPException(422, "Invalid response cursor offset")
    low, high, best = 0, min(len(raw) - local, budget), None
    while low <= high:
        mid = (low + high) // 2
        end = offset + mid
        trial = {"response_format": "json-fragment", "fragment": raw[local:local + mid],
                 "offset": offset, "total_characters": total,
                 "next_cursor": f"{token}:{end}" if end < total else None}
        if wire_size(trial) <= budget - ENVELOPE_RESERVE:
            best = trial
            low = mid + 1
        else:
            high = mid - 1
    if best is None or (not best["fragment"] and offset < total):
        raise HTTPException(413, "Response envelope exceeds page budget")
    return best


def parse_fragment_cursor(cursor: str) -> tuple[str, int]:
    match = re.fullmatch(r"([0-9a-f]{32}):(0|[1-9][0-9]{0,11})", cursor or "")
    if not match:
        raise HTTPException(422, "Invalid response cursor")
    return match.group(1), int(match.group(2))


async def page_rest_read(app, scope, receive, send, raw_body: bytes, api_key: str):
    """Apply the same byte ceiling to legacy authenticated REST reads.

    Internal MCP calls obtain the original result, which is independently
    paged against its actual JSON-RPC envelope. No public bypass header exists.
    """
    from fastapi.responses import JSONResponse
    headers = dict(scope.get("headers", []))
    auth = headers.get(b"authorization", b"").split(b" ", 1)
    if (len(auth) != 2 or auth[0].lower() != b"bearer"
            or not secrets.compare_digest(auth[1], api_key.encode())):
        return await app(scope, receive, send)
    try:
        body = json.loads(raw_body) if raw_body else None
    except (ValueError, UnicodeDecodeError):
        return await app(scope, receive, send)
    owner = "rest:" + fingerprint([scope["method"], scope["path"],
                                    scope.get("query_string", b"").decode("latin1"), body])
    cursor = headers.get(b"x-ha-gpt-response-cursor")

    def make_page(token, offset):
        raw, total, _ = READ_SNAPSHOTS.window(owner, token, offset, MAX_RESPONSE_BYTES)
        page = fragment_page(raw, token, offset, window_start=offset, total_characters=total)
        if page["next_cursor"]:
            page["next_cursor"] = "r" + page["next_cursor"]
        return JSONResponse(page, headers={"Cache-Control": "no-store"})

    if cursor is not None:
        try:
            if not cursor.startswith(b"r"):
                raise HTTPException(422, "Invalid REST response cursor")
            token, offset = parse_fragment_cursor(cursor[1:].decode("ascii"))
            response = make_page(token, offset)
        except (HTTPException, UnicodeDecodeError) as exc:
            response = JSONResponse({"detail": str(getattr(exc, "detail", "Invalid cursor"))},
                                    status_code=getattr(exc, "status_code", 422))
        return await response(scope, receive, send)

    start_message = None
    captured = bytearray()
    paging = False

    async def intercept(message):
        nonlocal start_message, paging
        if message["type"] == "http.response.start":
            start_message = message
            response_headers = dict(message.get("headers", []))
            content_type = response_headers.get(b"content-type", b"")
            length = response_headers.get(b"content-length")
            paging = (200 <= message["status"] < 300 and b"application/json" in content_type
                      and (length is None or int(length) > MAX_RESPONSE_BYTES))
            if not paging:
                await send(message)
        elif message["type"] == "http.response.body" and paging:
            captured.extend(message.get("body", b""))
            if not message.get("more_body", False):
                if len(captured) <= MAX_RESPONSE_BYTES:
                    await send(start_message)
                    await send({"type": "http.response.body", "body": bytes(captured)})
                    return
                try:
                    raw = captured.decode("utf-8")
                    token = READ_SNAPSHOTS.put(owner, raw)
                    response = make_page(token, 0)
                except HTTPException as exc:
                    response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                await response(scope, receive, send)
        else:
            await send(message)
    return await app(scope, receive, intercept)
