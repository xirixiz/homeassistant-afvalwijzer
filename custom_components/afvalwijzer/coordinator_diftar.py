"""DataUpdateCoordinator for the diftar collections.

Separate from the pickup schedule: a slow or broken diftar site never holds it up.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import logging
from random import randint
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .collector.diftar import (
    DiftarLoginError,
    DiftarNotAvailableError,
    get_diftar_data,
)
from .common.main_functions import describe_request_error
from .common.sensor_utils import address_key
from .const.const import (
    CONF_COLLECTOR,
    CONF_DIFTAR_CODE,
    CONF_HOUSE_NUMBER,
    CONF_POSTAL_CODE,
    CONF_SUFFIX,
    DOMAIN,
    SENSOR_COLLECTORS_MIJNAFVALWIJZER,
)

_LOGGER = logging.getLogger(__name__)

_STORAGE_VERSION = 1

# Diftar needs a login on the website. Collections change at most once a day, and
# logging in too often (certainly with a wrong code) might get an address blocked.
DIFTAR_INTERVAL = timedelta(hours=12)


def supports_diftar(config: dict[str, Any]) -> bool:
    """Return True if the collector has diftar data and a code is configured."""
    return bool(
        config.get(CONF_COLLECTOR) in SENSOR_COLLECTORS_MIJNAFVALWIJZER
        and config.get(CONF_DIFTAR_CODE)
    )


def _build_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store[dict[str, Any]](
        hass, _STORAGE_VERSION, f"{DOMAIN}_{entry_id}.diftar", private=True
    )


async def async_remove_diftar_store(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the stored diftar data of a config entry."""
    await _build_store(hass, entry_id).async_remove()


class DiftarCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Fetch the diftar collections, at most once per interval.

    The time of the next login is stored, so a restart or reload doesn't log in
    again. Failures wait for the interval too.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict[str, Any],
        entry_id: str,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_diftar",
            update_interval=DIFTAR_INTERVAL,
        )
        self.config = config
        self._store = _build_store(hass, entry_id)
        self._next_fetch: datetime | None = None

    @property
    def is_due(self) -> bool:
        """Return True if it is time to log in again."""
        # A minute of slack: the timer isn't exact
        return self._next_fetch is None or (
            self._next_fetch - dt_util.utcnow() < timedelta(minutes=1)
        )

    def _login_id(self) -> str:
        """Identify the address and code, so that a corrected code is tried at once."""
        login = f"{address_key(self.config)}|{self.config.get(CONF_DIFTAR_CODE)}"
        return hashlib.sha256(login.encode()).hexdigest()

    async def async_load(self) -> None:
        """Load the previous data and the time of the next login."""
        try:
            stored = await self._store.async_load()
            if not stored or stored.get("login_id") != self._login_id():
                return
            self.data = stored.get("data")
            self._next_fetch = dt_util.parse_datetime(stored["next_fetch"])
        except Exception as err:
            _LOGGER.debug("Failed to load the diftar data: %s", type(err).__name__)
            return
        self._wait_for_next_fetch()

    def _wait_for_next_fetch(self) -> None:
        """Let Home Assistant refresh at the time of the next login."""
        if self._next_fetch is not None:
            self.update_interval = max(
                self._next_fetch - dt_util.utcnow(), timedelta(minutes=1)
            )

    @staticmethod
    def _next_fetch_after(now: datetime) -> datetime:
        """Return the time of the next login: the interval, or sooner at New Year."""
        new_year = dt_util.start_of_local_day(
            now.replace(year=now.year + 1, month=1, day=1)
        ) + timedelta(seconds=randint(60, 600))
        return min(
            dt_util.as_utc(now) + DIFTAR_INTERVAL,
            dt_util.as_utc(new_year),
        )

    async def _async_update_data(self) -> dict[str, Any] | None:
        """Log in and fetch the collections, if it is time to; never raises.

        A rejected code or an address without diftar drops the data, any other failure keeps the previous data.
        """
        if not self.is_due:
            self._wait_for_next_fetch()
            return self.data

        now = dt_util.now()
        data = self.data
        try:
            data = await self.hass.async_add_executor_job(
                get_diftar_data,
                self.config.get(CONF_POSTAL_CODE),
                self.config.get(CONF_HOUSE_NUMBER),
                self.config.get(CONF_SUFFIX),
                self.config.get(CONF_DIFTAR_CODE),
                now.date(),
            )
        except DiftarLoginError:
            _LOGGER.warning(
                "The diftar code was not accepted by mijnafvalwijzer.nl; "
                "check it by reconfiguring the integration"
            )
            data = None
        except DiftarNotAvailableError:
            _LOGGER.warning(
                "mijnafvalwijzer.nl has no diftar page for this address; check the "
                "address, or remove the diftar code by reconfiguring the integration"
            )
            data = None
        except Exception as err:
            _LOGGER.warning(
                "Could not fetch the diftar data (%s)", describe_request_error(err)
            )

        self._next_fetch = self._next_fetch_after(now)
        self._wait_for_next_fetch()
        await self._store.async_save(
            {
                "login_id": self._login_id(),
                "next_fetch": self._next_fetch.isoformat(),
                "data": data,
            }
        )
        return data
