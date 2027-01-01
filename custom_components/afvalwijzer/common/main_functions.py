"""Common helper functions for the Afvalwijzer integration.

This module provides small, reusable helpers for normalizing user input (postal
codes) and mapping provider-specific waste type labels to standardized keys.
"""

from __future__ import annotations

from datetime import datetime
from html import unescape
import logging
import re
from urllib.parse import parse_qs, urlsplit

from .postal_code_mappings import get_postal_code_override

_LOGGER = logging.getLogger(__name__)

# Precompile the postal code pattern for better performance.
POSTAL_CODE_PATTERN = re.compile(r"(\d{4})\s*([A-Za-z]{2})")

WASTE_TYPE_MAPPING: dict[str, str] = {
    "best": "best-tas",
    "best_bag": "best-tas",
    "bestafr": "best-tas",
    "bio-afval": "gft",
    "biobak": "gft",
    "biobak op afroep": "gft",
    "branches": "snoeiafval",
    "bulklitter": "grofvuil",
    "bulkygardenwaste": "tuinafval",
    "bulkyrestwaste": "pmd-restafval",
    "chemisch afval": "kca",
    "chemokar": "kca",
    "christmas_trees": "kerstbomen",
    "container restafval": "restafval",
    "dhm": "papier-pmd",
    "droco": "papier",
    "déchets ménagers résiduels": "restafval",
    "déchets organiques": "gft",
    "déchets résiduels": "restafval",
    "etensresten": "gft",
    "etensresten, groente, fruit en tuinafval": "gft",
    "fijn huishoudelijk restafval": "restafval",
    "ga": "grofvuil",
    "gemengde plastics": "plastic",
    "gfe+t (etensresten + klein tuinafval)": "gft",
    "gft": "gft",
    "gft & etensresten": "gft",
    "gft afval": "gft",
    "gft en etensresten": "gft",
    "gft groente fruit en tuinafval": "gft",
    "gft groente- fruit en tuinafval": "gft",
    "gft ophaal": "gft",
    "gft verzamelcontainer": "gft",
    "gft+e": "gft",
    "gft+e afval": "gft",
    "gft-afval": "gft",
    "gft-o": "gft",
    "gfte": "gft",
    "gfte afval": "gft",
    "gkbp": "pmd",
    "glass": "glas",
    "green": "gft",
    "greenbasket": "gft",
    "greengrey": "rest-gft",
    "grey": "restafval",
    "grijze container": "restafval",
    "grijze container / sortibak": "restafval",
    "groene container": "gft",
    "groene container / biobak": "gft",
    "groente": "gft",
    "groente, fruit en tuinafval": "gft",
    "groente, fruit en tuinafval + etensresten": "gft",
    "groente, fruit en tuinafval en etensresten": "gft",
    "groente, fruit en tuinafval en etensresten.": "gft",
    "groente, fruit- en tuinafval": "gft",
    "groente,- fruit,- tuinafval en etensresten": "gft",
    "groente-, fruit en tuinafval": "gft",
    "groente-, fruit- en tuinafval": "gft",
    "groente-, fruit- en tuinafval  en etensresten (gft+e)": "gft",
    "groente-, fruit- en tuinafval (gft)": "gft",
    "groente-, fruit- en tuinafval + etensresten": "gft",
    "groenten, fruit, tuin en etensresten": "gft",
    "grof": "grofvuil",
    "grof tuinafval": "snoeiafval",
    "grofvuil": "grofvuil",
    "grofvuil en elektrische apparaten": "grofvuil",
    "grofvuil ophaal": "grofvuil",
    "grondstoffen inleverpunt (grip)": "grip",
    "groot huisvuil": "grofvuil",
    "huisvuil": "restafval",
    "huisvuil (hv)": "restafval",
    "inzameling gft en etensresten": "gft",
    "inzameling gft+e": "gft",
    "inzameling papier en karton": "papier",
    "inzameling plastic, blik en drankenkartons": "pmd",
    "inzameling pmd": "pmd",
    "inzameling pmd.": "pmd",
    "kca klein chemisch afval": "kca",
    "kcalocatie": "kca-locatie",
    "kerst": "kerstbomen",
    "kerstb": "kerstbomen",
    "kerstbo": "kerstbomen",
    "kerstbomen zelf wegbrengen": "kerstbomen",
    "kerstboom": "kerstbomen",
    "kst": "kerstbomen",
    "luiers": "luiers",
    "md": "pmd",
    "mobiletransferpoint": "grip",
    "omb": "restafval",
    "opk": "papier",
    "opk afval": "papier",
    "ordures ménagères": "restafval",
    "oud papier": "papier",
    "oud papier & karton": "papier",
    "oud papier brengcontainer cgk de westereen": "papier",
    "oud papier brengcontainer eanjum halleluja": "papier",
    "oud papier brengcontainer obs dr. j. botkeskoalle damwâld": "papier",
    "oud papier en karton": "papier",
    "oud papier huis aan huis inzameling hervormde gemeente dantumawoude": "papier",
    "oud papier huis aan huis inzameling kv hallum": "papier",
    "oud papier huis aan huis inzameling pkn de westereen": "papier",
    "oud papier huis aan huis inzameling pkn jeugdwerk damwâld": "papier",
    "packages": "pmd",
    "packagesbag": "pmd",
    "pap": "papier",
    "paper": "papier",
    "papier": "papier",
    "papier (avond)": "papier",
    "papier (overdag)": "papier",
    "papier door remondis": "papier",
    "papier en karton": "papier",
    "papier en karton (avond inzameling)": "papier",
    "papier en karton (inzameling overdag)": "papier",
    "papier en karton eemnes": "papier",
    "papier ophaal": "papier",
    "papier-karton": "papier",
    "papier-o": "papier",
    "papiercont": "papier",
    "papierinzameling": "papier",
    "pbd": "pmd",
    "pbd / pmd (zakken)": "pmd",
    "pbd afval": "pmd",
    "pbd/papier": "papier-pmd",
    "pbp": "pmd",
    "pd": "pmd",
    "pdb": "pmd",
    "pk": "papier",
    "plastic": "plastic",
    "plastic en blik/ drankkartons": "pmd",
    "plastic en metalen verpakkingen en drinkpakken": "pmd",
    "plastic verpakkingen, blik en drinkpakken": "pmd",
    "plastic verpakkingen, metaal en drankenkartons (pmd)": "pmd",
    "plastic verpakkingen, metalen verpakkingen en drinkpakken": "pmd",
    "plastic+": "plastic",
    "plastic, blik & drankkartons": "pmd",
    "plastic, blik & drinkpakken": "pmd",
    "plastic, blik & drinkpakken arnhem": "pmd",
    "plastic, blik & drinkpakken eemnes": "pmd",
    "plastic, blik & drinkpakken overbetuwe": "pmd",
    "plastic, blik, drinkpakken & papier (duobak)": "pmd",
    "plastic, blik en drankenkartons": "pmd",
    "plastic, blik en drankkartons": "pmd",
    "plastic, blik en drinkpakken": "pmd",
    "plastic, metaal en drankenkartons": "pmd",
    "plastic, metaal en drankkartons": "pmd",
    "plastic, metaal en drinkpakken": "pmd",
    "plastic, metalen en drankkartons (pmd)": "pmd",
    "plastic, metalen verpakkingen en drankkartons": "pmd",
    "plastic, metalen verpakkingen en drinkpakken": "pmd",
    "pmd afval": "pmd",
    "pmd in zakken": "pmd",
    "pmd plastic, blik en drankkartons": "pmd",
    "pmd plastic, metalen en drankkartons": "pmd",
    "pmd+": "pmd",
    "pmd+ ophaal": "pmd",
    "pmd-o": "pmd",
    "pmd-zak": "pmd",
    "pmd (zakken)": "pmd",
    "pmdrest": "pmd-restafval",
    "pruning": "snoeiafval",
    "pruning_waste": "snoeiafval",
    "remainder": "restwagen",
    "residual": "restafval",
    "residual_waste": "restafval",
    "rest": "restafval",
    "rest afval": "restafval",
    "rest+pmd": "pmd-restafval",
    "rest-o": "restafval",
    "rest+pmd: samen in een kliko": "pmd-restafval",
    "restafval in zak": "restafvalzakken",
    "restafval- mini containers": "restafval",
    "restafvalzakken": "restafvalzakken",
    "restgft": "rest-gft",
    "rolcontainer gft en etensresten": "gft",
    "rolcontainer restafval": "restafval",
    "roze zak": "zachte-plastics",
    "rst": "restafval",
    "sloop": "grofvuil",
    "snoeihout": "snoeiafval",
    "sortibak": "sorti",
    "takken": "snoeiafval",
    "takken en snoeiafval": "snoeiafval",
    "takken en snoeiafval ophaal": "snoeiafval",
    "tariefzak restafval": "restafvalzakken",
    "textile": "textiel",
    "tree": "kerstbomen",
    "verpakking van plastic, blik en drinkpakken": "pmd",
    "zachte plastics": "zachte-plastics",
    "zak_blauw": "restafval",
    "zwakra": "pmd",
}


_ANCHOR_PATTERN = re.compile(
    r"<a\s[^>]*?href\s*=\s*(?:\"([^\"]*)\"|'([^']*)')[^>]*>(.*?)</a\s*>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_PATTERN = re.compile(r"<[^>]*>")
_SAFE_LINK_PATTERN = re.compile(r"(?:https?://|mailto:|tel:)", re.IGNORECASE)


def _unwrap_safelink(url: str) -> str:
    """Return the real URL of an Outlook SafeLinks wrapper, else the URL itself.

    Municipalities paste mails into their messages, which leaves long tracking
    links (with the sender's details) around the address the reader wants.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.endswith(".safelinks.protection.outlook.com"):
        target = parse_qs(parts.query).get("url", [""])[0]
        if _SAFE_LINK_PATTERN.match(target):
            return target
    return url


def _strip_html(fragment: str) -> str:
    return unescape(_TAG_PATTERN.sub("", fragment))


def html_to_text_with_links(html: str) -> tuple[str, list[dict[str, str]]]:
    """Strip HTML to text, keeping links.

    Links become Markdown (``[text](url)``): clickable in Home Assistant
    Markdown cards and persistent notifications, and still readable as plain text.
    Returns the text and the links as ``{"text", "url"}`` dicts, for use in
    automations (e.g. the click action of a mobile notification). Only http(s),
    mailto and tel links are kept; any other link is reduced to its text.
    """
    parts: list[str] = []
    links: list[dict[str, str]] = []
    position = 0

    for match in _ANCHOR_PATTERN.finditer(html):
        parts.append(_strip_html(html[position : match.start()]))
        position = match.end()

        url = _unwrap_safelink(
            unescape((match.group(1) or match.group(2) or "").strip())
        )
        text = " ".join(_strip_html(match.group(3)).split())

        if not _SAFE_LINK_PATTERN.match(url):
            parts.append(text)
        elif not text or text == url:
            parts.append(url)
            links.append({"text": url, "url": url})
        else:
            markdown_url = url.replace("(", "%28").replace(")", "%29")
            parts.append(f"[{text}]({markdown_url})")
            links.append({"text": text, "url": url})

    parts.append(_strip_html(html[position:]))
    return "".join(parts), links


def describe_request_error(err: BaseException) -> str:
    """Describe a request error by its type and HTTP status, without its message.

    The message of a requests exception includes the request URL, and for most
    collectors that URL holds the postal code and house number. It would end up in
    the log, and in the logs people paste into issues. The type and the status are
    what helps to find the cause.
    """
    status = getattr(getattr(err, "response", None), "status_code", None)
    name = type(err).__name__
    return f"{name} {status}" if status else name


def format_postal_code(postal_code: str) -> str:
    """Format a Dutch postal code as `1234AB`.

    Args:
        postal_code: Input postal code, optionally containing spaces and lowercase letters.

    Returns:
        The formatted postal code (e.g. `1234AB`). If the input does not match the expected
        Dutch format, return the original value unchanged.

    """
    match = POSTAL_CODE_PATTERN.search(postal_code)
    if not match:
        return postal_code
    return f"{match.group(1)}{match.group(2).upper()}"


def waste_type_rename(item_name: str, postal_code: str | None = None) -> str:
    """Normalize a provider waste type label to a standardized key.

    When *postal_code* is supplied, postal-code-specific overrides (defined in
    ``postal_code_mappings.py``) are checked **first**. If a match is found the
    override wins; otherwise the global ``WASTE_TYPE_MAPPING`` is consulted.

    Args:
        item_name: Raw waste type label as provided by a collector/provider.
        postal_code: Optional full postal code (e.g. ``"7941AB"``). Only the
            first four digits are used for the override lookup.

    Returns:
        A standardized waste type key (lowercase). If no mapping exists, return
        the cleaned input.

    """
    cleaned_item_name = item_name.strip().lower()

    # Check postal-code-specific overrides first.
    if postal_code:
        match = POSTAL_CODE_PATTERN.search(postal_code)
        if match:
            postal_code_digits = int(match.group(1))
            override = get_postal_code_override(postal_code_digits, cleaned_item_name)
            if override is not None:
                return override

    waste_type = WASTE_TYPE_MAPPING.get(cleaned_item_name, cleaned_item_name)

    if waste_type not in WASTE_TYPE_MAPPING.values():
        _LOGGER.debug("Unmapped waste type encountered: '%s'", cleaned_item_name)

    return waste_type


def parse_ical_waste_data(
    ical_text: str, postal_code: str = ""
) -> list[dict[str, str]]:
    """Parse VEVENT blocks from raw iCal text into a list of waste data dicts.

    Each returned dict contains ``"date"`` (``"YYYY-MM-DD"``) and ``"type"``
    (a normalised waste type key via :func:`waste_type_rename`).

    Args:
        ical_text: Raw iCal content as a string.
        postal_code: Optional postal code forwarded to :func:`waste_type_rename`
            for postal-code-specific overrides.

    Returns:
        A list of ``{"date": ..., "type": ...}`` dicts for complete events.

    """
    if not ical_text:
        return []

    waste_data: list[dict[str, str]] = []
    event: dict[str, str] = {}

    for line in ical_text.splitlines():
        if ":" not in line:
            continue

        key, value = line.split(":", 1)
        field = key.split(";")[0].strip()
        value = value.strip()

        if field == "BEGIN" and value == "VEVENT":
            event = {}
        elif field == "SUMMARY":
            event["type"] = waste_type_rename(value.lower(), postal_code)
        elif field == "DTSTART":
            try:
                if len(value) < 8 or not value[:8].isdigit():
                    raise ValueError(value)
                # A date that doesn't exist (month 13, day 00) would fail the whole
                # refresh later on, so it is refused here, like any unsupported format.
                event["date"] = datetime.strptime(value[:8], "%Y%m%d").strftime(
                    "%Y-%m-%d"
                )
            except ValueError:
                _LOGGER.warning("Unsupported waste_date format: %s", value)
        elif field == "END" and value == "VEVENT":
            if "date" in event and event.get("type"):
                waste_data.append(event)
            else:
                _LOGGER.warning("Incomplete iCal event data encountered: %s", event)
            event = {}

    return waste_data
