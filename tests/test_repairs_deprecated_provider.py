"""The repair for a provider that was replaced, in a real Home Assistant."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.afvalwijzer.config_flow import (
    ALL_COLLECTORS,
    COLLECTOR_CHOICES,
    _resolve_collector,
)
from custom_components.afvalwijzer.const.const import (
    CONF_COLLECTOR,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_SUFFIX,
    DEPRECATED_PROVIDERS,
    DOMAIN,
    SPLIT_PROVIDERS,
)
from custom_components.afvalwijzer.repairs import async_create_fix_flow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util

COLLECTOR = "custom_components.afvalwijzer.collector"


@pytest.fixture
def schedules():
    """Fake the schedule per provider; None makes the provider fail."""
    day = (dt_util.now().date() + timedelta(days=2)).isoformat()
    pickups = [{"type": "gft", "date": day}, {"type": "onbekend afval", "date": day}]
    data = dict.fromkeys(ALL_COLLECTORS, pickups)

    def _get(provider, *_args, **_kwargs):
        if data[provider] is None:
            raise ValueError("down")
        return data[provider]

    with (
        patch(f"{COLLECTOR}.opzet.get_waste_data_raw", side_effect=_get),
        patch(f"{COLLECTOR}.ximmio.get_waste_data_raw", side_effect=_get),
        patch(f"{COLLECTOR}.opzet.get_notification_data_raw", return_value=[]),
    ):
        yield data


def _entry(hass, provider="suez"):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_COLLECTOR: provider,
            CONF_POSTAL_CODE: "1234AB",
            CONF_HOUSE_NUMBER: "1",
            CONF_SUFFIX: "",
        },
        unique_id=f"{provider}:1234AB:1",
    )
    entry.add_to_hass(hass)
    return entry


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def _issue(hass, entry):
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"provider_deprecated_{entry.entry_id}"
    )


async def _flow(hass, entry):
    flow = await async_create_fix_flow(
        hass, f"provider_deprecated_{entry.entry_id}", {"entry_id": entry.entry_id}
    )
    flow.hass = hass
    return flow


def _entities(hass, entry):
    registry = er.async_get(hass)
    return {
        item.entity_id: item.unique_id
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    }


def test_replacements_are_current_providers():
    """A replacement is offered, and isn't deprecated or split up itself."""
    old = {*DEPRECATED_PROVIDERS, *SPLIT_PROVIDERS}

    assert old <= set(ALL_COLLECTORS)
    assert set(DEPRECATED_PROVIDERS.values()) <= set(ALL_COLLECTORS) - old
    assert not old & set(COLLECTOR_CHOICES.values())


def test_a_deprecated_provider_is_only_kept_by_an_entry_that_uses_it():
    """Typing the old name in a new setup gives the replacement."""
    assert _resolve_collector("Suez") == "prezero"
    assert _resolve_collector("westland") == "hvc"
    assert _resolve_collector("Suez", "suez") == "suez"
    assert _resolve_collector("Suez", "hvc") == "prezero"


@pytest.mark.usefixtures("enable_custom_integrations", "schedules")
async def test_only_a_deprecated_provider_raises_the_repair(hass):
    """The entry keeps working, and gets a fixable repair with readable names."""
    old, new = _entry(hass), _entry(hass, "hvc")
    await _setup(hass, old)

    assert old.state is ConfigEntryState.LOADED
    assert new.state is ConfigEntryState.LOADED
    assert _issue(hass, new) is None
    issue = _issue(hass, old)
    assert issue.is_fixable
    assert issue.translation_placeholders["provider"] == "Suez"
    assert issue.translation_placeholders["new_provider"] == "PreZero"


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(("old", "new"), DEPRECATED_PROVIDERS.items())
async def test_switching_keeps_every_entity(hass, schedules, old, new):
    """Every entity keeps its entity id, and the repair is gone."""
    entry = _entry(hass, old)
    await _setup(hass, entry)
    before = _entities(hass, entry)
    assert any("onbekend_afval" in entity_id for entity_id in before)

    flow = await _flow(hass, entry)
    form = await flow.async_step_init({"issue_id": "x"})
    assert form["type"] is FlowResultType.FORM
    assert entry.data[CONF_COLLECTOR] == old
    result = await flow.async_step_confirm({})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_COLLECTOR] == new
    assert entry.unique_id == f"{new}:1234AB:1"
    after = _entities(hass, entry)
    # Some providers have notifications as well; nothing else may be added
    assert before.keys() <= after.keys()
    assert all("notifications" in key for key in after.keys() - before.keys())
    sensors = [key for key in before if key.startswith("sensor.")]
    assert all(after[key] != before[key] for key in sensors)
    assert _issue(hass, entry) is None


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_provider_that_stopped_working_can_be_switched(hass, schedules):
    """The repair is raised and works while the setup fails."""
    schedules["berkelland"] = None
    entry = _entry(hass, "berkelland")
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, entry) is not None

    await (await _flow(hass, entry)).async_step_confirm({})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_COLLECTOR] == "twentemilieu"


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize("answer", [None, []])
async def test_nothing_changes_without_a_schedule(hass, schedules, answer):
    """A replacement that fails or has no pickups is not switched to."""
    schedules["prezero"] = answer
    entry = _entry(hass)
    await _setup(hass, entry)

    result = await (await _flow(hass, entry)).async_step_confirm({})

    assert result["errors"] == {"base": "no_schedule"}
    assert entry.data[CONF_COLLECTOR] == "suez"
    assert _issue(hass, entry) is not None


@pytest.mark.usefixtures("enable_custom_integrations", "schedules")
async def test_the_address_may_already_have_the_replacement(hass):
    """Two entries for one address and provider are not possible."""
    entry = _entry(hass)
    _entry(hass, "prezero")
    await _setup(hass, entry)

    result = await (await _flow(hass, entry)).async_step_confirm({})

    assert result["reason"] == "already_configured"
    assert entry.data[CONF_COLLECTOR] == "suez"


@pytest.mark.usefixtures("enable_custom_integrations", "schedules")
async def test_an_open_repair_of_a_changed_or_removed_entry(hass):
    """The flow ends when there is nothing left to switch; removal drops the issue."""
    entry = _entry(hass)
    await _setup(hass, entry)
    flow = await _flow(hass, entry)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_COLLECTOR: "hvc"}
    )
    assert (await flow.async_step_init())["type"] is FlowResultType.CREATE_ENTRY

    await hass.config_entries.async_remove(entry.entry_id)
    assert (await flow.async_step_init())["reason"] == "entry_not_found"
    assert _issue(hass, entry) is None
