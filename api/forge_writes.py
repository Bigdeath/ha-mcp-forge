"""Local allowlist and request-bound native approval verification."""
import hashlib
import hmac
import json
import re
import time
from pathlib import Path

ALLOWED_TOOLS = frozenset({"ha_service", "ha_helper", "ha_registry", "ha_dashboard_patch", "ha_file_patch"})
RECORDER_POLICY = "ha_system_config:recorder"
BATCH_POLICY = "ha_write_batch"
CRITICAL_DOMAINS = frozenset({"lovelace", "hacs", "marketplace", "nodered"})
CRITICAL_POLICIES = frozenset("ha_integration:" + domain for domain in CRITICAL_DOMAINS)
MAX_BODY = 8192
KEY_RE = re.compile(r"[0-9a-f]{64}")


def validate_policy(data):
    if (not isinstance(data, dict) or set(data) != {"tools"}
            or not isinstance(data["tools"], list)
            or any(not isinstance(tool, str) or tool not in ALLOWED_TOOLS | CRITICAL_POLICIES | {RECORDER_POLICY, BATCH_POLICY} for tool in data["tools"])
            or len(data["tools"]) != len(set(data["tools"]))):
        raise ValueError("Invalid native write policy")
    return {"tools": sorted(data["tools"])}



def ordinary_policies(name, body):
    """Return all required opt-ins; no mixed integration/recorder batch."""
    if not isinstance(body, dict):
        return frozenset()
    if name in ALLOWED_TOOLS:
        return frozenset({name})
    if name == "ha_system_config":
        if set(body) != {"component", "operation", "payload"} or body["component"] != "recorder":
            return frozenset()
        payload = body["payload"]
        if not isinstance(payload, dict):
            return frozenset()
        op = body["operation"]
        if op == "patch":
            ok = (set(payload) == {"item_id", "changes", "expected_hash", "confirm_metadata_only"}
                  and payload["confirm_metadata_only"] is True
                  and isinstance(payload["item_id"], str) and bool(payload["item_id"])
                  and isinstance(payload["changes"], dict)
                  and set(payload["changes"]) == {"unit_of_measurement", "unit_class"}
                  and all(v is None or isinstance(v, str) and 0 < len(v) <= 100
                          for v in payload["changes"].values())
                  and isinstance(payload["expected_hash"], str)
                  and re.fullmatch(r"[a-f0-9]{64}", payload["expected_hash"]) is not None)
        elif op == "merge_import":
            ok = (set(payload) == {"merge", "expected_hash", "confirm_merge"}
                  and payload["confirm_merge"] is True
                  and isinstance(payload["merge"], dict)
                  and set(payload["merge"]) == {"source", "target", "output", "start_time", "end_time"}
                  and all(isinstance(v, str) and v for v in payload["merge"].values())
                  and isinstance(payload["expected_hash"], str)
                  and re.fullmatch(r"[a-f0-9]{64}", payload["expected_hash"]) is not None)
        elif op == "native_prepend":
            ok = (set(payload) == {"migration", "expected_hash", "confirm_migration", "confirm_full_backup", "backup_reference"}
                  and payload["confirm_migration"] is True and payload["confirm_full_backup"] is True
                  and isinstance(payload["backup_reference"], str) and 1 <= len(payload["backup_reference"].strip()) <= 160
                  and isinstance(payload["migration"], dict)
                  and set(payload["migration"]) == {"source", "target", "start_time", "end_time"}
                  and all(isinstance(v, str) and v for v in payload["migration"].values())
                  and isinstance(payload["expected_hash"], str)
                  and re.fullmatch(r"[a-f0-9]{64}", payload["expected_hash"]) is not None)
        elif op == "native_prepend_rollback":
            ok = (set(payload) == {"target_statistic_id", "plan_hash", "confirm_rollback"}
                  and payload["confirm_rollback"] is True
                  and isinstance(payload["target_statistic_id"], str) and bool(payload["target_statistic_id"])
                  and isinstance(payload["plan_hash"], str)
                  and re.fullmatch(r"[a-f0-9]{64}", payload["plan_hash"]) is not None)
        elif op == "clear_statistics":
            ok = (set(payload) == {"statistic_ids", "confirm_delete"}
                  and payload["confirm_delete"] is True and isinstance(payload["statistic_ids"], list)
                  and 0 < len(payload["statistic_ids"]) <= 100
                  and all(isinstance(v, str) and v and v == v.strip() for v in payload["statistic_ids"])
                  and len(set(payload["statistic_ids"])) == len(payload["statistic_ids"]))
        else:
            ok = False
        return frozenset({RECORDER_POLICY}) if ok else frozenset()
    if name == BATCH_POLICY:
        if set(body) != {"confirm_write", "requests"} or body["confirm_write"] is not True:
            return frozenset()
        children = body["requests"]
        if not isinstance(children, list) or not 1 <= len(children) <= 100:
            return frozenset()
        required = {BATCH_POLICY}
        for child in children:
            if (not isinstance(child, dict) or set(child) != {"action", "payload"}
                    or not isinstance(child["action"], str) or not isinstance(child["payload"], dict)
                    or "ha_" + child["action"] not in ALLOWED_TOOLS):
                return frozenset()
            required.add("ha_" + child["action"])
        return frozenset(required)
    return frozenset()


def required_policies(name, body):
    """Native integration writes only via exact domain-scoped critical plans."""
    if name != "ha_integration":
        return ordinary_policies(name, body)
    if not isinstance(body, dict) or set(body) != {"domain", "command", "payload", "confirm_write"}:
        return frozenset()
    domain = body["domain"]
    if not isinstance(domain, str) or domain not in CRITICAL_DOMAINS or not isinstance(body["payload"], dict):
        return frozenset()
    if ((body["command"] == "@critical_prepare" and body["confirm_write"] is False)
            or (body["command"] == "@critical_execute" and body["confirm_write"] is True)):
        return frozenset({"ha_integration:" + domain})
    return frozenset()


def read_policy(path):
    # Reuse the private, bounded, no-follow reader used for image approvals.
    if __package__:
        from .image_reads import _bounded_file, ImageReadError
    else:
        from image_reads import _bounded_file, ImageReadError
    path = Path(path)
    try:
        raw = _bounded_file(path.parent, [path.name], 8192, private=True)
        def unique(pairs):
            obj = {}
            for name, value in pairs:
                if name in obj:
                    raise ValueError("Duplicate policy key")
                obj[name] = value
            return obj
        return validate_policy(json.loads(raw, object_pairs_hook=unique))
    except (OSError, ValueError, ImageReadError, RecursionError):
        return {"tools": []}


def valid_key(key):
    return isinstance(key, str) and KEY_RE.fullmatch(key) is not None


def canonical(body):
    if not isinstance(body, dict):
        raise ValueError("Body must be an object")
    result = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if len(result.encode()) > MAX_BODY:
        raise ValueError("Native write payload too large")
    return result


def signature(key, client_id, server, name, operation_id, expiry, body):
    if not valid_key(key):
        raise ValueError("Invalid native key")
    message = json.dumps(["forge-write-v1", client_id, server, name, operation_id, expiry, canonical(body)],
                         ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return hmac.new(bytes.fromhex(key), message.encode(), hashlib.sha256).hexdigest()


def verify(key, client_id, server, name, operation_id, body, proof, *, now=None):
    if not isinstance(proof, str) or not re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", proof):
        return False
    expires, digest = proof.split(".", 1)
    expiry = int(expires)
    now = int(time.time()) if now is None else now
    if not now <= expiry <= now + 120:
        return False
    try:
        return hmac.compare_digest(digest, signature(key, client_id, server, name, operation_id, expiry, body))
    except (ValueError, TypeError, RecursionError):
        return False
