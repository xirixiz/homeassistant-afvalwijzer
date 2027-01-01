"""Tests for the iCalendar collector."""

import pytest
import requests

from custom_components.afvalwijzer.collector import icalendar

from .fakes import FakeResponse, FakeSession

ICAL = (
    "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Papierinzameling\r\n"
    "DTSTART;VALUE=DATE:20261113\r\nEND:VEVENT\r\nEND:VCALENDAR"
)


def _run(session, provider="borsele", suffix=""):
    return icalendar.get_waste_data_raw(
        provider, "1234AB", "5", suffix, session=session, timeout=(1, 1)
    )


def test_build_url_fills_in_year_address_and_suffix():
    """Each provider has its own URL pattern."""
    assert (
        icalendar._build_url("borsele", 2026, "1234AB", "5", "A")
        == "https://afvalkalender.borsele.nl/afval/afvalkalender/2026/1234AB-5A.ics"
    )
    assert (
        icalendar._build_url("edam-volendam", 2026, "1234AB", "5", "")
        == "https://www.edam-volendam.nl/trash-calendar/download/1234AB/5/?year=2026"
    )


def test_build_url_refuses_an_unknown_provider():
    """Only listed providers have a URL."""
    with pytest.raises(ValueError, match="Invalid provider"):
        icalendar._build_url("nonexistent", 2026, "1234AB", "5", "")


@pytest.mark.freeze_time("2026-11-05 12:00:00")
def test_flow_downloads_the_calendar_of_this_and_next_year():
    """Both calendars are requested, and an event in both is listed once."""
    session = FakeSession(FakeResponse(text=ICAL))

    result = _run(session, suffix="B")

    assert result == [{"type": "papier", "date": "2026-11-13"}]
    assert session.urls() == [
        f"https://afvalkalender.borsele.nl/afval/afvalkalender/{year}/1234AB-5B.ics"
        for year in (2026, 2027)
    ]


@pytest.mark.freeze_time("2026-12-28 12:00:00")
def test_flow_includes_the_pickups_of_next_january():
    """Late December also lists the pickups from next year's calendar."""
    session = FakeSession(
        FakeResponse(text=ICAL),
        FakeResponse(text=ICAL.replace("20261113", "20270108")),
    )

    assert _run(session) == [
        {"type": "papier", "date": "2026-11-13"},
        {"type": "papier", "date": "2027-01-08"},
    ]


@pytest.mark.parametrize(
    "next_year",
    [
        FakeResponse(status_code=404),
        FakeResponse(text=""),
        requests.exceptions.ConnectionError(),
    ],
)
def test_flow_keeps_this_year_when_next_year_is_unavailable(next_year):
    """Next year's calendar may not be published yet."""
    session = FakeSession(FakeResponse(text=ICAL), next_year)

    assert _run(session) == [{"type": "papier", "date": "2026-11-13"}]


def test_flow_with_an_empty_calendar_gives_no_pickups(caplog):
    """An empty body is logged and returns an empty list."""
    assert _run(FakeSession(FakeResponse(text=""))) == []
    assert "No waste data found" in caplog.text


def test_flow_turns_an_http_error_into_a_value_error():
    """The error describes the failure, not the address."""
    session = FakeSession(FakeResponse(status_code=404))

    with pytest.raises(ValueError, match=r"request failed \(HTTPError 404\)") as raised:
        _run(session)
    assert "1234AB" not in str(raised.value)


def test_flow_with_an_unreadable_calendar_is_a_value_error(monkeypatch):
    """A calendar the parser rejects is reported as invalid data."""

    def _broken(*_args, **_kwargs):
        raise ValueError("bad date")

    monkeypatch.setattr(icalendar, "parse_ical_waste_data", _broken)

    with pytest.raises(ValueError, match="Invalid and/or no data received"):
        _run(FakeSession(FakeResponse(text=ICAL)))
