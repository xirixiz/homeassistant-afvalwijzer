"""Tests for the diftar collections of mijnafvalwijzer.nl."""

from datetime import date, timedelta
import logging
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
import requests

from custom_components.afvalwijzer.collector.diftar import (
    DiftarLoginError,
    DiftarNotAvailableError,
    get_diftar_data,
)
from custom_components.afvalwijzer.config_flow import (
    _address_schema_for,
    _clean_user_input,
    _reconfigure_schema_for,
)
from custom_components.afvalwijzer.const.const import (
    CONF_COLLECTOR,
    CONF_DIFTAR_CODE,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_SUFFIX,
    DOMAIN,
)
from custom_components.afvalwijzer.coordinator_diftar import (
    DIFTAR_INTERVAL,
    DiftarCoordinator,
    supports_diftar,
)
from custom_components.afvalwijzer.repairs import async_create_fix_flow
from custom_components.afvalwijzer.sensor_diftar import DiftarSensor
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .fakes import FakeResponse, FakeSession

CODE = "s3cret-code"
PAGE = "https://www.mijnafvalwijzer.nl/nl/1234AB/1/diftar"
TODAY = date(2026, 12, 30)
GET_DIFTAR = "custom_components.afvalwijzer.coordinator_diftar.get_diftar_data"
GETTER = "custom_components.afvalwijzer.collector.mijnafvalwijzer.get_waste_data_raw"
GET_NOTIFICATIONS = (
    "custom_components.afvalwijzer.collector.main_collector"
    ".MainCollector._get_notification_data_raw"
)
DATA = {
    "year": 2026,
    "count": 5,
    "last_collection_date": "2026-11-30",
    "last_collection_volume": 140,
}
CONFIG = {
    CONF_COLLECTOR: "mijnafvalwijzer",
    CONF_POSTAL_CODE: "1234AB",
    CONF_HOUSE_NUMBER: "1",
    CONF_SUFFIX: "",
    CONF_DIFTAR_CODE: CODE,
}


def _row(day, icon="restafval", **extra):
    """Return a collection as the website reports it."""
    return {
        "waste_type": "REST",
        "type": "mini-container",
        "volume": 140,
        "weight": None,
        "emptying_time": "12:38:45",
        "container": None,
        "wastetype_icon": icon,
        "emptying_date": day,
        "oorsprong": "Mini-container",
        "weight_KG": "140L",
        **extra,
    }


def _transactions(rows):
    # The website sends this error message in successful answers too.
    return FakeResponse(
        {"response": "OK", "data": rows, "message": "Er is een fout opgetreden"}
    )


def _session(transactions, login=None):
    return FakeSession(
        FakeResponse(text="<html>", url=PAGE),
        login or FakeResponse({"response": "OK"}),
        transactions,
    )


def _get(session, suffix=""):
    return get_diftar_data("1234 ab", "1", suffix, CODE, TODAY, session=session)


# --- collector ------------------------------------------------------------------------


def test_collections_are_counted():
    """The count and the last collection come from the rows, in any order."""
    days = ["20-04-2026", "30-11-2026", "07-09-2026", "13-07-2026", "26-01-2026"]

    assert _get(_session(_transactions([_row(day) for day in days]))) == DATA


def test_requests_log_in_for_the_address_and_ask_for_this_year():
    """The address page comes first; the code is only sent in the login's body."""
    session = _session(_transactions([]))

    _get(session, suffix=" a ")

    assert session.urls() == [
        "https://www.mijnafvalwijzer.nl/nl/1234AB/1/a/diftar",
        "https://www.mijnafvalwijzer.nl/site/diftarlogin",
        "https://www.mijnafvalwijzer.nl/site/diftargettransactions",
    ]
    assert session.calls[1][2]["data"] == {"access_code": CODE}
    assert session.calls[2][2]["data"] == {
        "startDate": "01-01-2026",
        "endDate": "30-12-2026",
    }


@pytest.mark.parametrize("rows", [[], None])
def test_no_collections_yet_is_zero(rows):
    """In January there may be none, which is a count and not an error."""
    data = _get(_session(_transactions(rows)))

    assert data["count"] == 0
    assert data["last_collection_date"] is None


def test_other_waste_types_and_years_are_not_counted():
    """Only restafval of this year counts."""
    rows = [_row("30-11-2026"), _row("01-12-2026", icon="gft"), _row("31-12-2025")]

    assert _get(_session(_transactions(rows)))["count"] == 1


@pytest.mark.parametrize("row", [_row("2026-11-30"), {"volume": 140}, "text"])
def test_an_unreadable_collection_is_an_error(row):
    """A row that can't be read must not silently lower the count."""
    with pytest.raises(ValueError, match="unknown format"):
        _get(_session(_transactions([_row("30-11-2026"), row])))


def test_a_rejected_code_is_a_login_error():
    """Without a login, the collections aren't requested."""
    session = _session(_transactions([]), login=FakeResponse({"response": "NOK"}))

    with pytest.raises(DiftarLoginError):
        _get(session)
    assert len(session.calls) == 2


def test_the_code_is_not_sent_for_an_address_without_diftar():
    """The website redirects such an address to its home page."""
    session = FakeSession(FakeResponse(url="https://www.mijnafvalwijzer.nl/"))

    with pytest.raises(DiftarNotAvailableError):
        _get(session)
    assert len(session.calls) == 1


def test_a_refused_transactions_request_is_an_error():
    """An answer that isn't OK is not the same as no collections."""
    with pytest.raises(ValueError, match="No diftar collections"):
        _get(_session(FakeResponse({"response": "NOK", "data": ""})))


# --- coordinator ----------------------------------------------------------------------


def _coordinator(hass, config=None):
    return DiftarCoordinator(hass, config or CONFIG, "entry")


async def _restarted(hass, config=None):
    """Return the coordinator as it is after a restart."""
    coordinator = _coordinator(hass, config)
    await coordinator.async_load()
    return coordinator


async def test_diftar_is_fetched_at_most_once_per_interval(hass, freezer):
    """A refresh in between keeps the data without logging in again."""
    freezer.move_to("2026-06-01 08:00:00")
    coordinator = _coordinator(hass)

    with patch(GET_DIFTAR, return_value=DATA) as fetch:
        await coordinator.async_refresh()
        freezer.tick(timedelta(hours=4))
        await coordinator.async_refresh()
        assert fetch.call_count == 1
        assert coordinator.data == DATA
        assert coordinator.update_interval == DIFTAR_INTERVAL - timedelta(hours=4)

        freezer.tick(DIFTAR_INTERVAL)
        await coordinator.async_refresh()
        assert fetch.call_count == 2


@pytest.mark.parametrize(
    ("result", "data"),
    [(DATA, DATA), (DiftarLoginError(), None), (ValueError("unreadable"), None)],
)
async def test_a_restart_does_not_log_in_again(hass, freezer, result, data):
    """The interval also holds across a restart, whatever the last login gave."""
    freezer.move_to("2026-06-01 08:00:00")
    with patch(GET_DIFTAR, side_effect=[result]) as fetch:
        await _coordinator(hass).async_refresh()
        freezer.tick(timedelta(hours=1))
        coordinator = await _restarted(hass)
        assert not coordinator.is_due
        await coordinator.async_refresh()

    assert fetch.call_count == 1
    assert coordinator.data == data
    assert coordinator.update_interval == DIFTAR_INTERVAL - timedelta(hours=1)


@pytest.mark.parametrize(
    "change", [{CONF_DIFTAR_CODE: "new"}, {CONF_HOUSE_NUMBER: "2"}]
)
async def test_another_code_or_address_is_tried_at_once(hass, change):
    """A corrected code doesn't wait, and never shows the count of another address."""
    with patch(GET_DIFTAR, return_value=DATA):
        await _coordinator(hass).async_refresh()

    coordinator = await _restarted(hass, {**CONFIG, **change})

    assert coordinator.is_due
    assert coordinator.data is None


async def test_the_code_is_not_stored_with_the_data(hass, hass_storage):
    """The code is only in the config entry."""
    with patch(GET_DIFTAR, return_value=DATA):
        await _coordinator(hass).async_refresh()

    stored = hass_storage["afvalwijzer_entry.diftar"]["data"]
    assert stored["data"] == DATA
    assert CODE not in str(stored)


async def test_a_new_year_does_not_wait_for_the_interval(hass, freezer):
    """After New Year the count of last year is replaced right away."""
    evening = dt_util.start_of_local_day(date(2026, 12, 31)) + timedelta(hours=20)
    freezer.move_to(evening)
    coordinator = _coordinator(hass)

    with patch(GET_DIFTAR, side_effect=[DATA, {**DATA, "year": 2027}]) as fetch:
        await coordinator.async_refresh()
        new_year = dt_util.start_of_local_day(date(2027, 1, 1))
        wait = new_year - dt_util.now()
        assert wait < coordinator.update_interval <= wait + timedelta(minutes=10)

        freezer.tick(coordinator.update_interval)
        await coordinator.async_refresh()

    assert fetch.call_count == 2
    assert coordinator.data["year"] == 2027


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (DiftarLoginError, "diftar code was not accepted"),
        (DiftarNotAvailableError, "has no diftar page for this address"),
    ],
)
async def test_a_rejected_login_warns_and_drops_the_count(hass, caplog, error, message):
    """A wrong code or address doesn't log in at every refresh."""
    coordinator = _coordinator(hass)
    coordinator.data = DATA

    with patch(GET_DIFTAR, side_effect=error) as fetch:
        await coordinator.async_refresh()
        await coordinator.async_refresh()

    assert fetch.call_count == 1
    assert coordinator.data is None
    assert message in caplog.text
    assert CODE not in caplog.text


async def test_an_outage_keeps_the_data_and_waits(hass, freezer, caplog):
    """A failed request keeps the previous count, and also waits for the interval."""
    freezer.move_to("2026-06-01 08:00:00")
    caplog.set_level(logging.WARNING)
    coordinator = _coordinator(hass)
    coordinator.data = DATA
    error = requests.exceptions.ConnectionError("https://site/nl/1234AB/1/diftar")

    with patch(GET_DIFTAR, side_effect=error) as fetch:
        await coordinator.async_refresh()
        await coordinator.async_refresh()
        assert fetch.call_count == 1
        freezer.tick(DIFTAR_INTERVAL)
        await coordinator.async_refresh()

    assert fetch.call_count == 2
    assert coordinator.data == DATA
    assert "Could not fetch the diftar data (ConnectionError)" in caplog.text
    assert "1234AB" not in caplog.text


async def test_an_unreadable_store_is_ignored(hass, hass_storage):
    """Broken stored data only means logging in again."""
    hass_storage["afvalwijzer_entry.diftar"] = {
        "version": 1,
        "data": {"login_id": _coordinator(hass)._login_id()},
    }

    assert (await _restarted(hass)).is_due


@pytest.mark.parametrize(
    ("change", "supported"),
    [({}, True), ({CONF_DIFTAR_CODE: ""}, False), ({CONF_COLLECTOR: "rova"}, False)],
)
def test_diftar_needs_a_code_and_mijnafvalwijzer(change, supported):
    """Diftar is opt-in and only exists for mijnafvalwijzer."""
    assert supports_diftar({**CONFIG, **change}) is supported


# --- sensor ---------------------------------------------------------------------------


def _sensor(data):
    coordinator = MagicMock(data=data, last_update_success=True)
    return DiftarSensor(coordinator, CONFIG)


def test_sensor_shows_the_count_and_the_last_collection(freezer):
    """The state is the count; date and volume are attributes."""
    freezer.move_to("2026-12-30 12:00:00")
    sensor = _sensor(DATA)

    assert sensor.available is True
    assert sensor.native_value == 5
    assert sensor.extra_state_attributes == {
        "last_collection_date": "2026-11-30",
        "last_collection_volume": 140,
    }


@pytest.mark.parametrize("data", [None, {**DATA, "year": 2025}])
def test_sensor_is_unavailable_without_a_count_for_this_year(freezer, data):
    """Last year's count is not shown as this year's."""
    freezer.move_to("2026-12-30 12:00:00")
    sensor = _sensor(data)

    assert sensor.available is False
    assert sensor.native_value is None


# --- config flow ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("collector", "asked"), [("mijnafvalwijzer", True), ("rova", False)]
)
def test_only_mijnafvalwijzer_asks_for_a_code(collector, asked):
    """Other collectors have no diftar login."""
    assert (CONF_DIFTAR_CODE in _address_schema_for(collector).schema) is asked
    schema = _reconfigure_schema_for({CONF_COLLECTOR: collector}).schema
    assert (CONF_DIFTAR_CODE in schema) is asked


@pytest.mark.parametrize(
    ("user_input", "stored"),
    [
        ({CONF_DIFTAR_CODE: " abc "}, "abc"),
        ({CONF_COLLECTOR: "mijnafvalwijzer", CONF_DIFTAR_CODE: "abc"}, "abc"),
        ({CONF_COLLECTOR: "rova", CONF_DIFTAR_CODE: "abc"}, None),
        ({CONF_DIFTAR_CODE: "  "}, None),
        ({}, None),
    ],
)
def test_the_code_is_only_stored_when_it_is_used(user_input, stored):
    """The code is trimmed, and dropped when empty or for another collector."""
    assert _clean_user_input(user_input).get(CONF_DIFTAR_CODE) == stored


# --- in Home Assistant ----------------------------------------------------------------


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_the_sensor_exists_until_the_code_is_cleared(hass):
    """The code adds the sensor; clearing it with Reconfigure drops the stored code."""
    year = dt_util.now().year
    entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG, unique_id="mijnafvalwijzer:1234AB:1"
    )
    entry.add_to_hass(hass)
    raw = [{"type": "gft", "date": f"{year + 1}-01-05"}]
    entity_id = "sensor.afvalwijzer_1234ab_1_diftar"

    with (
        patch(GETTER, return_value=raw),
        patch(GET_NOTIFICATIONS, return_value=[]),
        patch(GET_DIFTAR, return_value={**DATA, "year": year}),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(entity_id).state == "5"

        result = await entry.start_reconfigure_flow(hass)
        # The frontend leaves a cleared field out of the form.
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {k: v for k, v in CONFIG.items() if k != CONF_DIFTAR_CODE},
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert result["reason"] == "reconfigure_successful"
    assert CONF_DIFTAR_CODE not in entry.data
    assert hass.states.get(entity_id) is None
    assert er.async_get(hass).async_get(entity_id) is None


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize("choice", ["Mijn Afvalwijzer", "Eindhoven (Mijn Afvalwijzer)"])
async def test_reconfiguring_by_display_name_keeps_the_code(hass, choice):
    """The form holds the displayed text of the collector, not its key."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG, unique_id="mijnafvalwijzer:1234AB:1"
    )
    entry.add_to_hass(hass)

    form = await entry.start_reconfigure_flow(hass)
    shown = {
        str(marker): marker.description["suggested_value"]
        for marker in form["data_schema"].schema
        if marker.description
    }
    assert shown[CONF_COLLECTOR] == "Mijn Afvalwijzer"
    assert shown[CONF_DIFTAR_CODE] == CODE

    with patch.object(
        hass.config_entries, "async_reload", AsyncMock(return_value=True)
    ):
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], {**shown, CONF_COLLECTOR: choice}
        )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_COLLECTOR] == "mijnafvalwijzer"
    assert entry.data[CONF_DIFTAR_CODE] == CODE


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_cleared_code_stays_cleared_after_an_error(hass):
    """A typo in another field must not bring the stored code back into the form."""
    form = await _entry(hass).start_reconfigure_flow(hass)

    form = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {k: v for k, v in CONFIG.items() if k != CONF_DIFTAR_CODE}
        | {CONF_POSTAL_CODE: "12"},
    )

    assert form["errors"] == {"base": "invalid_postal_code"}
    shown = {
        str(marker): (marker.description or {}).get("suggested_value")
        for marker in form["data_schema"].schema
    }
    assert shown[CONF_POSTAL_CODE] == "12"
    assert shown[CONF_DIFTAR_CODE] is None


def _entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG, unique_id="mijnafvalwijzer:1234AB:1"
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def schedule():
    """Fake the pickup schedule of both providers."""
    raw = [{"type": "gft", "date": f"{dt_util.now().year + 1}-01-05"}]
    rova = "custom_components.afvalwijzer.collector.rova.get_waste_data_raw"
    with (
        patch(GETTER, return_value=raw),
        patch(rova, return_value=raw),
        patch(GET_NOTIFICATIONS, return_value=[]),
    ):
        yield


@pytest.mark.usefixtures("enable_custom_integrations", "schedule")
async def test_a_slow_diftar_site_does_not_hold_up_the_schedule(hass):
    """The sensors of the schedule are there while diftar is still waiting."""
    answer = threading.Event()

    def _slow(*_args):
        answer.wait(10)
        return {**DATA, "year": dt_util.now().year}

    entry = _entry(hass)
    try:
        # Not a mock: the test version of Home Assistant runs those in the event loop
        with patch(GET_DIFTAR, new=_slow):
            # Not waiting for anything else: that would include the diftar request
            assert await hass.config_entries.async_setup(entry.entry_id)
            assert entry.state is ConfigEntryState.LOADED
            assert hass.states.get("sensor.afvalwijzer_1234ab_1_gft") is not None
            diftar = hass.states.get("sensor.afvalwijzer_1234ab_1_diftar")
            assert diftar.state == "unavailable"

            answer.set()
            await hass.async_block_till_done(wait_background_tasks=True)
    finally:
        answer.set()

    assert hass.states.get("sensor.afvalwijzer_1234ab_1_diftar").state == "5"


@pytest.mark.usefixtures("enable_custom_integrations", "schedule")
async def test_a_repair_to_another_provider_removes_the_code_and_the_sensor(hass):
    """Other providers have no diftar login; the other sensors stay."""
    entry = _entry(hass)
    registry = er.async_get(hass)
    with patch(GET_DIFTAR, return_value={**DATA, "year": dt_util.now().year}) as fetch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        before = {
            e.entity_id
            for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        }

        flow = await async_create_fix_flow(
            hass,
            f"unknown_address_{entry.entry_id}",
            {"entry_id": entry.entry_id, "provider": "mijnafvalwijzer"},
        )
        flow.hass = hass
        await flow.async_step_provider({CONF_COLLECTOR: "rova"})
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.data[CONF_COLLECTOR] == "rova"
    assert CONF_DIFTAR_CODE not in entry.data
    after = {
        e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert before - after == {"sensor.afvalwijzer_1234ab_1_diftar"}
    assert fetch.call_count == 1


@pytest.mark.usefixtures("enable_custom_integrations", "schedule")
async def test_removing_the_entry_removes_the_stored_data(hass, hass_storage):
    """Nothing stays behind in .storage."""
    entry = _entry(hass)
    with patch(GET_DIFTAR, return_value=DATA):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert f"afvalwijzer_{entry.entry_id}.diftar" in hass_storage
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert f"afvalwijzer_{entry.entry_id}.diftar" not in hass_storage
