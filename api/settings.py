"""Per-backend settings: Docker environment or isolated native HA instance."""
from __future__ import annotations
import os
from collections.abc import Mapping,Iterator
from types import MappingProxyType
from threading import RLock

_native=None
_lock=RLock()

def configure_native(values):
    global _native
    if not __package__ or not isinstance(values,Mapping) or any(type(k) is not str or type(v) is not str for k,v in values.items()):
        raise ValueError("Invalid native Forge instance configuration")
    required={"CONFIG_ROOT","BACKUP_ROOT","HA_URL","HA_TOKEN","API_KEY","MCP_SERVER_ID","MCP_PUBLIC_ORIGIN","MCP_OAUTH_LOGIN_SECRET"}
    if not required<=values.keys() or any(not values[k] for k in required-{"MCP_PUBLIC_ORIGIN"}):
        raise ValueError("Incomplete native Forge instance")
    with _lock:
        if _native is not None:raise RuntimeError("Forge instance already configured")
        _native=MappingProxyType(dict(values))

class InstanceSettings(Mapping):
    @staticmethod
    def _values():
        with _lock:return _native if _native is not None else os.environ
    def __getitem__(self,key):return self._values()[key]
    def __iter__(self):return iter(self._values())
    def __len__(self):return len(self._values())

settings=InstanceSettings()

def native_configured():
    with _lock:return _native is not None
