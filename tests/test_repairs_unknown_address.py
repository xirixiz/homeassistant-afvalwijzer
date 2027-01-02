"""The repair for an address the provider dropped, in a real Home Assistant."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.afvalwijzer.common.errors import UnknownAddressError
from custom_components.afvalwijzer.common.moved_municipalities import (
    _NEW_PROVIDERS,
    suggest_new_provider,
)
from custom_components.afvalwijzer.config_flow import ALL_COLLECTORS
from custom_components.afvalwijzer.const.const import (
    CONF_COLLECTOR,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_SUFFIX,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

COLLECTOR = "custom_components.afvalwijzer.collector"
UNKNOWN = UnknownAddressError("no data")


def _raw():
    day = (dt_util.now().date() + timedelta(days=2)).isoformat()
    return [{"type": "gft", "date": day}]


@pytest.fixture(autouse=True)
def old():
    """Fake mijnafvalwijzer, which dropped the address."""
    with (
        patch(f"{COLLECTOR}.mijnafvalwijzer.get_waste_data_raw") as getter,
        patch(
            f"{COLLECTOR}.mijnafvalwijzer.get_notification_data_raw", return_value=[]
        ),
    ):
        getter.side_effect = UNKNOWN
        yield getter


@pytest.fixture(autouse=True)
def new():
    """Fake the provider Houten moved to."""
    with patch(
        f"{COLLECTOR}.burgerportaal.get_waste_data_raw", return_value=_raw()
    ) as getter:
        yield getter


def _entry(hass, provider="mijnafvalwijzer", postal_code="3991XC"):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_COLLECTOR: provider,
            CONF_POSTAL_CODE: postal_code,
            CONF_HOUSE_NUMBER: "15",
            CONF_SUFFIX: "",
        },
        unique_id=f"{provider}:{postal_code}:15",
    )
    entry.add_to_hass(hass)
    return entry


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _refresh(hass, after):
    async_fire_time_changed(hass, dt_util.utcnow() + after)
    await hass.async_block_till_done(wait_background_tasks=True)


def _issue(hass, entry):
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"unknown_address_{entry.entry_id}"
    )


async def _start(hass, entry):
    """Start the repair the way the Home Assistant interface does."""
    assert await async_setup_component(hass, "repairs", {})
    manager = hass.data["repairs"].flow_manager
    form = await manager.async_init(
        DOMAIN, data={"issue_id": f"unknown_address_{entry.entry_id}"}
    )
    return manager, form


def test_every_suggestion_is_a_provider():
    """A suggestion can always be chosen."""
    assert set(_NEW_PROVIDERS.values()) <= set(ALL_COLLECTORS)
    assert suggest_new_provider("4254CJ") == "breda"
    assert suggest_new_provider("5685AB") == "best"
    assert suggest_new_provider("2318MD") == "leiden"
    assert suggest_new_provider("1234AB") is None


async def test_an_unknown_address_raises_the_repair(hass):
    """Also when the setup itself can't finish."""
    entry = _entry(hass)
    await _setup(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, entry).is_fixable


async def test_an_outage_does_not_raise_the_repair(hass, old):
    """A provider that is down says nothing about the address."""
    old.side_effect = ValueError("request failed (HTTPError 503)")
    entry = _entry(hass)
    await _setup(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, entry) is None


async def test_the_repair_follows_the_answers_of_the_provider(hass, old):
    """It is raised when the address disappears later, and goes when it returns."""
    old.side_effect = None
    old.return_value = _raw()
    entry = _entry(hass)
    await _setup(hass, entry)
    assert _issue(hass, entry) is None

    old.side_effect = UNKNOWN
    await _refresh(hass, timedelta(hours=4, minutes=1))
    assert _issue(hass, entry) is not None

    old.side_effect = None
    await _refresh(hass, timedelta(hours=4, minutes=8))
    assert _issue(hass, entry) is None


async def test_switching_keeps_every_entity(hass, old):
    """The known new provider is filled in, and the sensors stay the same."""
    old.side_effect = None
    old.return_value = _raw()
    entry = _entry(hass)
    await _setup(hass, entry)
    registry = er.async_get(hass)

    def entity_ids():
        return {
            item.entity_id
            for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        }

    before = entity_ids()
    old.side_effect = UNKNOWN
    await _refresh(hass, timedelta(hours=4, minutes=1))

    manager, form = await _start(hass, entry)
    assert form["type"] is FlowResultType.FORM
    assert form["data_schema"]({}) == {CONF_COLLECTOR: "rmn"}
    result = await manager.async_configure(form["flow_id"], {CONF_COLLECTOR: "rmn"})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_COLLECTOR] == "rmn"
    assert before <= entity_ids()
    gft = next(e for e in before if e.endswith("_gft"))
    assert hass.states.get(gft).state != "unavailable"
    assert not any(entity_id.endswith("_2") for entity_id in entity_ids())
    assert _issue(hass, entry) is None


@pytest.mark.parametrize("answer", [{"return_value": []}, {"side_effect": ValueError}])
async def test_a_provider_without_a_schedule_is_refused(hass, new, answer):
    """The entry is only switched to a provider that knows the address."""
    new.configure_mock(**answer)
    entry = _entry(hass)
    await _setup(hass, entry)
    manager, form = await _start(hass, entry)

    result = await manager.async_configure(form["flow_id"], {CONF_COLLECTOR: "rmn"})

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_schedule"}
    assert entry.data[CONF_COLLECTOR] == "mijnafvalwijzer"
    assert _issue(hass, entry) is not None


async def test_reconfiguring_by_hand_clears_the_repair(hass, new):
    """Another provider clears it, even when that one is down at that moment."""
    new.side_effect = ValueError("down")
    entry = _entry(hass)
    await _setup(hass, entry)
    _, form = await _start(hass, entry)
    flow = hass.data["repairs"].flow_manager._progress[form["flow_id"]]

    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_COLLECTOR: "rmn"}
    )
    await hass.config_entries.async_reload(entry.entry_id)

    assert _issue(hass, entry) is None
    result = await flow.async_step_provider()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_removing_the_entry_removes_the_repair(hass):
    """No repair stays behind, and an open repair flow ends."""
    entry = _entry(hass)
    await _setup(hass, entry)
    _, form = await _start(hass, entry)
    flow = hass.data["repairs"].flow_manager._progress[form["flow_id"]]
    await hass.config_entries.async_remove(entry.entry_id)

    assert _issue(hass, entry) is None
    assert (await flow.async_step_provider())["reason"] == "entry_not_found"
