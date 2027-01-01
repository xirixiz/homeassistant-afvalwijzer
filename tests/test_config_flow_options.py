"""Flow-level tests for the options flow."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.afvalwijzer.const.const import (
    CONF_CALENDAR_SHOW_COLLECTOR,
    CONF_COLLECTOR,
    CONF_DEFAULT_LABEL,
    CONF_ENABLE_CALENDAR,
    CONF_EXCLUDE_LIST,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_SUFFIX,
    DEFAULT_CALENDAR_SHOW_COLLECTOR,
    DEFAULT_DEFAULT_LABEL,
    DEFAULT_ENABLE_CALENDAR,
    DOMAIN,
)

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


def _entry():
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_COLLECTOR: "mijnafvalwijzer",
            CONF_POSTAL_CODE: "1234AB",
            CONF_HOUSE_NUMBER: "1",
            CONF_SUFFIX: "",
        },
        unique_id="mijnafvalwijzer:1234AB:1",
    )


async def test_options_flow_enable_calendar_defaults_to_enabled(hass):
    """The options form offers enable_calendar, defaulting to today's behavior (on)."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] == "form"
    assert result["step_id"] == "init"
    assert result["data_schema"]({})[CONF_ENABLE_CALENDAR] is DEFAULT_ENABLE_CALENDAR


async def test_options_flow_persists_enable_calendar_toggle(hass):
    """Submitting enable_calendar=False through the real options flow persists it."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_ENABLE_CALENDAR: False},
    )

    assert result["type"] == "create_entry"
    assert entry.options[CONF_ENABLE_CALENDAR] is False


async def test_options_flow_calendar_show_collector_defaults_to_enabled(hass):
    """The collector-name option defaults to on, keeping today's event titles."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    schema_defaults = result["data_schema"]({})
    assert DEFAULT_CALENDAR_SHOW_COLLECTOR is True
    assert schema_defaults[CONF_CALENDAR_SHOW_COLLECTOR] is True


async def test_options_flow_persists_calendar_show_collector_toggle(hass):
    """Turning the collector name off through the options flow persists it."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_CALENDAR_SHOW_COLLECTOR: False},
    )

    assert result["type"] == "create_entry"
    assert entry.options[CONF_CALENDAR_SHOW_COLLECTOR] is False


def _suggested(result):
    return {
        str(marker): marker.description["suggested_value"]
        for marker in result["data_schema"].schema
        if marker.description
    }


async def test_options_flow_clears_text_fields(hass):
    """The frontend leaves cleared fields out; their old value must not come back."""
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={CONF_EXCLUDE_LIST: "gft", CONF_DEFAULT_LABEL: "none"}
    )

    result = await hass.config_entries.options.async_init(entry.entry_id)
    suggested = _suggested(result)
    assert suggested[CONF_EXCLUDE_LIST] == "gft"
    assert suggested[CONF_DEFAULT_LABEL] == "none"

    await hass.config_entries.options.async_configure(result["flow_id"], user_input={})

    assert entry.options[CONF_EXCLUDE_LIST] == ""
    assert entry.options[CONF_DEFAULT_LABEL] == DEFAULT_DEFAULT_LABEL


async def test_options_flow_error_keeps_the_submitted_values(hass):
    """After an error the form shows the input, including a cleared field."""
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_EXCLUDE_LIST: "gft"})

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={CONF_DEFAULT_LABEL: "2027-01-01"}
    )

    assert result["errors"] == {"base": "invalid_default_label_date"}
    assert _suggested(result)[CONF_EXCLUDE_LIST] == ""
    assert _suggested(result)[CONF_DEFAULT_LABEL] == "2027-01-01"
