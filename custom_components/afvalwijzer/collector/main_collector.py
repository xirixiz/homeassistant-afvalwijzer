"""Afvalwijzer main collector."""

import logging

import requests

from ..common.waste_data_transformer import WasteDataTransformer
from ..const.const import (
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
)
from . import (
    afvalinfolijn,
    amsterdam,
    burgerportaal,
    circulus,
    deafvalapp,
    icalendar,
    irado,
    klikogroep,
    mijnafvalhulp,
    mijnafvalwijzer,
    montferland,
    omrin,
    opzet,
    rd4,
    recycleapp,
    reinis,
    rova,
    straatbeeld,
    ximmio,
)

_LOGGER = logging.getLogger(__name__)


# Providers with notification support, paired with their notification getter.
# Shared by MainCollector._get_notification_data_raw (to fetch notifications)
# and provider_supports_notifications (to check support without fetching).
NOTIFICATION_PROVIDERS = [
    (SENSOR_COLLECTORS_OPZET, opzet.get_notification_data_raw),
    (SENSOR_COLLECTORS_MIJNAFVALWIJZER, mijnafvalwijzer.get_notification_data_raw),
    (SENSOR_COLLECTORS_RD4, rd4.get_notification_data_raw),
]


class MainCollector:
    """MainCollector collects and transforms waste data from various providers."""

    @staticmethod
    def provider_supports_notifications(provider: str) -> bool:
        """Return True if the given provider is known to support notifications.

        This is a static capability check based only on the provider name, so it
        can be used before any data has been fetched (e.g. to decide whether the
        notifications sensor entity should exist at all).
        """
        provider = str(provider).strip().lower()
        for sensor_set, _getter in NOTIFICATION_PROVIDERS:
            keys = sensor_set.keys() if isinstance(sensor_set, dict) else sensor_set
            if provider in keys:
                return True
        return False

    def __init__(
        self,
        provider: str,
        postal_code: str,
        house_number: str,
        suffix: str,
        street_name: str,
        *,
        exclude_pickup_today,
        exclude_list: str,
        default_label: str,
        duo_containers: str = "",
    ):
        """Initialize MainCollector with parameters and fetch waste data."""
        # Normalize input parameters
        self.provider = str(provider).strip().lower()
        self.postal_code = str(postal_code).strip().upper()
        self.house_number = str(house_number).strip()
        self.suffix = str(suffix).strip().lower()
        self.street_name = str(street_name).strip().lower()
        self.exclude_pickup_today = self._normalize_bool_param(exclude_pickup_today)
        self.exclude_list = str(exclude_list).strip().lower()
        self.default_label = str(default_label).strip()
        self.duo_containers = str(duo_containers or "").strip()

        # One session for all requests in this refresh (waste + notifications)
        self._session = requests.Session()

        # Get raw waste data using the appropriate provider method
        waste_data_raw = self._get_waste_data_raw()

        # Transform raw waste data
        self._waste_data = WasteDataTransformer(
            waste_data_raw,
            self.exclude_pickup_today,
            self.exclude_list,
            self.default_label,
            self.duo_containers,
        )

        # Get notification data
        self._notification_data = self._get_notification_data_raw()

    def _normalize_bool_param(self, param) -> str:
        """Normalize a parameter that might be a boolean or string into a lowercase string."""
        if isinstance(param, bool):
            return str(param).lower()
        return str(param).strip().lower()

    def _get_waste_data_raw(self):
        """Determine the correct provider module to call based on the provider and retrieves raw waste data."""
        try:
            # list of providers with common parameter signatures
            common_providers = [
                (SENSOR_COLLECTORS_MIJNAFVALWIJZER, mijnafvalwijzer.get_waste_data_raw),
                (SENSOR_COLLECTORS_AFVALINFOLIJN, afvalinfolijn.get_waste_data_raw),
                (SENSOR_COLLECTORS_AMSTERDAM, amsterdam.get_waste_data_raw),
                (SENSOR_COLLECTORS_BURGERPORTAAL, burgerportaal.get_waste_data_raw),
                (SENSOR_COLLECTORS_CIRCULUS, circulus.get_waste_data_raw),
                (SENSOR_COLLECTORS_DEAFVALAPP, deafvalapp.get_waste_data_raw),
                (SENSOR_COLLECTORS_ICALENDAR, icalendar.get_waste_data_raw),
                (SENSOR_COLLECTORS_IRADO, irado.get_waste_data_raw),
                (SENSOR_COLLECTORS_KLIKOGROEP, klikogroep.get_waste_data_raw),
                (SENSOR_COLLECTORS_MIJNAFVALHULP, mijnafvalhulp.get_waste_data_raw),
                (SENSOR_COLLECTORS_MONTFERLAND, montferland.get_waste_data_raw),
                (SENSOR_COLLECTORS_OMRIN, omrin.get_waste_data_raw),
                (SENSOR_COLLECTORS_OPZET, opzet.get_waste_data_raw),
                (SENSOR_COLLECTORS_RD4, rd4.get_waste_data_raw),
                (SENSOR_COLLECTORS_RECYCLEAPP, recycleapp.get_waste_data_raw),
                (SENSOR_COLLECTORS_REINIS, reinis.get_waste_data_raw),
                (SENSOR_COLLECTORS_ROVA, rova.get_waste_data_raw),
                (SENSOR_COLLECTORS_STRAATBEELD, straatbeeld.get_waste_data_raw),
                (SENSOR_COLLECTORS_XIMMIO_IDS, ximmio.get_waste_data_raw),
            ]
            for sensor_set, getter in common_providers:
                # sensor_set might be a list or a dict (using its keys)
                keys = sensor_set.keys() if isinstance(sensor_set, dict) else sensor_set
                if self.provider in keys:
                    args = [
                        self.provider,
                        self.postal_code,
                        self.house_number,
                        self.suffix,
                    ]
                    if self.provider in SENSOR_COLLECTORS_RECYCLEAPP:
                        args.append(self.street_name)
                    return getter(*args, session=self._session)
            _LOGGER.error("Unknown provider: %s", self.provider)
            raise ValueError(f"Unknown provider: {self.provider}")

        except ValueError as err:
            _LOGGER.error("Check afvalwijzer platform settings: %s", err)
            raise
        except (AttributeError, KeyError, TypeError) as err:
            # An answer of another shape than the collector expects (a list where a
            # dict was expected, a missing key). Report it like any unreadable answer;
            # the exception itself isn't logged, as it can quote the data.
            _LOGGER.error("Invalid and/or no data received from %s", self.provider)
            raise ValueError(
                f"Invalid and/or no data received from {self.provider}"
            ) from err

    def _get_notification_data_raw(self):
        """Retrieve notification data from providers that support it.

        Returns an empty list if provider doesn't support notifications.
        """

        try:
            for sensor_set, getter in NOTIFICATION_PROVIDERS:
                keys = sensor_set.keys() if isinstance(sensor_set, dict) else sensor_set
                if self.provider in keys:
                    return getter(
                        self.provider,
                        self.postal_code,
                        self.house_number,
                        self.suffix,
                        session=self._session,
                    )

            # Provider doesn't support notifications
            _LOGGER.debug("Provider %s does not support notifications", self.provider)
            return []

        except Exception as err:
            _LOGGER.warning(
                "Could not fetch notification data for %s: %s", self.provider, err
            )
            return []

    @property
    def waste_data_raw(self):
        """Return the full parsed pickup schedule (all future dates, all types)."""
        return self._waste_data.waste_data_raw

    @property
    def waste_data_with_today(self):
        """Return waste data including today's pickups."""
        return self._waste_data.waste_data_with_today

    @property
    def waste_data_without_today(self):
        """Return waste data excluding today's pickups."""
        return self._waste_data.waste_data_without_today

    @property
    def waste_data_provider(self):
        """Return the waste data provider name."""
        return self._waste_data.waste_data_provider

    @property
    def waste_types_provider(self):
        """Return the waste types provided by the provider."""
        return self._waste_data.waste_types_provider

    @property
    def waste_data_custom(self):
        """Return the custom waste data."""
        return self._waste_data.waste_data_custom

    @property
    def waste_types_custom(self):
        """Return the custom waste types."""
        return self._waste_data.waste_types_custom

    @property
    def notification_data(self):
        """Returns the provider notification data."""
        return self._notification_data

    @property
    def notification_count(self):
        """Returns the number of provider notifications."""
        return len(self._notification_data)
