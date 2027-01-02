"""Diftar collections (how often restafval was emptied) from mijnafvalwijzer.nl.

Municipalities with diftar charge per collection. The app API doesn't hold these
collections, so this logs in on the website, like a resident does.
"""

from __future__ import annotations

from datetime import date, datetime
import logging
from typing import Any
from urllib.parse import quote

import requests

from ..common.main_functions import format_postal_code, waste_type_rename

_LOGGER = logging.getLogger(__name__)

_DEFAULT_TIMEOUT: tuple[float, float] = (5.0, 20.0)
_BASE_URL = "https://www.mijnafvalwijzer.nl"
_AJAX_HEADERS = {"X-Requested-With": "XMLHttpRequest"}


class DiftarLoginError(Exception):
    """The website didn't accept the diftar code."""


class DiftarNotAvailableError(Exception):
    """The website has no diftar page for the address."""


def _build_url(postal_code: str, house_number: str, suffix: str) -> str:
    parts = [format_postal_code(postal_code), str(house_number).strip()]
    if suffix := (suffix or "").strip():
        parts.append(suffix)
    path = "/".join(quote(part, safe="") for part in parts)
    return f"{_BASE_URL}/nl/{path}/diftar"


def _is_ok(answer: Any) -> bool:
    # "message" holds an error text even in a successful answer, so ignore it.
    return isinstance(answer, dict) and answer.get("response") == "OK"


def _parse_transactions(rows: Any, year: int) -> dict[str, Any]:
    """Count the restafval collections in the year and find the last one.

    A row that can't be read raises ValueError: skipping it would give a count that
    is too low, without anyone noticing.
    """
    collections: list[tuple[datetime, Any]] = []
    for row in rows or []:
        try:
            waste_type = waste_type_rename(
                row.get("wastetype_icon") or row.get("waste_type") or ""
            )
            emptied = datetime.strptime(row["emptying_date"], "%d-%m-%Y")
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise ValueError("Diftar collection in an unknown format") from err

        if waste_type != "restafval":
            _LOGGER.debug("Diftar: not counting waste type %s", waste_type)
            continue
        if emptied.year == year:
            collections.append((emptied, row.get("volume")))

    last = max(collections, key=lambda item: item[0], default=None)
    return {
        "year": year,
        "count": len(collections),
        "last_collection_date": last[0].strftime("%Y-%m-%d") if last else None,
        "last_collection_volume": last[1] if last else None,
    }


def get_diftar_data(
    postal_code: str,
    house_number: str,
    suffix: str,
    diftar_code: str,
    today: date,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = _DEFAULT_TIMEOUT,
    verify: bool = True,
) -> dict[str, Any]:
    """Return the restafval collections of this year.

    Raises DiftarNotAvailableError when the address has no diftar page,
    DiftarLoginError when the code is not accepted, ValueError for an answer that
    can't be read and a requests exception when a request fails.
    """
    session = session or requests.Session()

    # The address page ties the session cookie to the address the code belongs to.
    url = _build_url(postal_code, house_number, suffix)
    response = session.get(url, timeout=timeout, verify=verify)
    response.raise_for_status()
    # Without a diftar page for the address, the website redirects to its home page
    if not response.url.rstrip("/").endswith("/diftar"):
        raise DiftarNotAvailableError

    response = session.post(
        f"{_BASE_URL}/site/diftarlogin",
        data={"access_code": diftar_code},
        headers=_AJAX_HEADERS,
        timeout=timeout,
        verify=verify,
    )
    response.raise_for_status()
    if not _is_ok(response.json()):
        raise DiftarLoginError

    response = session.post(
        f"{_BASE_URL}/site/diftargettransactions",
        data={
            "startDate": f"01-01-{today.year}",
            "endDate": today.strftime("%d-%m-%Y"),
        },
        headers=_AJAX_HEADERS,
        timeout=timeout,
        verify=verify,
    )
    response.raise_for_status()
    answer = response.json()
    if not _is_ok(answer):
        raise ValueError("No diftar collections received")

    return _parse_transactions(answer.get("data"), today.year)
