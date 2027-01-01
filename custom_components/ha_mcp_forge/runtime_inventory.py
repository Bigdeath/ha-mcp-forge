"""Read-only registration metadata; called on the HA event loop."""
from collections.abc import Mapping
import re

MAX_COMMANDS = 4096
MAX_FIELDS = 128
NAME = re.compile(r"[a-zA-Z0-9_/-]{1,200}")


def inventory(registry):
    if not isinstance(registry, Mapping):
        return {"complete": False, "commands": []}
    commands = []
    complete = True
    for index, (name, entry) in enumerate(registry.items()):
        if index >= MAX_COMMANDS:
            complete = False
            break
        if not isinstance(name, str) or not NAME.fullmatch(name):
            complete = False
            continue
        # HA stores (handler, schema). Do not invoke either object, unwrap
        # closures, serialize defaults, or expose arbitrary validator values.
        if not isinstance(entry, tuple) or len(entry) != 2 or not callable(entry[0]):
            complete = False
            continue
        schema = getattr(entry[1], "schema", None)
        required, optional = [], []
        known = isinstance(schema, Mapping)
        if known:
            for index, key in enumerate(schema):
                if index >= MAX_FIELDS:
                    known = False
                    complete = False
                    break
                field = key if isinstance(key, str) else getattr(key, "schema", None)
                if not isinstance(field, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,80}", field):
                    known = False
                    continue
                if field in {"id", "type"}:
                    continue
                (required if type(key).__name__ == "Required" else optional).append(field)
        commands.append({"type": name, "required_fields": sorted(set(required)),
                         "optional_fields": sorted(set(optional)), "schema_known": known})
    return {"complete": complete, "commands": sorted(commands, key=lambda x: x["type"])}
