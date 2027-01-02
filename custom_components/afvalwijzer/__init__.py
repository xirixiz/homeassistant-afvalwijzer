"""Afvalwijzer afvalwijzer module."""

from __future__ import annotations

from functools import partial
import json
import logging
import pathlib
from random import randint
from typing import TYPE_CHECKING, Any

from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import async_call_later, async_track_time_change

from .common.sensor_utils import address_label
from .const.const import (
    COLLECTOR_LABELS,
    CONF_COLLECTOR,
    CONF_DEFAULT_LABEL,
    CONF_EXCLUDE_LIST,
    CONF_EXCLUDE_PICKUP_TODAY,
    CONF_HOUSE_NUMBER,
    CONF_INCLUDE_TODAY,
    CONF_POSTAL_CODE,
    CONF_SHOW_FULL_TIMESTAMP,
    DEFAULT_DEFAULT_LABEL,
    DEFAULT_EXCLUDE_LIST,
    DEFAULT_INCLUDE_TODAY,
    DEFAULT_SHOW_FULL_TIMESTAMP,
    DEPRECATED_PROVIDERS,
    DIFTAR_KEY,
    DOMAIN,
    ENTRY_DATA_KEYS,
    SPLIT_PROVIDERS,
)
from .coordinator import AfvalwijzerDataUpdateCoordinator, async_remove_cache
from .coordinator_diftar import (
    DiftarCoordinator,
    async_remove_diftar_store,
    supports_diftar,
)

_LOGGER = logging.getLogger(__name__)

_TRANSLATIONS_DIR = pathlib.Path(__file__).parent / "translations"


def _load_sensor_translations(lang: str) -> dict[str, Any]:
    """Load the entity.sensor translation table for the given language.

    Falls back to the base language for regional codes, then to English.
    """
    try:
        base_lang = lang.split("-", maxsplit=1)[0].lower()
        trans_path = _TRANSLATIONS_DIR / f"{base_lang}.json"
        if not trans_path.is_file():
            trans_path = _TRANSLATIONS_DIR / "en.json"
        with open(trans_path, encoding="utf-8") as f:
            return json.load(f).get("entity", {}).get("sensor", {})
    except Exception as err:
        _LOGGER.warning("Failed to load sensor translations for %s: %s", lang, err)
        return {}


if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.typing import ConfigType

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.CALENDAR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _derive_include_today_from_legacy(entry: ConfigEntry) -> bool:
    raw = entry.data.get(CONF_EXCLUDE_PICKUP_TODAY)
    if raw is None:
        return DEFAULT_INCLUDE_TODAY

    raw_str = str(raw).lower()
    exclude_today = raw_str in ("true", "yes", "1", "on")
    return not exclude_today


def _migrate_options_if_needed(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Ensure required options exist, migrating from legacy entry.data if needed."""
    # An import from YAML used to copy the address into the options, where it kept
    # overriding the provider and address the entry was changed to.
    options: dict[str, Any] = {
        key: value
        for key, value in entry.options.items()
        if key not in ENTRY_DATA_KEYS or key not in entry.data
    }
    changed = len(options) != len(entry.options)

    if CONF_INCLUDE_TODAY not in options:
        options[CONF_INCLUDE_TODAY] = _derive_include_today_from_legacy(entry)
        changed = True

    if CONF_SHOW_FULL_TIMESTAMP not in options:
        options[CONF_SHOW_FULL_TIMESTAMP] = DEFAULT_SHOW_FULL_TIMESTAMP
        changed = True

    if CONF_DEFAULT_LABEL not in options:
        options[CONF_DEFAULT_LABEL] = str(
            entry.data.get(CONF_DEFAULT_LABEL, DEFAULT_DEFAULT_LABEL)
        )
        changed = True

    if CONF_EXCLUDE_LIST not in options:
        options[CONF_EXCLUDE_LIST] = str(
            entry.data.get(CONF_EXCLUDE_LIST, DEFAULT_EXCLUDE_LIST)
        )
        changed = True

    if changed:
        hass.config_entries.async_update_entry(entry, options=options)

    return options


# Every collector needs these. They are validated when the entry is created, but
# an entry whose stored data lost one (an old beta, a manual edit) would otherwise
# be sent to the provider empty and only end in a vague "no data" error.
_REQUIRED_CONFIG = (CONF_COLLECTOR, CONF_POSTAL_CODE, CONF_HOUSE_NUMBER)


def _validate_required_config(config: dict[str, Any]) -> None:
    """Fail the setup with a clear message when required address data is missing."""
    missing = [
        key for key in _REQUIRED_CONFIG if not str(config.get(key) or "").strip()
    ]
    if missing:
        raise ConfigEntryError(
            f"Missing {', '.join(missing)} in the configuration. "
            "Please reconfigure the integration."
        )


def _build_effective_config(
    entry: ConfigEntry, options: dict[str, Any]
) -> dict[str, Any]:
    """Merge entry data and options, with options taking precedence."""
    return {**dict(entry.data), **options}


def _split_provider_issue_id(entry: ConfigEntry) -> str:
    return f"provider_split_{entry.entry_id}"


def _update_split_provider_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Raise a repair while the entry uses a provider that was split up."""
    provider = entry.data.get(CONF_COLLECTOR)
    if provider not in SPLIT_PROVIDERS:
        ir.async_delete_issue(hass, DOMAIN, _split_provider_issue_id(entry))
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        _split_provider_issue_id(entry),
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="provider_split",
        translation_placeholders={
            "address": address_label(dict(entry.data)),
            "provider": provider,
        },
    )


def _deprecated_provider_issue_id(entry: ConfigEntry) -> str:
    return f"provider_deprecated_{entry.entry_id}"


def _update_deprecated_provider_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Raise a repair while the entry uses a provider that was replaced."""
    provider = entry.data.get(CONF_COLLECTOR)
    if provider not in DEPRECATED_PROVIDERS:
        ir.async_delete_issue(hass, DOMAIN, _deprecated_provider_issue_id(entry))
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        _deprecated_provider_issue_id(entry),
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="provider_deprecated",
        translation_placeholders={
            "address": address_label(dict(entry.data)),
            "provider": COLLECTOR_LABELS[provider],
            "new_provider": COLLECTOR_LABELS[DEPRECATED_PROVIDERS[provider]],
        },
    )


def _unknown_address_issue_id(entry: ConfigEntry) -> str:
    return f"unknown_address_{entry.entry_id}"


def _update_unknown_address_issue(
    hass: HomeAssistant, entry: ConfigEntry, known: bool
) -> None:
    """Raise a repair while the provider has no data for the address."""
    if known:
        ir.async_delete_issue(hass, DOMAIN, _unknown_address_issue_id(entry))
        return

    provider = entry.data[CONF_COLLECTOR]
    ir.async_create_issue(
        hass,
        DOMAIN,
        _unknown_address_issue_id(entry),
        data={"entry_id": entry.entry_id, "provider": provider},
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="unknown_address",
        translation_placeholders={
            "address": address_label(dict(entry.data)),
            "provider": provider,
        },
    )


def _clear_unknown_address_issue_of_other_provider(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Drop the repair once the entry was reconfigured to another provider.

    With the same provider it stays until a refresh succeeds: deleting it here would
    also forget that the user ignored it.
    """
    issue = ir.async_get(hass).async_get_issue(DOMAIN, _unknown_address_issue_id(entry))
    if issue and (issue.data or {}).get("provider") != entry.data.get(CONF_COLLECTOR):
        ir.async_delete_issue(hass, DOMAIN, issue.issue_id)


@callback
def _remove_diftar_sensor(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the sensor after the code was cleared or the provider switched."""
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.domain == "sensor" and entity.translation_key == DIFTAR_KEY:
            registry.async_remove(entity.entity_id)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Afvalwijzer integration."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Afvalwijzer from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    options = _migrate_options_if_needed(hass, entry)
    effective_config = _build_effective_config(entry, options)
    _validate_required_config(effective_config)
    # Before the first refresh: the old provider may no longer return any data.
    _update_split_provider_issue(hass, entry)
    _update_deprecated_provider_issue(hass, entry)
    _clear_unknown_address_issue_of_other_provider(hass, entry)

    coordinator = AfvalwijzerDataUpdateCoordinator(
        hass, effective_config, entry.entry_id
    )

    coordinator.on_address_known = partial(_update_unknown_address_issue, hass, entry)

    # Pre-load translations (avoids blocking I/O in sensor callbacks).
    coordinator.sensor_translations = await hass.async_add_executor_job(
        _load_sensor_translations, hass.config.language
    )

    cache_loaded = await coordinator.async_load_cache()

    if not cache_loaded:
        await coordinator.async_config_entry_first_refresh()
    else:
        hass.async_create_task(coordinator.async_request_refresh())

    diftar_coordinator: DiftarCoordinator | None = None
    if supports_diftar(effective_config):
        diftar_coordinator = DiftarCoordinator(
            hass, effective_config, entry.entry_id, entry
        )
        await diftar_coordinator.async_load()
    else:
        _remove_diftar_sensor(hass, entry)

    hass.data[DOMAIN][entry.entry_id] = {
        "data": dict(entry.data),
        "options": options,
        "config": effective_config,
        "coordinator": coordinator,
        "diftar_coordinator": diftar_coordinator,
    }

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    # Holds the cancel callback of a pending jittered refresh, so unload can
    # cancel it without registering a new async_on_unload every midnight.
    pending_refresh: list[Any] = []

    @callback
    def _schedule_midnight_update(now: Any) -> None:
        """Trigger an update at midnight with a randomized jitter."""
        jitter = randint(1, 600)
        _LOGGER.debug("Scheduling midnight refresh in %s seconds", jitter)

        async def _do_update(_: Any) -> None:
            pending_refresh.clear()
            await coordinator.async_request_refresh()

        pending_refresh.clear()
        pending_refresh.append(async_call_later(hass, jitter, _do_update))

    @callback
    def _cancel_pending_refresh() -> None:
        for cancel in pending_refresh:
            cancel()
        pending_refresh.clear()

    entry.async_on_unload(_cancel_pending_refresh)
    entry.async_on_unload(
        async_track_time_change(
            hass, _schedule_midnight_update, hour=0, minute=0, second=0
        )
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if diftar_coordinator and diftar_coordinator.is_due:
        # In the background: the setup must not wait for the diftar site
        entry.async_create_background_task(
            hass, diftar_coordinator.async_refresh(), "afvalwijzer diftar"
        )

    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up the repairs and the cache file when a config entry is removed."""
    ir.async_delete_issue(hass, DOMAIN, _split_provider_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, _deprecated_provider_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, _unknown_address_issue_id(entry))
    try:
        await async_remove_cache(hass, entry.entry_id)
        await async_remove_diftar_store(hass, entry.entry_id)
    except Exception as err:
        _LOGGER.debug("Failed to remove Afvalwijzer cache: %s", err)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an Afvalwijzer config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok
