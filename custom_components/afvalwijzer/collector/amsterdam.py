"""Afvalwijzer amsterdam."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import re
from typing import Any

import requests

from ..common.main_functions import (
    describe_request_error,
    format_postal_code,
    waste_type_rename,
)
from ..const.const import SENSOR_COLLECTORS_AMSTERDAM

_LOGGER = logging.getLogger(__name__)

_DEFAULT_TIMEOUT: tuple[float, float] = (5.0, 60.0)

# The Amsterdam API gateway blocks the default python-requests User-Agent.
_USER_AGENT = "Afvalwijzer (+https://github.com/xirixiz/homeassistant-afvalwijzer)"

# Amsterdam collects plastic together with the rest waste.
_TYPE_ALIASES = {"plastic": "pmd-restafval"}

# A listed pickup date: 23-1, 05-11-26 or 05-11-2026.
_DATE_RE = re.compile(r"(?<![\w-])\d{1,2}-\d{1,2}(?:-(?:\d{4}|\d{2}))?(?![\w-])")

WEEKDAY_MAP: dict[str, int] = {
    "maandag": 1,
    "dinsdag": 2,
    "woensdag": 3,
    "donderdag": 4,
    "vrijdag": 5,
    "zaterdag": 6,
    "zondag": 7,
}


def _build_url(provider: str) -> str:
    """Build the base URL for the Amsterdam collector."""
    if provider not in SENSOR_COLLECTORS_AMSTERDAM:
        raise ValueError(f"Invalid provider: {provider}, please verify")

    url = SENSOR_COLLECTORS_AMSTERDAM[provider]
    return url.rstrip("/")


def _parse_date(date_str: str, today: datetime) -> datetime | None:
    """Parse Amsterdam date strings into datetime objects."""
    date_str = (date_str or "").strip()
    if not date_str:
        return None

    for fmt in ("%d-%m-%y", "%d-%m-%Y", "%d-%m"):
        try:
            if fmt == "%d-%m":
                # Without a year the date is in the year of today. Add it to the
                # text: parsing a day and month alone is deprecated (it changes in
                # Python 3.15) and cannot parse 29 February.
                return datetime.strptime(f"{date_str}-{today.year}", "%d-%m-%Y")
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    _LOGGER.error("AMSTERDAM: Unable to process date: %s", date_str)
    return None


def _date_in_future(
    dates_list: list[datetime], current_date: datetime
) -> list[datetime]:
    """Drop past dates. Today's pickup is kept for the whole collection day."""
    return [d for d in dates_list if d.date() >= current_date.date()]


def _calculate_day_delta(
    week_day: int, today: datetime, frequency_type: str | None = None
) -> int:
    """Calculate the day delta based on weekday and frequency."""
    iso = today.isocalendar()
    current_week = iso[1]
    current_weekday = iso[2]
    is_even_week = current_week % 2 == 0

    if frequency_type == "oneven":
        if is_even_week:
            return (week_day - current_weekday) + 7
        if current_weekday > week_day:
            return (week_day - current_weekday) + 14
        return week_day - current_weekday

    if frequency_type == "even":
        if not is_even_week:
            return (week_day - current_weekday) + 7
        if current_weekday > week_day:
            return (week_day - current_weekday) + 14
        return week_day - current_weekday

    if current_weekday > week_day:
        return (week_day - current_weekday) + 7
    return week_day - current_weekday


def _generate_dates_for_year(
    day_delta: int,
    week_interval: int,
    current_date: datetime,
    even_weeks: bool = False,
) -> list[datetime]:
    """Generate collection dates for roughly one year."""
    dates: list[datetime] = []
    week_offset = 0

    while week_offset <= 52:
        date = current_date + timedelta(days=day_delta, weeks=week_offset)

        if week_interval > 1:
            week_num = date.isocalendar()[1]
            if ((week_num % 2 == 0) and not even_weeks) or (
                (week_num % 2 > 0) and even_weeks
            ):
                date = date - timedelta(weeks=1)
                if (date.isocalendar()[1] % 2 > 0) and even_weeks:
                    date = date + timedelta(weeks=2)
                    week_offset += 2
                else:
                    week_offset -= 1

        dates.append(date)
        week_offset += week_interval

    return dates


def _monthly_occurrences(frequency: str) -> list[int]:
    """Return which matching weekdays of the month are meant, if any.

    "2e van de maand" gives [2], "1e en 3e van de maand" gives [1, 3].
    """
    compact = frequency.lower().replace(" ", "")
    if "vandemaand" not in compact:
        return []
    return [int(n) for n in re.findall(r"(?<!\d)([1-5])e", compact)]


def _week_parity(frequency: str) -> str | None:
    """Return "even" or "oneven" for a frequency in even or odd weeks."""
    match = re.search(r"\b(?:on)?even\b", frequency.lower())
    return match.group() if match else None


def _generate_monthly_dates_for_year(
    week_day: int, today: datetime, occurrence: int = 1
) -> list[datetime]:
    """Generate the nth matching weekday of each month for roughly one year.

    Months without a 5th such weekday are skipped. Today's pickup is kept for the
    whole collection day.
    """
    dates: list[datetime] = []
    for month_offset in range(13):
        year = today.year + (today.month - 1 + month_offset) // 12
        month = (today.month - 1 + month_offset) % 12 + 1
        first_of_month = datetime(year, month, 1)
        day_delta = (week_day - first_of_month.isoweekday()) % 7
        date = first_of_month + timedelta(days=day_delta, weeks=occurrence - 1)
        if date.month == month:
            dates.append(date)
    return [d for d in dates if d.date() >= today.date()]


def _build_query_params(
    postal_code: str, house_number: str, suffix: str
) -> list[dict[str, str]]:
    """Build query parameter variants for suffix handling."""
    base_params = {
        "postcode": postal_code,
        "huisnummer": str(house_number),
    }

    if not suffix:
        return [base_params]

    sfx = suffix.strip()
    attempts = [
        {**base_params, "huisletter": sfx.lower()},
        {**base_params, "huisnummertoevoeging": sfx.lower()},
        {**base_params, "huisletter": sfx.upper()},
        {**base_params, "huisnummertoevoeging": sfx.upper()},
        base_params,
    ]
    return attempts


def _check_response_is_valid(text: str) -> bool:
    return bool(text) and len(text) > 220


def _fetch_waste_data_raw_temp(
    session: requests.Session,
    base_url: str,
    params_list: list[dict[str, str]],
    *,
    timeout: tuple[float, float],
    verify: bool,
) -> dict[str, Any]:
    """Fetch raw waste data using multiple suffix variants."""
    for params in params_list:
        response = session.get(
            f"{base_url}/",
            params=params,
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
            verify=verify,
        )
        response.raise_for_status()

        if _check_response_is_valid(response.text):
            return response.json()

    raise ValueError("Invalid and/or no data received from AMSTERDAM")


def _parse_waste_data_raw(
    waste_data_raw_temp: list[dict[str, Any]],
    postal_code: str = "",
) -> list[dict[str, str]]:
    waste_data_raw: list[dict[str, str]] = []
    today = datetime.now()

    for item in waste_data_raw_temp:
        if not _is_item_valid(item):
            continue

        code = (item.get("afvalwijzerFractieCode") or "").strip().lower()
        waste_type = waste_type_rename(_TYPE_ALIASES.get(code, code), postal_code)
        if not waste_type:
            continue

        waste_data_raw.extend(
            {
                "type": waste_type,
                "date": date.replace(
                    hour=0, minute=0, second=0, microsecond=0
                ).strftime("%Y-%m-%d"),
            }
            for date in _process_collection_dates(item, today)
        )

    return sorted(waste_data_raw, key=lambda d: (d["date"], d["type"]))


def _is_item_valid(item: dict[str, Any]) -> bool:
    """Validate a single API item."""
    freq = item.get("afvalwijzerAfvalkalenderFrequentie")
    waar = item.get("afvalwijzerWaar") or ""
    code = item.get("afvalwijzerFractieCode")
    days = item.get("afvalwijzerOphaaldagen")

    return bool(freq or ("stoep" in waar)) and bool(code and days)


def _process_collection_dates(item: dict[str, Any], today: datetime) -> list[datetime]:
    """Convert frequency and weekday data into future dates."""
    collection_days = (
        (item.get("afvalwijzerOphaaldagen") or "").replace(" ", "").split(",")
    )
    future_dates: list[datetime] = []

    for day in collection_days:
        week_day = WEEKDAY_MAP.get(day)
        if not week_day:
            continue

        frequency = item.get("afvalwijzerAfvalkalenderFrequentie") or ""

        if not frequency:
            day_delta = _calculate_day_delta(week_day, today)
            future_dates.extend(_generate_dates_for_year(day_delta, 1, today))
            continue

        if occurrences := _monthly_occurrences(frequency):
            for occurrence in occurrences:
                future_dates.extend(
                    _generate_monthly_dates_for_year(week_day, today, occurrence)
                )
            continue

        if parity := _week_parity(frequency):
            day_delta = _calculate_day_delta(week_day, today, parity)
            future_dates.extend(
                _generate_dates_for_year(day_delta, 2, today, parity == "even")
            )
            continue

        # Explicit dates. For "om de 4 weken" they are listed in the remark.
        remark = item.get("afvalwijzerAfvalkalenderOpmerking") or ""
        date_strings = _DATE_RE.findall(frequency) or _DATE_RE.findall(remark)
        if not date_strings:
            _LOGGER.warning(
                "AMSTERDAM: No collection dates found for frequency: %s", frequency
            )
        dates: list[datetime] = []
        for date_str in date_strings:
            parsed = _parse_date(date_str, today)
            if parsed:
                dates.append(parsed)
        future_dates.extend(_date_in_future(dates, today))

    # Explicit dates don't depend on the weekday, so they were added once per
    # collection day.
    return list(dict.fromkeys(future_dates))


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

    try:
        base_url = _build_url(provider)
        postal_code = format_postal_code(postal_code)
        suffix = (suffix or "").strip()

        params_list = _build_query_params(postal_code, str(house_number), suffix)

        waste_data_raw_temp = _fetch_waste_data_raw_temp(
            session,
            base_url,
            params_list,
            timeout=timeout,
            verify=verify,
        )

        embedded = (waste_data_raw_temp.get("_embedded") or {}).get("afvalwijzer") or []
        if not embedded:
            _LOGGER.error("No Waste data found!")
            return []

        waste_data_raw = _parse_waste_data_raw(embedded, postal_code)
        return waste_data_raw

    except requests.exceptions.RequestException as err:
        detail = describe_request_error(err)
        _LOGGER.error("AMSTERDAM request error (%s)", detail)
        raise ValueError(f"AMSTERDAM request failed ({detail})") from err
    except (KeyError, TypeError, ValueError) as err:
        _LOGGER.error("AMSTERDAM: Invalid and/or no data received")
        raise ValueError("Invalid and/or no data received from AMSTERDAM") from err
