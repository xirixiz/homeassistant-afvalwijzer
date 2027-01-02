"""Repairs for Afvalwijzer."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigEntry, OperationNotAllowed
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import entity_registry as er

from .collector.main_collector import MainCollector
from .common.duo_containers import safe_parse_duo_containers
from .common.main_functions import WASTE_TYPE_MAPPING
from .common.moved_municipalities import suggest_new_provider
from .common.sensor_utils import (
    RESERVED_SENSOR_KIND_KEYS,
    address_label,
    make_unique_id,
)
from .config_flow import ALL_COLLECTORS, unique_id_from
from .const.const import (
    COLLECTOR_LABELS,
    CONF_COLLECTOR,
    CONF_DIFTAR_CODE,
    CONF_DUO_CONTAINERS,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_STREET_NAME,
    CONF_SUFFIX,
    DEFAULT_DEFAULT_LABEL,
    DEPRECATED_PROVIDERS,
    DOMAIN,
    SENSOR_COLLECTORS_MIJNAFVALWIJZER,
    SENSOR_COLLECTORS_RECYCLEAPP,
    SPLIT_PROVIDERS,
)

_LOGGER = logging.getLogger(__name__)


def _known_sensor_types(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    """Return every type a sensor of this entry can have been created for."""
    types = {*WASTE_TYPE_MAPPING.values(), *RESERVED_SENSOR_KIND_KEYS}
    duo_containers = safe_parse_duo_containers(entry.options.get(CONF_DUO_CONTAINERS))
    types.update(container.key for container in duo_containers)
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


class _SwitchProviderRepairFlow(RepairsFlow):
    """Base for a repair that moves an entry to another provider."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the repair flow."""
        self._entry_id = entry_id

    async def _async_switch(self, entry: ConfigEntry, provider: str) -> FlowResult:
        """Move the entry and its sensors to the new provider."""
        new_data = {**entry.data, CONF_COLLECTOR: provider}
        if provider not in SENSOR_COLLECTORS_MIJNAFVALWIJZER:
            # Without the code, the setup removes the diftar sensor
            new_data.pop(CONF_DIFTAR_CODE, None)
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


class SplitProviderRepairFlow(_SwitchProviderRepairFlow):
    """Let the user choose the successor of a provider that was split up."""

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


def _has_schedule(data: dict[str, Any], provider: str) -> bool:
    """Return whether the provider has pickups for the address (blocking)."""
    try:
        collector = MainCollector(
            provider,
            data.get(CONF_POSTAL_CODE),
            data.get(CONF_HOUSE_NUMBER),
            data.get(CONF_SUFFIX, ""),
            data.get(CONF_STREET_NAME, ""),
            exclude_pickup_today=False,
            exclude_list="",
            default_label=DEFAULT_DEFAULT_LABEL,
        )
    except Exception as err:
        _LOGGER.debug("No schedule from %s (%s)", provider, type(err).__name__)
        return False
    return bool(collector.waste_data_raw)


class DeprecatedProviderRepairFlow(_SwitchProviderRepairFlow):
    """Move an entry from a provider that was replaced to its replacement."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Start the flow; the input here is the issue, not an answer."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for confirmation, and switch if the replacement knows the address."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_found")

        provider = entry.data[CONF_COLLECTOR]
        if provider not in DEPRECATED_PROVIDERS:
            # Already switched by reconfiguring the entry
            return self.async_create_entry(data={})

        new_provider = DEPRECATED_PROVIDERS[provider]
        errors: dict[str, str] = {}
        if user_input is not None:
            if await self.hass.async_add_executor_job(
                _has_schedule, dict(entry.data), new_provider
            ):
                return await self._async_switch(entry, new_provider)
            errors["base"] = "no_schedule"

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={
                "address": address_label(dict(entry.data)),
                "provider": COLLECTOR_LABELS[provider],
                "new_provider": COLLECTOR_LABELS[new_provider],
            },
        )


class UnknownAddressRepairFlow(_SwitchProviderRepairFlow):
    """Let the user choose a new provider when the current one dropped the address."""

    def __init__(self, entry_id: str, provider: str) -> None:
        """Initialize the repair flow."""
        super().__init__(entry_id)
        self._provider = provider

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Start the flow; the input here is the issue, not an answer."""
        return await self.async_step_provider()

    async def async_step_provider(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for the new provider, and switch if it knows the address."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_found")
        if entry.data[CONF_COLLECTOR] != self._provider:
            # Already switched by reconfiguring the entry
            return self.async_create_entry(data={})

        errors: dict[str, str] = {}
        if user_input is not None:
            chosen = user_input[CONF_COLLECTOR]
            if await self.hass.async_add_executor_job(
                _has_schedule, dict(entry.data), chosen
            ):
                return await self._async_switch(entry, chosen)
            errors["base"] = "no_schedule"
        else:
            chosen = suggest_new_provider(str(entry.data.get(CONF_POSTAL_CODE, "")))

        # RecycleApp is Belgian and needs a street name
        excluded = {
            self._provider,
            *SPLIT_PROVIDERS,
            *DEPRECATED_PROVIDERS,
            *SENSOR_COLLECTORS_RECYCLEAPP,
        }
        return self.async_show_form(
            step_id="provider",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_COLLECTOR, default=chosen or vol.UNDEFINED): (
                        vol.In(
                            [name for name in ALL_COLLECTORS if name not in excluded]
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "address": address_label(dict(entry.data)),
                "provider": self._provider,
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the flow that fixes an issue."""
    data = data or {}
    entry_id = str(data.get("entry_id", ""))
    if issue_id.startswith("unknown_address_"):
        return UnknownAddressRepairFlow(entry_id, str(data.get("provider", "")))
    if issue_id.startswith("provider_deprecated_"):
        return DeprecatedProviderRepairFlow(entry_id)
    return SplitProviderRepairFlow(entry_id)
