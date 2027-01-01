"""Private atomic credential storage with acknowledged durable writes.

HA Store can defer writes during shutdown or log and suppress write failures.
Rotation requires a successful durable invalidation before network I/O.
"""
import json
import os
import re
import stat
import tempfile
from pathlib import Path


class CredentialStore:
    def __init__(self, hass, storage_id):
        if not re.fullmatch(r'[0-9a-f]{32}', storage_id):
            raise ValueError('Invalid storage key')
        self.hass = hass
        self.path = Path(hass.config.path('.storage', 'ha_mcp_forge.' + storage_id))

    def _load(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, 'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 32768:
                raise ValueError('Invalid credential file')
            data = f.read(32769)
        if len(data) > 32768:
            raise ValueError('Credential file too large')
        return json.loads(data)

    def _sync_dir(self):
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _save(self, data):
        raw = json.dumps(data, allow_nan=False, separators=(',', ':')).encode()
        if len(raw) > 32768:
            raise ValueError('Credential data too large')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.forge-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, self.path)
            self._sync_dir()
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def _remove(self):
        self.path.unlink(missing_ok=True)
        if self.path.parent.exists():
            self._sync_dir()

    async def async_load(self):
        return await self.hass.async_add_executor_job(self._load)

    async def async_save(self, data):
        await self.hass.async_add_executor_job(self._save, data)

    async def async_remove(self):
        await self.hass.async_add_executor_job(self._remove)
