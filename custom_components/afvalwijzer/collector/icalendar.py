"""Afvalwijzer icalendar."""

from __future__ import annotations

from datetime import datetime
import logging

import requests

from ..common.main_functions import describe_request_error, parse_ical_waste_data
from ..const.const import SENSOR_COLLECTORS_ICALENDAR

_LOGGER = logging.getLogger(__name__)

_DEFAULT_TIMEOUT: tuple[float, float] = (5.0, 60.0)


def _build_url(
    provider: str, year: int, postal_code: str, house_number: str, suffix: str
) -> str:
    if provider not in SENSOR_COLLECTORS_ICALENDAR:
        raise ValueError(f"Invalid provider: {provider}, please verify")

    return SENSOR_COLLECTORS_ICALENDAR[provider].format(
        year,
        postal_code,
        house_number,
        suffix,
    )


def _fetch_waste_data_raw(
    session: requests.Session,
    url: str,
    *,
    timeout: tuple[float, float],
    verify: bool,
) -> str:
    response = session.get(url, timeout=timeout, verify=verify)
    response.raise_for_status()
    return response.text or ""


def get_waste_data_raw(
    provider: str,
    postal_code: str,
    house_number: str,
    suffix: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = _DEFAULT_TIMEOUT,
    verify: bool = True,
) -> list[dict[str, str]]:
    """Return waste_data_raw."""

    session = session or requests.Session()

    year = datetime.today().year
    url = _build_url(provider, year, postal_code, house_number, suffix)

    try:
        waste_data_raw_temp = _fetch_waste_data_raw(
            session,
            url,
            timeout=timeout,
            verify=verify,
        )

    except requests.exceptions.RequestException as err:
        detail = describe_request_error(err)
        _LOGGER.error("iCalendar request error (%s)", detail)
        raise ValueError(f"iCalendar request failed ({detail})") from err

    # Also fetch next year, so the schedule does not run dry at the end of the
    # year. Next year's calendar may not be published yet, so failures are ignored.
    next_url = _build_url(provider, year + 1, postal_code, house_number, suffix)
    next_year = year + 1
    next_url = _build_url(provider, next_year, postal_code, house_number, suffix)
    try:
        next_year_raw = _fetch_waste_data_raw(
            session,
            next_url,
            timeout=timeout,
            verify=verify,
        )
        waste_data_raw_temp = f"{waste_data_raw_temp}\n{next_year_raw}".strip()
    except requests.exceptions.RequestException as err:
        detail = describe_request_error(err)
        _LOGGER.debug(
            "iCalendar: no data for %s (%s)", next_year, detail
        )

    if not waste_data_raw_temp:
        _LOGGER.error("No waste data found!")
        return []

    try:
        waste_data_raw = parse_ical_waste_data(waste_data_raw_temp, postal_code)
        # Edam-Volendam ignores the year and answers both requests alike.
        unique = {(item["type"], item["date"]): item for item in waste_data_raw}
        return list(unique.values())
    except (ValueError, KeyError) as err:
        # ValueError can occur on datetime parsing if upstream format changes
        _LOGGER.error("iCalendar invalid and/or no data received")
        raise ValueError("Invalid and/or no data received from iCalendar") from err
