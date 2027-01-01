"""The repair for a provider that was split up, in a real Home Assistant."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.afvalwijzer.const.const import (
    CONF_COLLECTOR,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_SUFFIX,
    DOMAIN,
    SENSOR_COLLECTORS_OPZET,
    SPLIT_PROVIDERS,
)
from custom_components.afvalwijzer.repairs import async_create_fix_flow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

OPZET = "custom_components.afvalwijzer.collector.opzet"


@pytest.fixture(autouse=True)
def _provider():
    """Fake the schedule, including a type the mapping doesn't know."""
    day = (dt_util.now().date() + timedelta(days=2)).isoformat()
    raw = [{"type": "gft", "date": day}, {"type": "onbekend afval", "date": day}]
    with (
        patch(f"{OPZET}.get_waste_data_raw", return_value=raw) as getter,
        patch(f"{OPZET}.get_notification_data_raw", return_value=[]),
    ):
        yield getter


def _entry(hass, provider="middelburg-vlissingen", postal_code="4388KD"):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_COLLECTOR: provider,
            CONF_POSTAL_CODE: postal_code,
            CONF_HOUSE_NUMBER: "198",
            CONF_SUFFIX: "",
        },
        unique_id=f"{provider}:{postal_code}:198",
    )
    entry.add_to_hass(hass)
    return entry


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def _issue(hass, entry):
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"provider_split_{entry.entry_id}"
    )


async def _flow(hass, entry):
    flow = await async_create_fix_flow(
        hass, f"provider_split_{entry.entry_id}", {"entry_id": entry.entry_id}
    )
    flow.hass = hass
    return flow


def _entities(hass, entry):
    registry = er.async_get(hass)
    return {
        item.entity_id: item.unique_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    }


def test_successors_are_providers():
    """Every successor can really be used."""
    for provider, successors in SPLIT_PROVIDERS.items():
        assert {provider, *successors} <= SENSOR_COLLECTORS_OPZET.keys()


async def test_only_a_split_provider_raises_the_repair(hass):
    """The old provider keeps working, and gets a fixable repair."""
    old, new = _entry(hass), _entry(hass, "vlissingen", "4381AA")
    await _setup(hass, old)

    assert old.state is ConfigEntryState.LOADED
    assert new.state is ConfigEntryState.LOADED
    assert _issue(hass, old).is_fixable
    assert _issue(hass, new) is None


async def test_the_repair_is_raised_when_the_provider_fails(hass, _provider):
    """An entry that can't be set up any more needs the repair the most."""
    _provider.side_effect = ValueError("down")
    entry = _entry(hass)
    await _setup(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, entry) is not None


@pytest.mark.parametrize(
    ("postal_code", "expected"),
    [("4335SW", "middelburg"), ("4341AA", "middelburg"), ("4388KD", "vlissingen")],
)
async def test_the_municipality_is_preselected(hass, postal_code, expected):
    """The postal code decides which municipality is filled in."""
    entry = _entry(hass, postal_code=postal_code)
    result = await (await _flow(hass, entry)).async_step_init()

    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"]({}) == {CONF_COLLECTOR: expected}


async def test_switching_keeps_every_entity(hass):
    """All entities keep their entity id, none is created or left behind."""
    entry = _entry(hass)
    await _setup(hass, entry)
    before = _entities(hass, entry)
    assert any("onbekend_afval" in entity_id for entity_id in before)

    result = await (await _flow(hass, entry)).async_step_provider(
        {CONF_COLLECTOR: "vlissingen"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_COLLECTOR] == "vlissingen"
    assert entry.unique_id == "vlissingen:4388KD:198"
    after = _entities(hass, entry)
    assert after.keys() == before.keys()
    assert all(
        after[entity_id] != before[entity_id]
        for entity_id in before
        if entity_id.startswith("sensor.")
    )
    assert all(hass.states.get(entity_id).state != "unavailable" for entity_id in after)
    assert _issue(hass, entry) is None


async def test_an_address_that_is_already_configured_is_left_alone(hass):
    """Switching doesn't create a second entry for the same address."""
    entry = _entry(hass)
    _entry(hass, "vlissingen")

    result = await (await _flow(hass, entry)).async_step_provider(
        {CONF_COLLECTOR: "vlissingen"}
    )

    assert result["reason"] == "already_configured"
    assert entry.data[CONF_COLLECTOR] == "middelburg-vlissingen"


async def test_an_entry_that_cannot_be_unloaded_is_left_alone(hass):
    """Nothing changes when the unload fails."""
    entry = _entry(hass)
    await _setup(hass, entry)
    with patch.object(hass.config_entries, "async_unload", return_value=False):
        result = await (await _flow(hass, entry)).async_step_provider(
            {CONF_COLLECTOR: "vlissingen"}
        )

    assert result["reason"] == "cannot_unload"
    assert entry.data[CONF_COLLECTOR] == "middelburg-vlissingen"


async def test_removing_the_entry_removes_the_repair(hass):
    """No repair stays behind, and an open repair flow ends."""
    entry = _entry(hass)
    await _setup(hass, entry)
    flow = await _flow(hass, entry)
    await hass.config_entries.async_remove(entry.entry_id)

    assert _issue(hass, entry) is None
    assert (await flow.async_step_init())["reason"] == "entry_not_found"


async def test_an_entry_that_was_already_switched_needs_nothing(hass):
    """Reconfiguring the entry by hand also solves it."""
    entry = _entry(hass, "vlissingen")
    result = await (await _flow(hass, entry)).async_step_init()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_home_assistant_finds_and_finishes_the_repair(hass):
    """The repair works through Home Assistant's own repairs integration."""
    assert await async_setup_component(hass, "repairs", {})
    entry = _entry(hass, postal_code="4335SW")
    await _setup(hass, entry)
    manager = hass.data["repairs"].flow_manager

    form = await manager.async_init(
        DOMAIN, data={"issue_id": f"provider_split_{entry.entry_id}"}
    )
    assert form["type"] is FlowResultType.FORM
    result = await manager.async_configure(
        form["flow_id"], {CONF_COLLECTOR: "middelburg"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_COLLECTOR] == "middelburg"
    assert _issue(hass, entry) is None
