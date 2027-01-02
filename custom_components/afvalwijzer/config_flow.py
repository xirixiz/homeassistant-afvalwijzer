"""Config flow for Afvalwijzer."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .common.duo_containers import parse_duo_containers
from .const.const import (
    COLLECTOR_LABELS,
    CONF_CALENDAR_SHOW_COLLECTOR,
    CONF_COLLECTOR,
    CONF_DEFAULT_LABEL,
    CONF_DIFTAR_CODE,
    CONF_DUO_CONTAINERS,
    CONF_ENABLE_CALENDAR,
    CONF_EXCLUDE_LIST,
    CONF_EXCLUDE_PICKUP_TODAY,
    CONF_FRIENDLY_NAME,
    CONF_HOUSE_NUMBER,
    CONF_INCLUDE_TODAY,
    CONF_POSTAL_CODE,
    CONF_SEPARATE_CALENDARS,
    CONF_SHOW_FULL_TIMESTAMP,
    CONF_STREET_NAME,
    CONF_SUFFIX,
    DEFAULT_CALENDAR_SHOW_COLLECTOR,
    DEFAULT_DEFAULT_LABEL,
    DEFAULT_DUO_CONTAINERS,
    DEFAULT_ENABLE_CALENDAR,
    DEFAULT_EXCLUDE_LIST,
    DEFAULT_INCLUDE_TODAY,
    DEFAULT_SEPARATE_CALENDARS,
    DEFAULT_SHOW_FULL_TIMESTAMP,
    DEPRECATED_PROVIDERS,
    DOMAIN,
    ENTRY_DATA_KEYS,
    SENSOR_COLLECTORS_AFVALINFOLIJN,
    SENSOR_COLLECTORS_AMSTERDAM,
    SENSOR_COLLECTORS_BURGERPORTAAL,
    SENSOR_COLLECTORS_CIRCULUS,
    SENSOR_COLLECTORS_DEAFVALAPP,
    SENSOR_COLLECTORS_ICALENDAR,
    SENSOR_COLLECTORS_IRADO,
    SENSOR_COLLECTORS_KLIKOGROEP,
    SENSOR_COLLECTORS_MIJNAFVALHULP,
    SENSOR_COLLECTORS_MIJNAFVALWIJZER,
    SENSOR_COLLECTORS_MONTFERLAND,
    SENSOR_COLLECTORS_OMRIN,
    SENSOR_COLLECTORS_OPZET,
    SENSOR_COLLECTORS_RD4,
    SENSOR_COLLECTORS_RECYCLEAPP,
    SENSOR_COLLECTORS_REINIS,
    SENSOR_COLLECTORS_ROVA,
    SENSOR_COLLECTORS_STRAATBEELD,
    SENSOR_COLLECTORS_XIMMIO_IDS,
    SPLIT_PROVIDERS,
)
from .const.municipalities import MUNICIPALITY_COLLECTORS

_POSTAL_CODE_BE_RE = re.compile(r"^\d{4}$")
_POSTAL_CODE_NL_RE = re.compile(r"^\d{4}\s?[A-Za-z]{2}$")

_RECONFIGURE_STEP_ID = "reconfigure"

_DIFTAR_CODE_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

ALL_COLLECTORS = sorted(
    {
        *SENSOR_COLLECTORS_MIJNAFVALWIJZER,
        *SENSOR_COLLECTORS_AFVALINFOLIJN.keys(),
        *SENSOR_COLLECTORS_AMSTERDAM.keys(),
        *SENSOR_COLLECTORS_BURGERPORTAAL.keys(),
        *SENSOR_COLLECTORS_CIRCULUS.keys(),
        *SENSOR_COLLECTORS_DEAFVALAPP.keys(),
        *SENSOR_COLLECTORS_ICALENDAR.keys(),
        *SENSOR_COLLECTORS_IRADO.keys(),
        *SENSOR_COLLECTORS_KLIKOGROEP.keys(),
        *SENSOR_COLLECTORS_MIJNAFVALHULP.keys(),
        *SENSOR_COLLECTORS_MONTFERLAND.keys(),
        *SENSOR_COLLECTORS_OMRIN.keys(),
        *SENSOR_COLLECTORS_OPZET.keys(),
        *SENSOR_COLLECTORS_RD4.keys(),
        *SENSOR_COLLECTORS_RECYCLEAPP.keys(),
        *SENSOR_COLLECTORS_REINIS.keys(),
        *SENSOR_COLLECTORS_ROVA.keys(),
        *SENSOR_COLLECTORS_STRAATBEELD.keys(),
        *SENSOR_COLLECTORS_XIMMIO_IDS.keys(),
    }
)


def _collector_label(collector: str) -> str:
    """Return the displayed text of a collector."""
    return COLLECTOR_LABELS.get(collector, collector)


def _collector_choices() -> dict[str, str]:
    """Return the dropdown entries: display text -> collector.

    A municipality is listed with the collector that serves it (e.g. "Harderwijk
    (Omrin)"), so users can search on where they live. The collectors themselves
    stay selectable. A municipality named like its own collector (Amsterdam) is not
    listed twice. Collectors that were replaced or split up are left out.
    """
    choices = {
        _collector_label(collector): collector
        for collector in ALL_COLLECTORS
        if collector not in DEPRECATED_PROVIDERS and collector not in SPLIT_PROVIDERS
    }
    named_like = {text.casefold() for text in choices}

    for municipality, collector in MUNICIPALITY_COLLECTORS.items():
        if municipality.casefold() in named_like:
            continue
        choices[f"{municipality} ({_collector_label(collector)})"] = collector
    return choices


COLLECTOR_CHOICES = _collector_choices()
# Also the collectors that are not offered: existing entries can still have them.
_CHOICES_CASEFOLD = {
    **{_collector_label(key).casefold(): key for key in ALL_COLLECTORS},
    **{text.casefold(): key for text, key in COLLECTOR_CHOICES.items()},
}


def _resolve_collector(choice: str, current: str | None = None) -> str | None:
    """Return the collector for a dropdown entry, or None if it isn't a valid one.

    Accepts the displayed text (case-insensitive) or the collector key itself. A
    deprecated collector gives its replacement, unless the entry already uses it:
    changing something else must not switch the collector, which the repair does.
    """
    choice = choice.strip().casefold()
    collector = _CHOICES_CASEFOLD.get(choice)
    if collector is None and choice in ALL_COLLECTORS:
        collector = choice
    if collector is None or collector == current:
        return collector
    return DEPRECATED_PROVIDERS.get(collector, collector)


def _display_collector(value: str) -> str:
    """Return the text to show for a stored collector key or an unresolved entry."""
    return _collector_label(value) if value in ALL_COLLECTORS else value


def _collector_selector(*, blank: bool = False) -> SelectSelector:
    """Return a searchable dropdown with all municipalities and collectors.

    With blank, an empty entry comes first, so nothing is preselected (otherwise the
    frontend picks the first collector).

    custom_value is on because Home Assistant only offers type-to-search then, so
    the steps must reject anything that isn't a listed entry (invalid_collector).
    """
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                *([SelectOptionDict(value="", label="")] if blank else []),
                *(
                    SelectOptionDict(value=text, label=text)
                    for text in COLLECTOR_CHOICES
                ),
            ],
            mode=SelectSelectorMode.DROPDOWN,
            custom_value=True,  # allows to properly search while typing in the dropdown
            multiple=False,
            sort=True,
        )
    )


COLLECTOR_SCHEMA = vol.Schema(
    {vol.Required(CONF_COLLECTOR): _collector_selector(blank=True)}
)


def _address_schema_for(collector: str | None) -> vol.Schema:
    """Return an address schema depending on the collector."""
    schema_dict: dict[vol.Marker, Any] = {
        vol.Required(CONF_POSTAL_CODE): cv.string,
        vol.Required(CONF_HOUSE_NUMBER): cv.string,
        vol.Optional(CONF_SUFFIX, default=""): cv.string,
    }

    if collector in SENSOR_COLLECTORS_RECYCLEAPP:
        schema_dict[vol.Required(CONF_STREET_NAME)] = cv.string

    if collector in SENSOR_COLLECTORS_MIJNAFVALWIJZER:
        schema_dict[vol.Optional(CONF_DIFTAR_CODE)] = _DIFTAR_CODE_SELECTOR

    schema_dict[vol.Optional(CONF_FRIENDLY_NAME, default="")] = cv.string

    return vol.Schema(schema_dict)


def _reconfigure_schema_for(current: dict[str, Any]) -> vol.Schema:
    """Return a schema for reconfiguration.

    The frontend leaves a cleared field out of the submitted form. The optional
    fields therefore default to empty; the form shows their current values as
    suggested values. With the current value as default it could not be cleared.
    """
    # The form holds the displayed text, not the collector
    collector = _resolve_collector(str(current.get(CONF_COLLECTOR, "")))

    schema_dict: dict[vol.Marker, Any] = {
        vol.Required(
            CONF_COLLECTOR,
            default=_collector_label(current.get(CONF_COLLECTOR, "")),
        ): _collector_selector(),
        vol.Required(
            CONF_POSTAL_CODE, default=current.get(CONF_POSTAL_CODE, "")
        ): cv.string,
        vol.Required(
            CONF_HOUSE_NUMBER, default=current.get(CONF_HOUSE_NUMBER, "")
        ): cv.string,
        vol.Optional(CONF_SUFFIX, default=""): cv.string,
    }

    if collector in SENSOR_COLLECTORS_RECYCLEAPP:
        schema_dict[
            vol.Required(CONF_STREET_NAME, default=current.get(CONF_STREET_NAME, ""))
        ] = cv.string

    if collector in SENSOR_COLLECTORS_MIJNAFVALWIJZER:
        # No default: the frontend leaves out a cleared field, which removes the code.
        schema_dict[vol.Optional(CONF_DIFTAR_CODE)] = _DIFTAR_CODE_SELECTOR

    schema_dict[vol.Optional(CONF_FRIENDLY_NAME, default="")] = cv.string

    return vol.Schema(schema_dict)


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Optional(
            CONF_SHOW_FULL_TIMESTAMP, default=DEFAULT_SHOW_FULL_TIMESTAMP
        ): cv.boolean,
        vol.Optional(CONF_INCLUDE_TODAY, default=DEFAULT_INCLUDE_TODAY): cv.boolean,
        vol.Optional(CONF_DEFAULT_LABEL, default=DEFAULT_DEFAULT_LABEL): cv.string,
        vol.Optional(CONF_EXCLUDE_LIST, default=DEFAULT_EXCLUDE_LIST): cv.string,
    }
)


class AfvalwijzerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the Afvalwijzer config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize config flow."""
        self._reconfigure_entry: config_entries.ConfigEntry | None = None
        self._collector: str | None = None

    @staticmethod
    def _validate_postal_code(postal_code: str, collector: str) -> bool:
        """Validate Dutch postal code format (e.g., 1234AB)."""
        return _validate_postal_code(postal_code, collector)

    @staticmethod
    def _validate_house_number(house_number: str) -> bool:
        """Validate that the street number is a positive integer."""
        return _validate_house_number(house_number)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the options flow handler."""
        return AfvalwijzerOptionsFlow(config_entry)

    async def async_step_import(
        self, import_data: dict[str, Any]
    ) -> config_entries.FlowResult:
        """Import a config entry from configuration.yaml."""
        if CONF_EXCLUDE_PICKUP_TODAY in import_data:
            import_data[CONF_INCLUDE_TODAY] = not import_data[CONF_EXCLUDE_PICKUP_TODAY]

        cleaned = _clean_user_input(import_data)
        options = _clean_options_input(
            {
                key: value
                for key, value in import_data.items()
                if key not in ENTRY_DATA_KEYS
            }
        )

        collector = str(cleaned.get(CONF_COLLECTOR, ""))
        postal_code = str(cleaned.get(CONF_POSTAL_CODE, ""))
        house_number = str(cleaned.get(CONF_HOUSE_NUMBER, ""))

        if not self._validate_postal_code(
            postal_code, collector
        ) or not self._validate_house_number(house_number):
            return self.async_abort(reason="invalid_address")

        await self.async_set_unique_id(unique_id_from(cleaned))
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title="Afvalwijzer",
            data=cleaned,
            options=options,
        )

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle the initial step of the config flow."""
        errors: dict[str, str] = {}

        if user_input is not None:
            collector = _resolve_collector(str(user_input[CONF_COLLECTOR]))
            if collector is None:
                errors[CONF_COLLECTOR] = "invalid_collector"
            else:
                self._collector = collector
                return await self.async_step_address()

        schema = self.add_suggested_values_to_schema(COLLECTOR_SCHEMA, user_input or {})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_address(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle address details after collector selection."""
        errors: dict[str, str] = {}

        if user_input is not None:
            collector = self._collector or str(user_input.get(CONF_COLLECTOR, ""))
            cleaned = _clean_user_input(user_input)
            cleaned[CONF_COLLECTOR] = collector

            postal_code = str(cleaned[CONF_POSTAL_CODE])
            house_number = str(cleaned[CONF_HOUSE_NUMBER])
            collector = str(cleaned[CONF_COLLECTOR])

            if not self._validate_postal_code(postal_code, collector):
                errors["base"] = "invalid_postal_code"
            elif not self._validate_house_number(house_number):
                errors["base"] = "invalid_house_number"
            else:
                await self.async_set_unique_id(unique_id_from(cleaned))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title="Afvalwijzer", data=cleaned)

            user_input = cleaned

        schema = self.add_suggested_values_to_schema(
            _address_schema_for(self._collector), user_input or {}
        )
        return self.async_show_form(
            step_id="address", data_schema=schema, errors=errors
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle reconfiguration of an existing config entry."""
        self._reconfigure_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        if self._reconfigure_entry is None:
            return self.async_abort(reason="reconfigure_failed")

        current = dict(self._reconfigure_entry.data)
        current.pop("id", None)
        return await self._async_show_reconfigure_form(user_input, current)

    async def _async_show_reconfigure_form(
        self,
        user_input: dict[str, Any] | None,
        current: dict[str, Any],
    ) -> config_entries.FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            typed_collector = str(user_input[CONF_COLLECTOR])
            resolved = _resolve_collector(typed_collector, current.get(CONF_COLLECTOR))
            cleaned = _clean_user_input(
                {**user_input, CONF_COLLECTOR: resolved or typed_collector}
            )

            postal_code = str(cleaned[CONF_POSTAL_CODE])
            house_number = str(cleaned[CONF_HOUSE_NUMBER])
            collector = str(cleaned[CONF_COLLECTOR])

            if resolved is None:
                errors[CONF_COLLECTOR] = "invalid_collector"
            elif not self._validate_postal_code(postal_code, collector):
                errors["base"] = "invalid_postal_code"
            elif not self._validate_house_number(house_number):
                errors["base"] = "invalid_house_number"
            else:
                assert self._reconfigure_entry is not None

                new_unique_id = unique_id_from(cleaned)
                await self.async_set_unique_id(new_unique_id)
                if self._reconfigure_entry.unique_id != new_unique_id:
                    # Abort if another entry already covers this address
                    self._abort_if_unique_id_configured()
                self.hass.config_entries.async_update_entry(
                    self._reconfigure_entry,
                    data=cleaned,
                    unique_id=new_unique_id,
                )
                await self.hass.config_entries.async_reload(
                    self._reconfigure_entry.entry_id
                )
                return self.async_abort(reason="reconfigure_successful")

            user_input = cleaned

        suggested = current.copy()
        if user_input:
            # A cleared code isn't in the input; don't bring back the stored one
            suggested.pop(CONF_DIFTAR_CODE, None)
            suggested.update(user_input)
        suggested[CONF_COLLECTOR] = _display_collector(
            str(suggested.get(CONF_COLLECTOR, ""))
        )

        schema = self.add_suggested_values_to_schema(
            _reconfigure_schema_for(suggested), suggested
        )
        return self.async_show_form(
            step_id=_RECONFIGURE_STEP_ID,
            data_schema=schema,
            errors=errors,
        )


class AfvalwijzerOptionsFlow(config_entries.OptionsFlow):
    """Handle Afvalwijzer options."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Initialize the options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle the options step."""
        errors = {}
        if user_input is not None:
            default_label = user_input.get(CONF_DEFAULT_LABEL, "")
            try:
                if default_label:
                    datetime.strptime(default_label, "%Y-%m-%d")
                    errors["base"] = "invalid_default_label_date"
            except ValueError:
                pass

            try:
                parse_duo_containers(user_input.get(CONF_DUO_CONTAINERS))
            except ValueError:
                errors[CONF_DUO_CONTAINERS] = "invalid_duo_containers"

            if not errors:
                cleaned = _clean_options_input(user_input)
                result = self.async_create_entry(title="", data=cleaned)
                return result

        # After an error, show what was submitted instead of the stored options.
        current = {**self._config_entry.options, **(user_input or {})}
        include_today = bool(current.get(CONF_INCLUDE_TODAY, DEFAULT_INCLUDE_TODAY))

        # The text fields don't default to their current value: the frontend leaves a
        # cleared field out of the submitted form, so the old value would come back.
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SHOW_FULL_TIMESTAMP,
                    default=current.get(
                        CONF_SHOW_FULL_TIMESTAMP, DEFAULT_SHOW_FULL_TIMESTAMP
                    ),
                ): cv.boolean,
                vol.Optional(
                    CONF_INCLUDE_TODAY,
                    default=include_today,
                ): cv.boolean,
                vol.Optional(
                    CONF_DEFAULT_LABEL,
                    default=DEFAULT_DEFAULT_LABEL,
                ): cv.string,
                vol.Optional(
                    CONF_EXCLUDE_LIST,
                    default=DEFAULT_EXCLUDE_LIST,
                ): cv.string,
                vol.Optional(
                    CONF_DUO_CONTAINERS,
                    # Not the current value: the frontend leaves a cleared field out
                    # of the submitted form, so the old value would come back.
                    default=DEFAULT_DUO_CONTAINERS,
                    description={
                        "suggested_value": (user_input or current).get(
                            CONF_DUO_CONTAINERS, DEFAULT_DUO_CONTAINERS
                        )
                    },
                ): cv.string,
                vol.Optional(
                    CONF_ENABLE_CALENDAR,
                    default=current.get(CONF_ENABLE_CALENDAR, DEFAULT_ENABLE_CALENDAR),
                ): cv.boolean,
                vol.Optional(
                    CONF_SEPARATE_CALENDARS,
                    default=current.get(
                        CONF_SEPARATE_CALENDARS, DEFAULT_SEPARATE_CALENDARS
                    ),
                ): cv.boolean,
                vol.Optional(
                    CONF_CALENDAR_SHOW_COLLECTOR,
                    default=current.get(
                        CONF_CALENDAR_SHOW_COLLECTOR, DEFAULT_CALENDAR_SHOW_COLLECTOR
                    ),
                ): cv.boolean,
            }
        )

        schema = self.add_suggested_values_to_schema(schema, current)
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)


def _clean_user_input(user_input: dict[str, Any]) -> dict[str, Any]:
    """Normalize and sanitize user input."""
    cleaned = dict(user_input)

    postal_code_raw = str(cleaned.get(CONF_POSTAL_CODE, ""))
    cleaned[CONF_POSTAL_CODE] = postal_code_raw.replace(" ", "").upper()

    suffix_raw = str(cleaned.get(CONF_SUFFIX, ""))
    cleaned[CONF_SUFFIX] = suffix_raw.strip().upper()

    street_name_raw = str(cleaned.get(CONF_STREET_NAME, ""))
    cleaned[CONF_STREET_NAME] = street_name_raw.strip()

    # Only store a code that is used: not an empty one, nor after switching collector.
    diftar_code = str(cleaned.pop(CONF_DIFTAR_CODE, None) or "").strip()
    collector = cleaned.get(CONF_COLLECTOR)
    if diftar_code and (
        collector is None or collector in SENSOR_COLLECTORS_MIJNAFVALWIJZER
    ):
        cleaned[CONF_DIFTAR_CODE] = diftar_code

    return cleaned


def _clean_options_input(options_input: dict[str, Any]) -> dict[str, Any]:
    """Normalize options and keep backward compatible legacy keys."""
    cleaned = dict(options_input)

    exclude_list_raw = str(cleaned.get(CONF_EXCLUDE_LIST, DEFAULT_EXCLUDE_LIST))
    cleaned[CONF_EXCLUDE_LIST] = exclude_list_raw.lower()

    cleaned[CONF_DUO_CONTAINERS] = str(
        cleaned.get(CONF_DUO_CONTAINERS, DEFAULT_DUO_CONTAINERS) or ""
    ).strip()

    default_label_raw = str(cleaned.get(CONF_DEFAULT_LABEL, DEFAULT_DEFAULT_LABEL))
    cleaned[CONF_DEFAULT_LABEL] = default_label_raw.strip() or DEFAULT_DEFAULT_LABEL

    include_today = bool(cleaned.get(CONF_INCLUDE_TODAY, DEFAULT_INCLUDE_TODAY))

    cleaned[CONF_EXCLUDE_PICKUP_TODAY] = not include_today

    return cleaned


def unique_id_from(cleaned: dict[str, Any]) -> str:
    """Return a unique ID based on collector and address."""
    collector = str(cleaned.get(CONF_COLLECTOR, "")).strip()
    postal_code = str(cleaned.get(CONF_POSTAL_CODE, "")).strip()
    house_number = str(cleaned.get(CONF_HOUSE_NUMBER, "")).strip()
    suffix = str(cleaned.get(CONF_SUFFIX, "")).strip()
    street_name = str(cleaned.get(CONF_STREET_NAME, "")).strip()

    if street_name:
        return f"{collector}:{postal_code}:{house_number}:{suffix}:{street_name}".strip(
            ":"
        )
    else:
        return f"{collector}:{postal_code}:{house_number}:{suffix}".strip(":")


def _validate_postal_code(postal_code: str, collector: str) -> bool:
    """Validate Dutch postal code format (e.g., 1234AB)."""
    if collector in SENSOR_COLLECTORS_RECYCLEAPP:
        return bool(_POSTAL_CODE_BE_RE.match(postal_code.strip()))
    return bool(_POSTAL_CODE_NL_RE.match(postal_code.strip()))


def _validate_house_number(house_number: str) -> bool:
    """Validate that the street number is a positive integer."""
    return house_number.strip().isdigit()
