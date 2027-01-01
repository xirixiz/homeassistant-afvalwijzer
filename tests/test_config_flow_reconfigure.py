"""Flow-level tests for the reconfigure step."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.afvalwijzer.config_flow import _reconfigure_schema_for
from custom_components.afvalwijzer.const.const import (
    CONF_COLLECTOR,
    CONF_FRIENDLY_NAME,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_STREET_NAME,
    CONF_SUFFIX,
    DOMAIN,
)

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


def _entry(postal_code="1234AB", house_number="1", unique_id=None):
    data = {
        CONF_COLLECTOR: "mijnafvalwijzer",
        CONF_POSTAL_CODE: postal_code,
        CONF_HOUSE_NUMBER: house_number,
        CONF_SUFFIX: "",
    }
    return MockConfigEntry(
        domain=DOMAIN,
        data=data,
        unique_id=unique_id or f"mijnafvalwijzer:{postal_code}:{house_number}",
    )


def _user_input(postal_code, house_number):
    return {
        CONF_COLLECTOR: "mijnafvalwijzer",
        CONF_POSTAL_CODE: postal_code,
        CONF_HOUSE_NUMBER: house_number,
        CONF_SUFFIX: "",
        CONF_FRIENDLY_NAME: "",
    }


async def test_reconfigure_to_new_address_updates_entry(hass):
    """Reconfiguring to a free address updates data and unique_id."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"

    with patch.object(
        hass.config_entries, "async_reload", AsyncMock(return_value=True)
    ) as reload_mock:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _user_input("9999ZZ", "3")
        )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_POSTAL_CODE] == "9999ZZ"
    assert entry.data[CONF_HOUSE_NUMBER] == "3"
    assert entry.unique_id == "mijnafvalwijzer:9999ZZ:3"
    reload_mock.assert_awaited_once_with(entry.entry_id)


async def test_reconfigure_same_address_succeeds(hass):
    """Reconfiguring without changing the address does not self-collide."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with patch.object(
        hass.config_entries, "async_reload", AsyncMock(return_value=True)
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], _user_input("1234AB", "1")
        )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "mijnafvalwijzer:1234AB:1"


async def test_reconfigure_to_existing_address_aborts(hass):
    """Reconfiguring to an address owned by another entry aborts.

    Regression test: this used to silently create a duplicate.
    """
    entry = _entry()
    entry.add_to_hass(hass)
    other = _entry(postal_code="5678CD", house_number="2")
    other.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input("5678CD", "2")
    )

    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"
    # Original entry is untouched
    assert entry.data[CONF_POSTAL_CODE] == "1234AB"
    assert entry.unique_id == "mijnafvalwijzer:1234AB:1"


async def test_reconfigure_invalid_postal_code_shows_error(hass):
    """An invalid postal code re-shows the form with an error."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input("INVALID", "1")
    )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_postal_code"}
    assert entry.data[CONF_POSTAL_CODE] == "1234AB"


async def test_reconfigure_of_an_entry_that_is_gone_aborts(hass):
    """A reconfigure flow for an entry that no longer exists aborts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": "gone"}
    )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_failed"


async def test_reconfigure_with_an_invalid_house_number_shows_the_error(hass):
    """A house number that isn't a number is refused on the form."""
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input("1234AB", "abc")
    )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_house_number"}


def test_reconfigure_form_asks_for_the_street_name_only_for_recycleapp():
    """The Belgian collector needs a street; the others don't."""
    recycleapp = _reconfigure_schema_for(
        {CONF_COLLECTOR: "recycleapp", CONF_STREET_NAME: "Teststraat"}
    )
    other = _reconfigure_schema_for({CONF_COLLECTOR: "mijnafvalwijzer"})

    assert CONF_STREET_NAME in {str(key) for key in recycleapp.schema}
    assert CONF_STREET_NAME not in {str(key) for key in other.schema}
    default = next(k for k in recycleapp.schema if str(k) == CONF_STREET_NAME).default()
    assert default == "Teststraat"


async def test_reconfigure_with_a_municipality_stores_its_collector(hass):
    """Choosing a municipality while reconfiguring stores the collector, not the choice."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    user_input = _user_input("9999ZZ", "3")
    user_input[CONF_COLLECTOR] = "Harderwijk (Omrin)"

    with patch.object(
        hass.config_entries, "async_reload", AsyncMock(return_value=True)
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_COLLECTOR] == "omrin"


async def test_reconfigure_rejects_an_unknown_collector(hass):
    """Free text that isn't a listed entry shows invalid_collector and changes nothing."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    user_input = _user_input("9999ZZ", "3")
    user_input[CONF_COLLECTOR] = "Nergens"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_COLLECTOR: "invalid_collector"}
    assert entry.data[CONF_COLLECTOR] == "mijnafvalwijzer"
    assert entry.data[CONF_POSTAL_CODE] == "1234AB"


async def test_reconfigure_keeps_the_street_name_of_recycleapp(hass):
    """The form shows the collector's name, and still has to ask for the street."""
    data = {
        CONF_COLLECTOR: "recycleapp",
        CONF_POSTAL_CODE: "3001",
        CONF_HOUSE_NUMBER: "1",
        CONF_SUFFIX: "",
        CONF_STREET_NAME: "Teststraat",
    }
    entry = MockConfigEntry(
        domain=DOMAIN, data=data, unique_id="recycleapp:3001:1::Teststraat"
    )
    entry.add_to_hass(hass)

    form = await entry.start_reconfigure_flow(hass)
    unchanged = form["data_schema"]({})
    assert unchanged[CONF_COLLECTOR] == "RecycleApp"

    with patch.object(
        hass.config_entries, "async_reload", AsyncMock(return_value=True)
    ):
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], unchanged
        )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_STREET_NAME] == "Teststraat"
    assert entry.unique_id == "recycleapp:3001:1::Teststraat"


async def test_reconfigure_an_entry_of_a_collector_that_is_not_offered(hass):
    """An existing entry keeps working, although new users can't pick its collector."""
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_COLLECTOR: "westland"}
    )

    form = await entry.start_reconfigure_flow(hass)
    with patch.object(
        hass.config_entries, "async_reload", AsyncMock(return_value=True)
    ):
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], form["data_schema"]({})
        )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_COLLECTOR] == "westland"


async def test_reconfigure_clears_optional_fields(hass):
    """The frontend leaves cleared fields out; their old value must not come back."""
    entry = _entry(unique_id="mijnafvalwijzer:1234AB:1:A")
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_SUFFIX: "A", CONF_FRIENDLY_NAME: "Home"}
    )

    result = await entry.start_reconfigure_flow(hass)
    suggested = {
        str(marker): marker.description["suggested_value"]
        for marker in result["data_schema"].schema
        if marker.description
    }
    assert suggested[CONF_SUFFIX] == "A"
    assert suggested[CONF_FRIENDLY_NAME] == "Home"

    with patch.object(
        hass.config_entries, "async_reload", AsyncMock(return_value=True)
    ):
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_COLLECTOR: "mijnafvalwijzer",
                CONF_POSTAL_CODE: "1234AB",
                CONF_HOUSE_NUMBER: "1",
            },
        )

    assert entry.data[CONF_SUFFIX] == ""
    assert entry.data[CONF_FRIENDLY_NAME] == ""
    assert entry.unique_id == "mijnafvalwijzer:1234AB:1"
