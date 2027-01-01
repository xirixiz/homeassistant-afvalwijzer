"""Afvalwijzer afvalinfolijn.

API of the GSD apps Afvalinfolijn, Afvalinfolijn Texel and Afvalinzicht
(Oosterhout). The municipality follows from the address.

1. ``cmd_login`` returns the address ids (``adm_id``, ``adr_id``).
2. ``cmd_afvalstromen`` returns the waste streams (id and name).
3. ``cmd_inzameldagen`` returns the pickups (stream id and date).
"""

from __future__ import annotations

from datetime import date
import json
import logging
import re
from typing import Any

import requests

from ..common.main_functions import (
    describe_request_error,
    format_postal_code,
    waste_type_rename,
)
from ..const.const import SENSOR_COLLECTORS_AFVALINFOLIJN

_LOGGER = logging.getLogger(__name__)

_DEFAULT_TIMEOUT: tuple[float, float] = (5.0, 30.0)

# Command numbers, as sent by the app.
_CMD_LOGIN = 1
_CMD_AFVALSTROMEN = 3
_CMD_INZAMELDAGEN = 4

_RESPONSE_OK = "00"

_NOT_ALPHANUMERIC = re.compile(r"[^0-9A-Za-z]")


class _AddressNotFoundError(ValueError):
    """The API doesn't know the address."""


def _build_url(provider: str) -> str:
    """Return the API URL of the provider."""
    url = SENSOR_COLLECTORS_AFVALINFOLIJN.get(provider)
    if not url:
        raise ValueError(f"Invalid provider: {provider}, please verify")
    return url.rstrip("/")


def _transmit(
    session: requests.Session,
    url: str,
    cmd: int,
    info: dict[str, Any],
    *,
    timeout: tuple[float, float],
    verify: bool,
) -> dict[str, Any]:
    """Send a command and return the answer."""
    body = json.dumps({"Request": {"cmd": cmd, "info": info}})
    response = session.post(
        url,
        data=body.encode("utf-8"),
        headers={
            # the app sends the JSON body as a form
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            "Accept": "application/json",
        },
        timeout=timeout,
        verify=verify,
    )
    response.raise_for_status()

    payload = response.json()
    if not isinstance(payload, dict):
        raise TypeError("AFVALINFOLIJN: the answer is not an object")
    code = (payload.get("response") or {}).get("ResponseCode")
    if code != _RESPONSE_OK:
        raise ValueError(f"AFVALINFOLIJN: command {cmd} answered with code {code}")
    return payload


def _normalize_suffix(suffix: str) -> str:
    return _NOT_ALPHANUMERIC.sub("", suffix or "").upper()


def _select_address(
    addresses: list[dict[str, Any]], suffix: str
) -> dict[str, Any] | None:
    """Return the address with the given suffix.

    Without a suffix, or with only one address, the first one is used.
    """
    wanted = _normalize_suffix(suffix)
    for address in addresses:
        found = f"{address.get('adr_huisletter') or ''}{address.get('adr_toevoeging') or ''}"
        if _normalize_suffix(found) == wanted:
            return address
    if addresses and (not wanted or len(addresses) == 1):
        return addresses[0]
    return None


def _log_in(
    session: requests.Session,
    url: str,
    postal_code: str,
    house_number: str,
    suffix: str,
    *,
    timeout: tuple[float, float],
    verify: bool,
) -> dict[str, Any]:
    """Return the ids of the municipality and the address."""
    # House number and suffix go in one field: "2 M".
    payload = _transmit(
        session,
        url,
        _CMD_LOGIN,
        {
            "adr_postcode": postal_code,
            "adr_huisnr": f"{house_number} {suffix}".strip(),
        },
        timeout=timeout,
        verify=verify,
    )
    address = _select_address(payload.get("adressen") or [], suffix)
    if address is None:
        raise _AddressNotFoundError("AFVALINFOLIJN: address not found")
    return {"adm_id": address["adm_id"], "adr_id": address["adr_id"]}


def _fetch_waste_data_raw_temp(
    session: requests.Session,
    url: str,
    ids: dict[str, Any],
    *,
    timeout: tuple[float, float],
    verify: bool,
) -> dict[str, list[dict[str, Any]]]:
    """Return the waste streams and the pickups of the address."""
    options = {"timeout": timeout, "verify": verify}
    streams = _transmit(session, url, _CMD_AFVALSTROMEN, ids, **options)
    pickups = _transmit(session, url, _CMD_INZAMELDAGEN, ids, **options)
    return {
        "afvalstromen": streams.get("afvalstromen") or [],
        "inzameldagen": pickups.get("inzameldagen") or [],
    }


def _parse_waste_data_raw(
    waste_data_raw_temp: dict[str, list[dict[str, Any]]], postal_code: str = ""
) -> list[dict[str, str]]:
    """Return the pickups, sorted and without duplicates."""
    names = {
        stream["fra_id"]: (stream.get("fra_name") or "").strip()
        for stream in waste_data_raw_temp["afvalstromen"]
        if stream.get("fra_id") is not None
    }

    pickups: set[tuple[str, str]] = set()
    for pickup in waste_data_raw_temp["inzameldagen"]:
        if pickup.get("fra_id") is None:
            continue
        name = names.get(pickup["fra_id"])
        pickup_date = pickup.get("rtd_datum")
        if not name or not pickup_date:
            continue
        day = date.fromisoformat(pickup_date[:10]).isoformat()
        waste_type = waste_type_rename(name, postal_code)
        if waste_type:
            pickups.add((day, waste_type))

    return [{"type": waste_type, "date": day} for day, waste_type in sorted(pickups)]


def get_waste_data_raw(
    provider: str,
    postal_code: str,
    house_number: str,
    suffix: str = "",
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = _DEFAULT_TIMEOUT,
    verify: bool = True,
) -> list[dict[str, str]]:
    """Return waste_data_raw."""
    session = session or requests.Session()
    url = _build_url(provider)
    postal_code = format_postal_code(postal_code)

    try:
        ids = _log_in(
            session,
            url,
            postal_code,
            str(house_number).strip(),
            (suffix or "").strip().upper(),
            timeout=timeout,
            verify=verify,
        )
        waste_data_raw_temp = _fetch_waste_data_raw_temp(
            session, url, ids, timeout=timeout, verify=verify
        )
        return _parse_waste_data_raw(waste_data_raw_temp, postal_code)

    except requests.exceptions.RequestException as err:
        detail = describe_request_error(err)
        _LOGGER.error("AFVALINFOLIJN request error (%s)", detail)
        raise ValueError(f"AFVALINFOLIJN request failed ({detail})") from err
    except _AddressNotFoundError:
        _LOGGER.error(
            "AFVALINFOLIJN: address not found, check the postal code, house number "
            "and suffix"
        )
        raise
    except (KeyError, TypeError, ValueError) as err:
        _LOGGER.error("AFVALINFOLIJN: Invalid and/or no data received")
        raise ValueError("Invalid and/or no data received from AFVALINFOLIJN") from err
