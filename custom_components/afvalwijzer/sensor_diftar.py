"""Afvalwijzer diftar sensor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util, slugify

from .common.sensor_utils import address_key, build_device_info, make_unique_id
from .const.const import (
    ATTR_LAST_COLLECTION_DATE,
    ATTR_LAST_COLLECTION_VOLUME,
    DIFTAR_KEY,
    SENSOR_PREFIX,
)


class DiftarSensor(CoordinatorEntity, SensorEntity):
    """How often restafval was collected this year."""

    _attr_has_entity_name = True
    _attr_translation_key = DIFTAR_KEY
    _attr_icon = "mdi:counter"
    # Starts at 0 again every year.
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: Any, config: dict[str, Any]) -> None:
        """Initialize the diftar sensor."""
        super().__init__(coordinator)
        self.entity_id = (
            f"sensor.{slugify(f'{SENSOR_PREFIX}{address_key(config)}_{DIFTAR_KEY}')}"
        )
        self._attr_unique_id = make_unique_id(config, DIFTAR_KEY)
        self._attr_device_info = build_device_info(config)

    @property
    def _diftar_data(self) -> dict[str, Any] | None:
        """Return the data, unless it is still that of last year."""
        data = self.coordinator.data
        return data if data and data["year"] == dt_util.now().year else None

    @property
    def available(self) -> bool:
        """Return False while there is no count for this year."""
        return super().available and self._diftar_data is not None

    @property
    def native_value(self) -> int | None:
        """Return the number of collections this year."""
        data = self._diftar_data
        return data["count"] if data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the date and the container volume (liters) of the last collection."""
        data = self._diftar_data or {}
        return {
            ATTR_LAST_COLLECTION_DATE: data.get("last_collection_date"),
            ATTR_LAST_COLLECTION_VOLUME: data.get("last_collection_volume"),
        }
