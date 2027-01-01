"""Repairs for Afvalwijzer."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigEntry, OperationNotAllowed
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import entity_registry as er

from .common.main_functions import WASTE_TYPE_MAPPING
from .common.sensor_utils import (
    RESERVED_SENSOR_KIND_KEYS,
    address_label,
    make_unique_id,
)
from .config_flow import unique_id_from
from .const.const import CONF_COLLECTOR, CONF_POSTAL_CODE, DOMAIN, SPLIT_PROVIDERS


def _known_sensor_types(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    """Return every type a sensor of this entry can have been created for."""
    types = {*WASTE_TYPE_MAPPING.values(), *RESERVED_SENSOR_KIND_KEYS}
    # Types the mapping doesn't know are only found in the fetched schedule.
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("coordinator")
    if coordinator is not None:
        types.update(coordinator.waste_data_with_today or {})
        types.update(coordinator.waste_data_custom or {})
    return types


@callback
def _migrate_sensors(
    hass: HomeAssistant,
    entry: ConfigEntry,
    new_data: dict[str, Any],
    sensor_types: set[str],
) -> None:
    """Give the sensors their new unique id, so they keep their name and history.

    The unique id is a hash that includes the provider, so the old ids are
    recalculated to find out which sensor is which.
    """
    old_data = dict(entry.data)
    new_ids = {
        make_unique_id(old_data, sensor_type): make_unique_id(new_data, sensor_type)
        for sensor_type in sensor_types
    }
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        new_id = new_ids.get(entity.unique_id)
        if new_id and not registry.async_get_entity_id(entity.domain, DOMAIN, new_id):
            registry.async_update_entity(entity.entity_id, new_unique_id=new_id)


class SplitProviderRepairFlow(RepairsFlow):
    """Let the user choose the successor of a provider that was split up."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the repair flow."""
        self._entry_id = entry_id

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Start the flow; the input here is the issue, not an answer."""
        return await self.async_step_provider()

    async def async_step_provider(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for the new provider and switch the entry to it."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_found")

        provider = entry.data[CONF_COLLECTOR]
        if provider not in SPLIT_PROVIDERS:
            # Already switched by reconfiguring the entry
            return self.async_create_entry(data={})

        if user_input is not None:
            return await self._async_switch(entry, user_input[CONF_COLLECTOR])

        successors = SPLIT_PROVIDERS[provider]
        postal_code = str(entry.data.get(CONF_POSTAL_CODE, ""))
        suggested = next(
            (
                name
                for name, prefixes in successors.items()
                if postal_code.startswith(prefixes)
            ),
            vol.UNDEFINED,
        )
        return self.async_show_form(
            step_id="provider",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_COLLECTOR, default=suggested): vol.In(
                        {name: name.capitalize() for name in successors}
                    )
                }
            ),
            description_placeholders={
                "address": address_label(dict(entry.data)),
                "provider": provider,
            },
        )

    async def _async_switch(self, entry: ConfigEntry, provider: str) -> FlowResult:
        """Move the entry and its sensors to the new provider."""
        new_data = {**entry.data, CONF_COLLECTOR: provider}
        new_unique_id = unique_id_from(new_data)
        if any(
            other.unique_id == new_unique_id
            for other in self.hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != entry.entry_id
        ):
            return self.async_abort(reason="already_configured")

        # Collected first: unloading drops the coordinator
        sensor_types = _known_sensor_types(self.hass, entry)
        try:
            unloaded = await self.hass.config_entries.async_unload(entry.entry_id)
        except OperationNotAllowed:
            unloaded = False
        if not unloaded:
            return self.async_abort(reason="cannot_unload")

        _migrate_sensors(self.hass, entry, new_data, sensor_types)
        self.hass.config_entries.async_update_entry(
            entry, data=new_data, unique_id=new_unique_id
        )
        await self.hass.config_entries.async_setup(entry.entry_id)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the flow that fixes an issue."""
    return SplitProviderRepairFlow(str((data or {}).get("entry_id", "")))
