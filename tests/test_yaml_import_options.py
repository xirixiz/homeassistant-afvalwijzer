"""Entries imported from YAML follow a change of provider or address."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.afvalwijzer.const.const import (
    CONF_COLLECTOR,
    CONF_EXCLUDE_LIST,
    CONF_FRIENDLY_NAME,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_STREET_NAME,
    CONF_SUFFIX,
    DOMAIN,
    ENTRY_DATA_KEYS,
)
from custom_components.afvalwijzer.repairs import async_create_fix_flow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

OPZET = "custom_components.afvalwijzer.collector.opzet"
YAML = {
    CONF_COLLECTOR: "middelburg-vlissingen",
    CONF_POSTAL_CODE: "4388 kd",
    CONF_HOUSE_NUMBER: "198",
    CONF_SUFFIX: "a",
    CONF_STREET_NAME: "",
    CONF_FRIENDLY_NAME: "Thuis",
    CONF_EXCLUDE_LIST: "papier",
}


@pytest.fixture(autouse=True)
def provider():
    """Fake the schedule of every Opzet provider."""
    day = (dt_util.now().date() + timedelta(days=2)).isoformat()
    raw = [{"type": "gft", "date": day}, {"type": "papier", "date": day}]
    with (
        patch(f"{OPZET}.get_waste_data_raw", return_value=raw) as getter,
        patch(f"{OPZET}.get_notification_data_raw", return_value=[]),
    ):
        yield getter


def _old_import(hass, **data):
    """Return an entry as older versions imported it: the YAML is in the options too."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**YAML, CONF_POSTAL_CODE: "4388KD", CONF_SUFFIX: "A", **data},
        options=YAML,
        unique_id="middelburg-vlissingen:4388KD:198:A",
    )
    entry.add_to_hass(hass)
    return entry


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED


def _entities(hass, entry):
    return {
        item.entity_id: item.unique_id
        for item in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }


def _used_config(hass, entry):
    return hass.data[DOMAIN][entry.entry_id]["coordinator"].config


async def _switch_to_vlissingen(hass, entry):
    flow = await async_create_fix_flow(
        hass, f"provider_split_{entry.entry_id}", {"entry_id": entry.entry_id}
    )
    flow.hass = hass
    await flow.async_step_provider({CONF_COLLECTOR: "vlissingen"})
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_the_address_leaves_the_options_and_the_options_stay(hass):
    """The copy of the address goes; what really is an option is kept."""
    entry = _old_import(hass)
    await _setup(hass, entry)

    assert not set(entry.options) & set(ENTRY_DATA_KEYS)
    assert entry.options[CONF_EXCLUDE_LIST] == "papier"
    assert _used_config(hass, entry)[CONF_FRIENDLY_NAME] == "Thuis"


async def test_the_repair_switches_an_old_import(hass):
    """The new provider is really used, also after a restart, by the same sensors."""
    entry = _old_import(hass)
    await _setup(hass, entry)
    before = _entities(hass, entry)

    await _switch_to_vlissingen(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _used_config(hass, entry)[CONF_COLLECTOR] == "vlissingen"
    assert _entities(hass, entry).keys() == before.keys()


async def test_the_repair_switches_a_new_import(hass):
    """The same for an entry that is imported now."""
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "import"}, data=dict(YAML)
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    (entry,) = hass.config_entries.async_entries(DOMAIN)

    await _switch_to_vlissingen(hass, entry)

    assert _used_config(hass, entry)[CONF_COLLECTOR] == "vlissingen"


async def test_an_earlier_change_takes_effect(hass):
    """A change that the options kept undoing is applied after the update."""
    entry = _old_import(hass, **{CONF_COLLECTOR: "vlissingen", CONF_SUFFIX: ""})
    await _setup(hass, entry)

    assert _used_config(hass, entry)[CONF_COLLECTOR] == "vlissingen"
    assert _used_config(hass, entry)[CONF_SUFFIX] == ""


async def test_sensors_keep_their_id_when_the_options_are_cleaned(hass):
    """The address as typed in YAML and the cleaned one give the same sensors."""
    entry = _old_import(hass)
    with patch("custom_components.afvalwijzer.ENTRY_DATA_KEYS", ()):
        await _setup(hass, entry)
    assert CONF_POSTAL_CODE in entry.options
    before = _entities(hass, entry)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert CONF_POSTAL_CODE not in entry.options
    assert _entities(hass, entry) == before
