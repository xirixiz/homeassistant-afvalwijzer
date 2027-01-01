"""Tests for the diftar collections of mijnafvalwijzer.nl."""

from datetime import date, timedelta
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
import requests

from custom_components.afvalwijzer.collector.diftar import (
    DiftarLoginError,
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
from custom_components.afvalwijzer.coordinator import (
    DIFTAR_INTERVAL,
    AfvalwijzerDataUpdateCoordinator,
)
from custom_components.afvalwijzer.sensor_diftar import DiftarSensor
from homeassistant.util import dt as dt_util

from .fakes import FakeResponse, FakeSession

CODE = "s3cret-code"
TODAY = date(2026, 12, 30)
GET_DIFTAR = "custom_components.afvalwijzer.coordinator.get_diftar_data"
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
        FakeResponse(text="<html>"),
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


def test_a_refused_transactions_request_is_an_error():
    """An answer that isn't OK is not the same as no collections."""
    with pytest.raises(ValueError, match="No diftar collections"):
        _get(_session(FakeResponse({"response": "NOK", "data": ""})))


# --- coordinator ----------------------------------------------------------------------


def _coordinator(hass, config=None):
    coordinator = AfvalwijzerDataUpdateCoordinator(hass, config or CONFIG, "entry")
    coordinator._store = SimpleNamespace(async_save=AsyncMock())
    coordinator._fetch_data = lambda: {"waste_data_raw": [{"type": "gft"}]}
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
        assert coordinator.diftar_data == DATA

        freezer.tick(DIFTAR_INTERVAL)
        await coordinator.async_refresh()
        assert fetch.call_count == 2

    saved = coordinator._store.async_save.await_args.args[0]
    assert saved["data"]["diftar_data"] == DATA
    assert CODE not in str(saved)


async def test_a_new_year_does_not_wait_for_the_interval(hass, freezer):
    """After New Year the count of last year is replaced right away."""
    freezer.move_to("2026-12-31 20:00:00")
    coordinator = _coordinator(hass)

    with patch(GET_DIFTAR, side_effect=[DATA, {**DATA, "year": 2027}]) as fetch:
        await coordinator.async_refresh()
        freezer.move_to("2027-01-01 12:00:00")
        coordinator._diftar_next_fetch += timedelta(days=1)
        await coordinator.async_refresh()

    assert fetch.call_count == 2


async def test_a_rejected_code_warns_and_is_not_retried_at_once(hass, caplog):
    """The schedule still updates, and a wrong code doesn't log in every refresh."""
    coordinator = _coordinator(hass)
    coordinator.diftar_data = DATA

    with patch(GET_DIFTAR, side_effect=DiftarLoginError) as fetch:
        await coordinator.async_refresh()
        await coordinator.async_refresh()

    assert fetch.call_count == 1
    assert coordinator.last_update_success is True
    assert coordinator.diftar_data is None
    assert "diftar code was not accepted" in caplog.text
    assert CODE not in caplog.text


async def test_an_outage_keeps_the_data_and_is_retried(hass, freezer, caplog):
    """A failed request doesn't touch the schedule or the previous count."""
    freezer.move_to("2026-06-01 08:00:00")
    caplog.set_level(logging.WARNING)
    coordinator = _coordinator(hass)
    coordinator.diftar_data = DATA
    error = requests.exceptions.ConnectionError("https://site/nl/1234AB/1/diftar")

    with patch(GET_DIFTAR, side_effect=error) as fetch:
        await coordinator.async_refresh()
        await coordinator.async_refresh()

    assert fetch.call_count == 2
    assert coordinator.last_update_success is True
    assert coordinator.diftar_data == DATA
    assert "Could not fetch the diftar data (ConnectionError)" in caplog.text
    assert "1234AB" not in caplog.text


@pytest.mark.parametrize("change", [{CONF_DIFTAR_CODE: ""}, {CONF_COLLECTOR: "rova"}])
async def test_nothing_is_fetched_without_a_code_or_for_another_collector(hass, change):
    """Diftar is opt-in and only exists for mijnafvalwijzer."""
    coordinator = _coordinator(hass, {**CONFIG, **change})

    with patch(GET_DIFTAR) as fetch:
        await coordinator.async_refresh()

    fetch.assert_not_called()
    assert coordinator.supports_diftar is False


# --- sensor ---------------------------------------------------------------------------


def _sensor(data):
    coordinator = MagicMock(diftar_data=data, last_update_success=True)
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
    assert hass.states.get(entity_id).state == "unavailable"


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
