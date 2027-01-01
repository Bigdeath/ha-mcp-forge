"""Bounded in-memory read-only Zigbee2MQTT MQTT logging."""
from collections import deque
from datetime import datetime, timezone
import json
import re
import threading
import time

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

MAX_ROWS = 500
MAX_AGE = 3600
MAX_PAYLOAD = 8192
SECRET = re.compile(r"(?i)(\b(?:password|token|secret|api[_-]?key|authorization)\b\s*[:=]\s*)(?:\"[^\"]*\"|[^\s,;]+)")
BASE_TOPIC = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){0,7}\Z")


def validate_base_topic(value):
    if not isinstance(value, str) or len(value) > 160 or not BASE_TOPIC.fullmatch(value):
        raise ValueError("Invalid MQTT base topic")
    return value


class LiveZ2MLogs:
    def __init__(self, hass):
        self.hass = hass
        self.rows = deque(maxlen=MAX_ROWS)
        self.lock = threading.Lock()
        self.unsubscribe = None
        self.started = None
        self.topic = None
        self.dropped = 0
        self.received_total = 0
        self.last_received = None

    async def start(self, base_topic):
        self.close()
        if not base_topic:
            return
        self.topic = validate_base_topic(base_topic) + "/bridge/logging"
        if not any(e.state.value == "loaded" for e in self.hass.config_entries.async_entries("mqtt")):
            return
        from homeassistant.components import mqtt
        try:
            self.unsubscribe = await mqtt.async_subscribe(self.hass, self.topic, self.receive, qos=0, encoding=None)
        except (HomeAssistantError, RuntimeError, ValueError, KeyError, OSError):
            return
        self.started = datetime.now(timezone.utc).isoformat()

    @callback
    def receive(self, msg):
        payload = msg.payload
        if msg.topic != self.topic or msg.retain or not isinstance(payload, (str, bytes)) or len(payload) > MAX_PAYLOAD:
            return
        try:
            row = json.loads(payload)
            level = row["level"]
            message = row["message"]
            if level not in ("debug", "info", "warning", "error", "warn") or not isinstance(message, str):
                return
        except (ValueError, KeyError, TypeError):
            return
        if level == "warn":
            level = "warning"
        message = SECRET.sub(r"\1[REDACTED]", message[:1024]).replace("\n", " ").replace("\r", " ")
        if re.search(r"(?i)bearer\s+\S+|https?://[^/\s]+@|(?:passwd|credential|private.?key|network.?key|install.?code)\s*[:=]",message):message="[REDACTED]"
        now = time.monotonic()
        received = datetime.now(timezone.utc).isoformat()
        with self.lock:
            self.received_total += 1
            self.last_received = received
            if len(self.rows) == MAX_ROWS:
                self.dropped += 1
            self.rows.append((now, received, level, message))

    def status(self):
        with self.lock:
            self._expire()
            return {"topic": self.topic, "subscribed": self.unsubscribe is not None, "received": len(self.rows),
                    "started": self.started, "dropped": self.dropped, "received_total": self.received_total,
                    "last_received": self.last_received, "capacity": MAX_ROWS, "max_age_seconds": MAX_AGE}

    def _expire(self):
        now = time.monotonic()
        while self.rows and now - self.rows[0][0] > MAX_AGE:
            self.rows.popleft()
            self.dropped += 1

    def read(self, query):
        with self.lock:
            self._expire()
            available = self.unsubscribe is not None
            if not available:
                return {"status": "unavailable", "source": "zigbee2mqtt-mqtt-live", "lines": [], "returned": 0, "coverage_complete": False,
                        "topic": self.topic, "subscribed": False, "received_total": 0, "last_received": None}
            selected = [f"[{received}] {level}: {message}" for _, received, level, message in self.rows
                        if (not query.level or level == query.level) and (not query.search or query.search.casefold() in message.casefold())]
            lines = selected[-min(query.lines or 25, MAX_ROWS):]
            return {"status": "ok", "source": "zigbee2mqtt-mqtt-live", "lines": lines, "returned": len(lines),
                    "matched": len(selected), "received": len(self.rows), "started": self.started, "dropped": self.dropped,
                    "topic": self.topic, "subscribed": True, "received_total": self.received_total, "last_received": self.last_received,
                    "coverage_complete": False, "timestamp_kind": "received_utc", "next_cursor": None,
                    "note": "In-memory recent messages only; retained messages ignored. Use history for older or debug logs."}

    @callback
    def close(self):
        if self.unsubscribe:
            self.unsubscribe()
            self.unsubscribe = None
        with self.lock:
            self.rows.clear()
            self.started = None
            self.topic = None
            self.dropped = 0
            self.received_total = 0
            self.last_received = None
