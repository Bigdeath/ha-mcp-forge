"""HA MCP Forge operational counters (never model billing or credentials)."""
from datetime import datetime
from homeassistant.components.sensor import SensorEntity, SensorStateClass, SensorDeviceClass
from homeassistant.const import UnitOfTime
from .diagnostics_entities import ForgeDiagnosticEntity

# High-frequency time windows are opt-in, keeping recorder churn small.
SENSORS = {
    "last_successful_access": (None, True),
    "requests_total": (SensorStateClass.TOTAL_INCREASING, True),
    "failures_total": (SensorStateClass.TOTAL_INCREASING, True),
    "estimated_input_total": (SensorStateClass.TOTAL_INCREASING, False),
    "estimated_output_total": (SensorStateClass.TOTAL_INCREASING, False),
    "requests_minute": (SensorStateClass.MEASUREMENT, False),
    "requests_hour": (SensorStateClass.MEASUREMENT, False),
    "requests_day": (SensorStateClass.MEASUREMENT, False),
    "requests_month": (SensorStateClass.MEASUREMENT, False),
    "discarded_statistics": (None, False),
    "mean_processing_time_ms": (SensorStateClass.MEASUREMENT, False),
}


class ForgeSensor(ForgeDiagnosticEntity, SensorEntity):
    def __init__(self, coordinator, key, state_class, enabled):
        super().__init__(coordinator, key, enabled=enabled)
        self._attr_state_class = state_class
        if key == "last_successful_access":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        if key == "mean_processing_time_ms":
            self._attr_device_class = SensorDeviceClass.DURATION
            self._attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS

    @property
    def native_value(self):
        value=(self.coordinator.data or {}).get(self.key)
        return datetime.fromisoformat(value) if self.key=="last_successful_access" and value is not None else value


from .access_entities import AccessDiagnostic,register_access_entities

class AccessSensor(AccessDiagnostic,SensorEntity):
    def __init__(self,coordinator,access,key):
        super().__init__(coordinator,access,key)
        if key=="last_successful_access":self._attr_device_class=SensorDeviceClass.TIMESTAMP
        else:self._attr_state_class=SensorStateClass.TOTAL_INCREASING
    @property
    def native_value(self):
        value=(self.access or {}).get(self.key.removeprefix("access_"))
        return datetime.fromisoformat(value) if self.key=="access_last_successful_access" and value else value if self.key!="access_requests" else value or 0

async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data.diagnostics
    async_add_entities([ForgeSensor(coordinator, key, state_class, enabled)
                        for key, (state_class, enabled) in SENSORS.items()])

    register_access_entities(hass,entry,async_add_entities,lambda c,a:[AccessSensor(c,a,k) for k in ("requests","last_successful_access")],"sensor")
