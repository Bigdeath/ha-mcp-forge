"""Durable, fail-closed idempotency for MCP write calls.

One local SQLite database per HA-GPT installation. A reserved operation is never
silently rerun, including after a crash. Operators must explicitly investigate
unknown outcomes rather than retry with a new identifier.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MAX_OPERATIONS = 200_000
MAX_DATABASE_BYTES = 256 * 1024 * 1024
MAX_REPLAY_BYTES = 1024 * 1024
REPLAY_RETENTION_SECONDS = 7 * 86400
COMPACT_BATCH = 128

AUDIT_JOURNAL_ID: ContextVar[str | None] = ContextVar("audit_journal_id", default=None)

OPERATION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}\Z")


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


class WriteGuard:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise RuntimeError("Idempotency database may not be a symlink")
        self.path.touch(mode=0o600, exist_ok=True)
        if self.path.stat().st_mode & 0o7777 != 0o600:
            os.chmod(self.path, 0o600)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.path), timeout=10.0, isolation_level=None)
        con.execute("PRAGMA busy_timeout=10000")
        return con

    def _init(self):
        with closing(self._connect()) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS operations (
                id_hash TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','done','uncertain')),
                result TEXT, created_at INTEGER NOT NULL
            )""")
            con.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in con.execute("PRAGMA table_info(operations)")}
            for name in ("receipt", "action", "reason"):
                if name not in columns:
                    con.execute(f"ALTER TABLE operations ADD COLUMN {name} TEXT")
            con.commit()

    @staticmethod
    def _used_bytes(con):
        pages = con.execute("PRAGMA page_count").fetchone()[0]
        free = con.execute("PRAGMA freelist_count").fetchone()[0]
        return (pages - free) * con.execute("PRAGMA page_size").fetchone()[0]

    def _compact(self, con):
        # Only replace old reports that have an explicit authoritative receipt.
        # Keep every operation identity and payload hash indefinitely. The
        # compact receipt remains directly retrievable by an expired cursor.
        # Exclude already compacted rows so they cannot starve the next batch.
        con.execute("""UPDATE operations SET result=receipt
            WHERE id_hash IN (SELECT id_hash FROM operations WHERE status IN ('done','uncertain')
            AND receipt IS NOT NULL AND result<>receipt AND created_at < ? ORDER BY created_at LIMIT ?)""",
            (int(time.time()) - REPLAY_RETENTION_SECONDS, COMPACT_BATCH))

    def diagnostics(self) -> dict[str, Any]:
        """Aggregate only; never expose operation identifiers or payloads."""
        with closing(self._connect()) as con:
            con.execute("BEGIN")
            counts = dict(con.execute("SELECT status, COUNT(*) FROM operations GROUP BY status"))
            failed = con.execute("SELECT COUNT(*) FROM operations WHERE status='done' AND reason='failed'").fetchone()[0]
            used = self._used_bytes(con)
            stale_pending = con.execute("SELECT COUNT(*) FROM operations WHERE status='pending' AND created_at < ?", (int(time.time()) - 3600,)).fetchone()[0]
            con.commit()
        total = sum(counts.values())
        return {"operations": total, "pending": counts.get("pending", 0),
                "uncertain": counts.get("uncertain", 0), "failed": failed, "stale_pending": stale_pending, "bytes": used,
                "capacity_near": total >= MAX_OPERATIONS or used >= MAX_DATABASE_BYTES - MAX_REPLAY_BYTES}

    @staticmethod
    def _evidence(raw):
        """Only fixed metadata, never arbitrary stored text or payloads."""
        if raw is None:
            return {}
        try:
            report = json.loads(raw)
            if not isinstance(report, dict):
                return {}
            data = report.get("structuredContent", report)
            if not isinstance(report.get("structuredContent"), dict):
                content = report.get("content")
                if isinstance(content, list) and content and isinstance(content[0], dict) and isinstance(content[0].get("text"), str):
                    try:
                        data = json.loads(content[0]["text"])
                    except ValueError:
                        pass
            if not isinstance(data, dict):
                return {}
            status = data.get("write_status", data)
            if not isinstance(status, dict):
                return {}
            result = {}
            for key in ("outcome_unknown", "verified"):
                if type(status.get(key)) is bool:
                    result[key] = status[key]
            if type(status.get("upstream_status")) is int and 100 <= status["upstream_status"] <= 599:
                result["upstream_status"] = status["upstream_status"]
            event = status.get("audit_event_id")
            if event is None:
                upstream = data.get("upstream_response", data)
                if isinstance(upstream, dict):
                    detail = upstream.get("detail", upstream)
                    if isinstance(detail, dict):
                        event = detail.get("audit_event_id")
            if isinstance(event, str) and re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}", event):
                result["audit_event_id"] = event
            verification = status.get("verification")
            if isinstance(verification, dict) and verification.get("status") in ("confirmed", "not_confirmed", "not_supported", "unavailable", "mismatch"):
                result["verification"] = verification["status"]
            return result
        except (ValueError, TypeError, RecursionError):
            return {}

    def unresolved(self):
        return self.inspect_unresolved(self.path)

    @classmethod
    def inspect_unresolved(cls, path: str | Path):
        """Inspect an existing database, including legacy schemas, without writing or creating it."""
        path = Path(path).absolute()
        if path.is_symlink() or not path.is_file():
            raise ValueError("Write journal is missing or is a symlink")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10.0)) as con:
            columns = {row[1] for row in con.execute("PRAGMA table_info(operations)")}
            optional = ",".join(name if name in columns else "NULL" for name in ("action", "reason", "receipt"))
            rows = con.execute(f"""SELECT id_hash,status,created_at,{optional},result
                FROM operations WHERE status IN ('pending','uncertain') ORDER BY created_at,id_hash""")
            output = []
            for key, status, created, action, reason, receipt, result in rows:
                if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
                    raise ValueError("Invalid write journal identity")
                stamp = datetime.fromtimestamp(created, timezone.utc)
                evidence = {**cls._evidence(result), **cls._evidence(receipt)}
                row = {"journal_id": key, "status": status, "created_at": stamp.isoformat(),
                       "action": action if action in ("config_flow", "dashboard_manage", "dashboard_patch", "entity_migration", "file_patch", "helper", "helper_references", "integration", "nodered", "registry", "repairs", "service", "system_config", "write_batch") else None,
                       "reason": reason if reason in ("upstream_exception", "unknown_response", "report_storage_limit") else None,
                       "evidence": evidence,
                       "audit_query": {"type": "audit", "params": {"journal_id": key}, "summary_only": False},
                       "candidate_audit_query": {"type": "audit", "params": {"since": (stamp - timedelta(minutes=2)).isoformat(), "until": (stamp + timedelta(minutes=5)).isoformat()}},
                       "candidate_audit_is_proof": False,
                       "replay_blocked": True}
                if "audit_event_id" in evidence:
                    row["event_query"] = {"type": "audit", "event_id": evidence["audit_event_id"]}
                output.append(row)
        return output

    def reserve(self, server_id: str, action: str, operation_id: str, payload: dict[str, Any]) -> tuple[str, Any | None]:
        if not isinstance(operation_id, str) or not OPERATION_ID_RE.fullmatch(operation_id):
            return "invalid", None
        key = _digest([server_id, operation_id])
        payload_hash = _digest([server_id, action, payload])
        with closing(self._connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            existing = con.execute("SELECT payload_hash, status, result FROM operations WHERE id_hash=?", (key,)).fetchone()
            if existing:
                con.commit()
                if existing[0] != payload_hash:
                    return "conflict", None
                if existing[1] in ("done", "uncertain") and existing[2] is not None:
                    output = json.loads(existing[2])
                    if not isinstance(output, dict):
                        raise ValueError("Invalid write journal record")
                    return "replay", output
                return "uncertain", None
            count = con.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
            if self._used_bytes(con) >= MAX_DATABASE_BYTES - MAX_REPLAY_BYTES:
                self._compact(con)
            if count >= MAX_OPERATIONS or self._used_bytes(con) >= MAX_DATABASE_BYTES - MAX_REPLAY_BYTES:
                con.commit()
                return "capacity", None
            con.execute("INSERT INTO operations (id_hash,payload_hash,status,created_at,action) VALUES (?,?,?,?,?)",
                        (key, payload_hash, "pending", int(time.time()), action))
            con.commit()
            return "first", key

    def finish(self, key: str, result: dict[str, Any], *, receipt: dict[str, Any] | None = None,
               uncertain: bool = False, failed: bool = False) -> bool:
        """Record the response without treating an unknown outcome as confirmed.

        Even an uncertain operation may have an authoritative error report or
        audit reference. Replay that evidence, not the operation itself.
        """
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        fallback = json.dumps(receipt, ensure_ascii=False, separators=(",", ":")) if receipt is not None else None
        if fallback is not None and len(fallback.encode("utf-8")) > MAX_REPLAY_BYTES:
            fallback = None
        if len(encoded.encode("utf-8")) > MAX_REPLAY_BYTES:
            if fallback is None:
                self.mark_uncertain(key, "report_storage_limit")
                return False
            encoded = fallback
        with closing(self._connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            page_size = con.execute("PRAGMA page_size").fetchone()[0]
            receipt_bytes = len((fallback or "").encode("utf-8"))
            if self._used_bytes(con) + len(encoded.encode("utf-8")) + receipt_bytes + 4 * page_size >= MAX_DATABASE_BYTES:
                self._compact(con)
                # Store both a replay result (compatible with the old schema)
                # and the cursor receipt, even when they are identical.
                if fallback is None or self._used_bytes(con) + 2 * receipt_bytes + 4 * page_size >= MAX_DATABASE_BYTES:
                    con.execute("UPDATE operations SET status='uncertain', reason='report_storage_limit' WHERE id_hash=? AND status='pending'", (key,))
                    con.commit()
                    return False
                encoded = fallback
            updated = con.execute("UPDATE operations SET status=?, result=?, receipt=?, reason=? WHERE id_hash=? AND status='pending'",
                        ("uncertain" if uncertain else "done", encoded, fallback, "unknown_response" if uncertain else "failed" if failed else None, key))
            con.commit()
            return updated.rowcount == 1

    def replay_receipt(self, server_id: str, action: str, operation_id: str, payload: dict[str, Any]):
        """Retrieve a compact result only for the exact authorized replay."""
        key = _digest([server_id, operation_id])
        payload_hash = _digest([server_id, action, payload])
        with closing(self._connect()) as con:
            row = con.execute("SELECT payload_hash,status,receipt FROM operations WHERE id_hash=?", (key,)).fetchone()
        if row and row[0] == payload_hash and row[1] in ("done", "uncertain") and row[2]:
            output = json.loads(row[2])
            if not isinstance(output, dict):
                raise ValueError("Invalid write journal receipt")
            return output
        return None

    def resolve_reviewed(self, key: str, outcome: str, audit_event_id: str) -> dict[str, Any]:
        """Host operator acknowledgement only; retain original evidence and replay identity."""
        if (not re.fullmatch(r"[a-f0-9]{64}", key) or outcome not in ("failed", "reviewed")
                or not re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}", audit_event_id)):
            raise ValueError("Invalid journal resolution evidence")
        with closing(self._connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT status FROM operations WHERE id_hash=?", (key,)).fetchone()
            if row != ("uncertain",):
                raise ValueError("Only an uncertain operation may be acknowledged")
            con.execute("""CREATE TABLE IF NOT EXISTS operator_resolutions (
                id_hash TEXT PRIMARY KEY, outcome TEXT NOT NULL, audit_event_id TEXT NOT NULL,
                resolved_at INTEGER NOT NULL)""")
            con.execute("INSERT INTO operator_resolutions VALUES (?,?,?,?)",
                        (key, outcome, audit_event_id, int(time.time())))
            con.execute("UPDATE operations SET status='done', reason=? WHERE id_hash=? AND status='uncertain'", (outcome, key))
            con.commit()
        return {"journal_id": key, "outcome": outcome, "audit_event_id": audit_event_id,
                "replay_blocked": True, "original_response_retained": True}

    def resolve_restart_observed(self,key,audit_event_id):
        """The caller verified a correlated dedicated restart and new HA process.

        Preserve the original uncertain response; a dead native backend can
        instead leave a pending reservation with no response at all.
        """
        if not re.fullmatch(r"[a-f0-9]{64}",key) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z-[a-f0-9]{8}",audit_event_id):raise ValueError("Invalid restart evidence")
        report={"status":"restart_observed","verified":True,"audit_event_id":audit_event_id,"original_write_not_retried":True}
        replay=json.dumps({"isError":False,"structuredContent":report,"content":[{"type":"text","text":json.dumps(report)}]})
        with closing(self._connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            row=con.execute("SELECT status,action FROM operations WHERE id_hash=?",(key,)).fetchone()
            if row not in (("uncertain","integration"),("pending","integration")):return False
            con.execute("""CREATE TABLE IF NOT EXISTS operator_resolutions (id_hash TEXT PRIMARY KEY,outcome TEXT NOT NULL,audit_event_id TEXT NOT NULL,resolved_at INTEGER NOT NULL)""")
            con.execute("INSERT INTO operator_resolutions VALUES (?,?,?,?)",(key,"reviewed",audit_event_id,int(time.time())))
            con.execute("UPDATE operations SET status='done',reason='reviewed',result=COALESCE(result,?) WHERE id_hash=?",(replay,key))
            con.commit();return True

    def mark_uncertain(self, key: str, reason: str | None = None):
        with closing(self._connect()) as con:
            con.execute("UPDATE operations SET status='uncertain', reason=? WHERE id_hash=? AND status='pending'", (reason, key))
