"""Tests for duo containers (one container holding two waste types)."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.afvalwijzer.calendar import _summary
from custom_components.afvalwijzer.common.duo_containers import (
    DuoContainer,
    merge_duo_containers,
    parse_duo_containers,
    safe_parse_duo_containers,
)
from custom_components.afvalwijzer.common.sensor_utils import make_unique_id
from custom_components.afvalwijzer.common.waste_data_transformer import (
    WasteDataTransformer,
)
from custom_components.afvalwijzer.const.const import (
    CONF_CALENDAR_SHOW_COLLECTOR,
    CONF_COLLECTOR,
    CONF_DUO_CONTAINERS,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_SUFFIX,
    DOMAIN,
)
from custom_components.afvalwijzer.repairs import _known_sensor_types, _migrate_sensors
from custom_components.afvalwijzer.sensor_provider import ProviderSensor
from homeassistant.helpers import entity_registry as er

DUOS = "Restafval/GFT:restafval+gft, Papier/PMD:papier+pmd"

# What the Burgerportaal collector yields for Tilburg: both halves of a duo
# fraction on the same date, plus a single container.
RAW = [
    {"type": "restafval", "date": "2026-12-15"},
    {"type": "gft", "date": "2026-12-15"},
    {"type": "papier", "date": "2026-12-22"},
    {"type": "pmd", "date": "2026-12-22"},
    {"type": "gft", "date": "2026-12-29"},
    {"type": "kerstbo", "date": "2026-12-20"},
]

PATCH_NOW = datetime(2026, 12, 13, 9, 0)


def _transform(duo=DUOS, exclude_list=""):
    """Transform."""
    with (
        patch(
            "custom_components.afvalwijzer.common.waste_data_transformer.dt_util.now",
            return_value=PATCH_NOW,
        ),
        patch(
            "custom_components.afvalwijzer.common.next_sensor_data.dt_util.now",
            return_value=PATCH_NOW,
        ),
        patch(
            "custom_components.afvalwijzer.common.day_sensor_data.dt_util.now",
            return_value=PATCH_NOW,
        ),
    ):
        return WasteDataTransformer(RAW, "true", exclude_list, "geen", duo)


# --- parsing ------------------------------------------------------------------


def test_empty_value_means_no_duo_containers():
    """Empty value means no duo containers."""
    assert parse_duo_containers("") == []
    assert parse_duo_containers(None) == []
    assert parse_duo_containers("  ") == []


def test_parses_names_and_lowercases_types():
    """Parses names and lowercases types."""
    containers = parse_duo_containers("Restafval/GFT:Restafval+GFT")

    assert containers == [DuoContainer("Restafval/GFT", ("restafval", "gft"))]
    assert containers[0].key == "restafval/gft"


def test_parses_several_containers():
    """Parses several containers."""
    assert [c.name for c in parse_duo_containers(DUOS)] == [
        "Restafval/GFT",
        "Papier/PMD",
    ]


@pytest.mark.parametrize(
    "value",
    [
        "no-colon",
        ":restafval+gft",
        "Name:rest",
        "Name:restafval+gft+pmd",
        "Name:rest+rest",
        "A:restafval+gft, B:restafval+pmd",  # restafval used twice
        "A:restafval+gft, a:pmd+papier",  # same name twice
        "restafval:restafval+gft",  # name equals one of its own types
        "A:restafval+gft, gft:pmd+papier",  # name equals another container's type
        "Today:restafval+gft",  # name of a built-in sensor
        "next_date:restafval+gft",
        "notifications:restafval+gft",
    ],
)
def test_invalid_values_are_rejected(value):
    """Invalid values are rejected."""
    with pytest.raises(ValueError):
        parse_duo_containers(value)
    assert safe_parse_duo_containers(value) == []


# --- merging ------------------------------------------------------------------


def test_both_types_on_one_date_become_one_pickup():
    """Both types on one date become one pickup."""
    merged = merge_duo_containers(
        [
            {"type": "restafval", "date": "d1"},
            {"type": "gft", "date": "d1"},
        ],
        parse_duo_containers("Duo:restafval+gft"),
        set(),
    )

    assert merged == [{"type": "duo", "date": "d1"}]


def test_a_pickup_of_either_type_is_a_pickup_of_the_container():
    """A pickup of either type is a pickup of the container."""
    merged = merge_duo_containers(
        [
            {"type": "restafval", "date": "d1"},
            {"type": "gft", "date": "d2"},
        ],
        parse_duo_containers("Duo:restafval+gft"),
        set(),
    )

    assert [(m["type"], m["date"]) for m in merged] == [("duo", "d1"), ("duo", "d2")]


def test_other_types_and_no_containers_are_untouched():
    """Other types and no containers are untouched."""
    items = [{"type": "pmd", "date": "d1"}]

    assert merge_duo_containers(items, [], set()) is items
    assert (
        merge_duo_containers(items, parse_duo_containers("Duo:restafval+gft"), set())
        == items
    )


def test_an_excluded_member_is_left_out_of_the_container():
    """An excluded member is left out of the container."""
    merged = merge_duo_containers(
        [
            {"type": "restafval", "date": "d1"},
            {"type": "gft", "date": "d2"},
        ],
        parse_duo_containers("Duo:restafval+gft"),
        {"gft"},
    )

    assert merged == [{"type": "duo", "date": "d1"}]


# --- transformer --------------------------------------------------------------


def test_transformer_gives_one_entry_per_container():
    """Transformer gives one entry per container."""
    data = _transform().waste_data_with_today

    assert data["restafval/gft"] == datetime(2026, 12, 15)
    assert data["papier/pmd"] == datetime(2026, 12, 22)
    assert data["kerstbo"] == datetime(2026, 12, 20)
    for merged_type in ("restafval", "gft", "papier", "pmd"):
        assert merged_type not in data


def test_transformer_without_the_option_is_unchanged():
    """Transformer without the option is unchanged."""
    data = _transform(duo="").waste_data_with_today

    assert set(data) == {"restafval", "gft", "papier", "pmd", "kerstbo"}


def test_an_invalid_option_is_ignored():
    """An invalid option is ignored."""
    data = _transform(duo="garbage").waste_data_with_today

    assert set(data) == {"restafval", "gft", "papier", "pmd", "kerstbo"}


def test_container_name_shows_in_the_day_and_next_sensors():
    """Container name shows in the day and next sensors."""
    custom = _transform().waste_data_custom

    assert custom["next_type"] == "restafval/gft"
    assert custom["next_date"] == datetime(2026, 12, 15)


def test_container_can_be_excluded_by_name():
    """Container can be excluded by name."""
    data = _transform(exclude_list="restafval/gft").waste_data_with_today

    assert "restafval/gft" not in data
    assert "papier/pmd" in data


# --- sensor -------------------------------------------------------------------


def _sensor(waste_type, duo=DUOS):
    """Sensor."""
    coordinator = SimpleNamespace(
        waste_data_with_today={},
        waste_data_without_today={},
        waste_data_custom={},
        notification_data=[],
        data={},
        last_update_success=True,
        async_add_listener=lambda *a, **k: lambda: None,
    )
    config = {
        CONF_COLLECTOR: "burgerportaal",
        CONF_POSTAL_CODE: "5038EC",
        CONF_HOUSE_NUMBER: "37",
        CONF_SUFFIX: "",
        CONF_DUO_CONTAINERS: duo,
    }
    return ProviderSensor(SimpleNamespace(data={}), waste_type, coordinator, config)


def test_container_sensor_is_named_after_the_container_and_lists_its_types():
    """Container sensor is named after the container and lists its types."""
    sensor = _sensor("restafval/gft")

    assert sensor._attr_name == "Restafval/GFT"
    assert sensor._attr_translation_key is None
    assert sensor.extra_state_attributes["waste_types"] == ["restafval", "gft"]


def test_regular_sensor_has_no_waste_types_attribute():
    """Regular sensor has no waste types attribute."""
    sensor = _sensor("kerstbo")

    assert "waste_types" not in sensor.extra_state_attributes
    assert sensor._attr_translation_key == "kerstbo"


def test_regular_sensor_without_the_option_has_no_waste_types_attribute():
    """Regular sensor without the option has no waste types attribute."""
    sensor = _sensor("restafval", duo="")

    assert "waste_types" not in sensor.extra_state_attributes


# --- calendar -----------------------------------------------------------------


def test_calendar_summary_uses_the_container_name_as_typed():
    """Calendar summary uses the container name as typed."""
    config = {CONF_DUO_CONTAINERS: DUOS, CONF_CALENDAR_SHOW_COLLECTOR: False}

    assert _summary(config, ["restafval/gft"]) == "Restafval/GFT"
    assert _summary(config, ["gft"]) == "GFT"


# --- options flow -------------------------------------------------------------

pytestmark_flow = pytest.mark.usefixtures("enable_custom_integrations")


def _entry():
    """Entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_COLLECTOR: "burgerportaal",
            CONF_POSTAL_CODE: "5038EC",
            CONF_HOUSE_NUMBER: "37",
            CONF_SUFFIX: "",
        },
        unique_id="burgerportaal:5038EC:37",
    )


@pytestmark_flow
async def test_options_flow_saves_duo_containers(hass):
    """Options flow saves duo containers."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert CONF_DUO_CONTAINERS in {str(k) for k in result["data_schema"].schema}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_DUO_CONTAINERS: f"  {DUOS}  "}
    )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_DUO_CONTAINERS] == DUOS


@pytestmark_flow
async def test_options_flow_rejects_invalid_duo_containers(hass):
    """Options flow rejects invalid duo containers."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_DUO_CONTAINERS: "Name:rest"}
    )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_DUO_CONTAINERS: "invalid_duo_containers"}


@pytestmark_flow
async def test_options_flow_duo_containers_default_to_empty(hass):
    """Options flow duo containers default to empty."""
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})

    assert result["data"][CONF_DUO_CONTAINERS] == ""


def test_empty_entries_between_commas_are_skipped():
    """A trailing or doubled comma does not make the value invalid."""
    containers = parse_duo_containers("Duo:restafval+gft,, ,")

    assert [c.name for c in containers] == ["Duo"]


def _suggested(form):
    """Return what the form shows, as the frontend does for a suggested value."""
    marker = next(k for k in form["data_schema"].schema if k == CONF_DUO_CONTAINERS)
    return marker.description["suggested_value"]


@pytestmark_flow
async def test_options_flow_can_clear_duo_containers(hass):
    """A cleared field is missing from the submitted form, and clears the option."""
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_DUO_CONTAINERS: DUOS})

    form = await hass.config_entries.options.async_init(entry.entry_id)
    assert _suggested(form) == DUOS
    await hass.config_entries.options.async_configure(form["flow_id"], {})

    assert entry.options[CONF_DUO_CONTAINERS] == ""


@pytestmark_flow
async def test_options_flow_keeps_the_rejected_text(hass):
    """After an error the text can be corrected instead of typed again."""
    entry = _entry()
    entry.add_to_hass(hass)

    form = await hass.config_entries.options.async_init(entry.entry_id)
    form = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_DUO_CONTAINERS: "today:restafval+gft"}
    )

    assert form["errors"] == {CONF_DUO_CONTAINERS: "invalid_duo_containers"}
    assert _suggested(form) == "today:restafval+gft"


# --- repairs ------------------------------------------------------------------


@pytestmark_flow
async def test_a_repair_keeps_the_container_sensor_of_an_entry_that_is_not_loaded(hass):
    """Without a fetched schedule, the container is known from the option."""
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_DUO_CONTAINERS: DUOS})
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        make_unique_id(dict(entry.data), "restafval/gft"),
        config_entry=entry,
    )
    new_data = {**entry.data, CONF_COLLECTOR: "rova"}

    _migrate_sensors(hass, entry, new_data, _known_sensor_types(hass, entry))

    assert registry.async_get(old.entity_id).unique_id == make_unique_id(
        new_data, "restafval/gft"
    )


def test_event_summary_prefers_the_duo_name_over_a_translation():
    """A name the user chose isn't translated; the other types are."""
    config = {CONF_DUO_CONTAINERS: DUOS, CONF_CALENDAR_SHOW_COLLECTOR: False}
    translations = {
        "restafval/gft": {"name": "Wrong"},
        "restafval": {"name": "Residual waste"},
    }

    assert _summary(config, ["restafval/gft"], translations) == "Restafval/GFT"
    assert _summary(config, ["restafval"], translations) == "Residual waste"
