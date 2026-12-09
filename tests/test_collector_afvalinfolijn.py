"""Tests for the Afvalinfolijn collector."""

import json

import pytest
import requests

from custom_components.afvalwijzer.collector import afvalinfolijn
from tests.fakes import FakeResponse, FakeSession

URL = "https://api.afvalinfolijn.nl"
OK = {"ResponseCode": "00", "ResponseMessage": "OK"}


def _address(adr_id, letter="", addition=""):
    return {
        "adm_id": 57,
        "adr_id": adr_id,
        "adr_huisletter": letter,
        "adr_toevoeging": addition,
    }


LOGIN = {"response": OK, "adressen": [_address(1)]}
STREAMS = {
    "response": OK,
    "afvalstromen": [
        {"fra_id": 11, "fra_name": "Fijn huishoudelijk restafval"},
        {"fra_id": 12, "fra_name": "Groente, fruit en tuinafval"},
        {"fra_id": 13, "fra_name": "Plastic, Blik en Drankenkartons"},
        {"fra_id": 14, "fra_name": "Papier"},
    ],
}
PICKUPS = {
    "response": OK,
    "inzameldagen": [
        {"fra_id": 14, "rtd_datum": "2027-01-05T00:00:00"},
        {"fra_id": 13, "rtd_datum": "2026-12-11T00:00:00"},
        {"fra_id": 12, "rtd_datum": "2026-12-19T00:00:00"},
        {"fra_id": 11, "rtd_datum": "2026-12-29T00:00:00"},
    ],
}


def _session(login=LOGIN, streams=STREAMS, pickups=PICKUPS):
    return FakeSession(
        FakeResponse(login), FakeResponse(streams), FakeResponse(pickups)
    )


def _get(session, suffix=""):
    return afvalinfolijn.get_waste_data_raw(
        "afvalinzicht", "4902 aa", 5, suffix, session=session
    )


def _sent(session):
    return [json.loads(kwargs["data"])["Request"] for _, _, kwargs in session.calls]


def test_build_url_removes_the_trailing_slash(monkeypatch):
    """The provider's URL is used without a trailing slash."""
    monkeypatch.setitem(
        afvalinfolijn.SENSOR_COLLECTORS_AFVALINFOLIJN, "test", "https://x.nl/"
    )
    assert afvalinfolijn._build_url("test") == "https://x.nl"


@pytest.mark.parametrize("provider", ["afvalinfolijn", "afvalinzicht"])
def test_build_url_is_the_same_api_for_every_provider(provider):
    """The apps share one API; the municipality follows from the address."""
    assert afvalinfolijn._build_url(provider) == URL


def test_build_url_rejects_an_unknown_provider():
    """Only the Afvalinfolijn providers are accepted."""
    with pytest.raises(ValueError, match="Invalid provider"):
        afvalinfolijn._build_url("rova")


def test_address_is_requested_with_the_suffix_in_the_house_number():
    """The address goes in a JSON body, sent as a form like the app does."""
    session = _session()

    _get(session, suffix=" m ")

    method, url, kwargs = session.calls[0]
    assert (method, url) == ("POST", URL)
    assert kwargs["headers"]["Content-Type"].startswith(
        "application/x-www-form-urlencoded"
    )
    assert _sent(session)[0] == {
        "cmd": 1,
        "info": {"adr_postcode": "4902AA", "adr_huisnr": "5 M"},
    }


def test_streams_and_pickups_are_requested_for_the_address():
    """The ids of the address are sent with both requests."""
    session = _session()

    _get(session)

    ids = {"adm_id": 57, "adr_id": 1}
    assert _sent(session)[1:] == [
        {"cmd": 3, "info": ids},
        {"cmd": 4, "info": ids},
    ]


@pytest.mark.parametrize(
    ("addresses", "suffix", "adr_id"),
    [
        ([_address(1), _address(2, "A")], "", 1),
        ([_address(1), _address(2, "A")], "a", 2),
        ([_address(1), _address(2, "", "BIS")], "-bis", 2),
        ([_address(1, "B")], "A", 1),
    ],
)
def test_address_with_the_suffix_is_used(addresses, suffix, adr_id):
    """The suffix is compared to the letter and addition, without case."""
    session = _session(login={"response": OK, "adressen": addresses})

    _get(session, suffix=suffix)

    assert _sent(session)[1]["info"]["adr_id"] == adr_id


def test_waste_data_is_mapped_and_sorted():
    """The stream names are mapped and the pickups sorted by date."""
    waste_data_raw_temp = {
        "afvalstromen": STREAMS["afvalstromen"],
        "inzameldagen": PICKUPS["inzameldagen"],
    }

    assert afvalinfolijn._parse_waste_data_raw(waste_data_raw_temp) == [
        {"type": "pmd", "date": "2026-12-11"},
        {"type": "gft", "date": "2026-12-19"},
        {"type": "restafval", "date": "2026-12-29"},
        {"type": "papier", "date": "2027-01-05"},
    ]


def test_parse_skips_entries_of_the_wrong_shape():
    """No stream id, an unknown stream, a stream without a name, or no date."""
    waste_data_raw_temp = {
        "afvalstromen": [
            {"fra_name": "GFT"},
            {"fra_id": 1, "fra_name": "Papier"},
            {"fra_id": 2},
        ],
        "inzameldagen": [
            {"rtd_datum": "2027-01-05T00:00:00"},
            {"fra_id": 9, "rtd_datum": "2027-01-05T00:00:00"},
            {"fra_id": 2, "rtd_datum": "2027-01-05T00:00:00"},
            {"fra_id": 1, "rtd_datum": None},
            {"fra_id": 1, "rtd_datum": "2027-01-06T00:00:00"},
            {"fra_id": 1, "rtd_datum": "2027-01-06T00:00:00"},
        ],
    }

    assert afvalinfolijn._parse_waste_data_raw(waste_data_raw_temp) == [
        {"type": "papier", "date": "2027-01-06"}
    ]


def test_parse_rejects_a_date_in_another_format():
    """A date we can't read fails the refresh."""
    waste_data_raw_temp = {
        "afvalstromen": [{"fra_id": 1, "fra_name": "Papier"}],
        "inzameldagen": [{"fra_id": 1, "rtd_datum": "05-01-2027"}],
    }

    with pytest.raises(ValueError):
        afvalinfolijn._parse_waste_data_raw(waste_data_raw_temp)


def test_get_waste_data_raw_returns_the_schedule():
    """The full flow."""
    session = _session()

    assert _get(session) == [
        {"type": "pmd", "date": "2026-12-11"},
        {"type": "gft", "date": "2026-12-19"},
        {"type": "restafval", "date": "2026-12-29"},
        {"type": "papier", "date": "2027-01-05"},
    ]
    assert [request["cmd"] for request in _sent(session)] == [1, 3, 4]


@pytest.mark.parametrize(
    "pickups", [{"response": OK, "inzameldagen": []}, {"response": OK}]
)
def test_get_waste_data_raw_without_pickups_returns_nothing(pickups):
    """An address without pickups has an empty schedule, not an error."""
    assert _get(_session(pickups=pickups)) == []


@pytest.mark.parametrize("addresses", [[], None, [_address(1, "A"), _address(2, "B")]])
def test_get_waste_data_raw_with_an_unknown_address_raises(addresses, caplog):
    """No address, or none with the suffix, is raised without the address."""
    session = _session(login={"response": OK, "adressen": addresses})

    with pytest.raises(ValueError, match="address not found"):
        _get(session, suffix="C")
    assert "check the postal code" in caplog.text
    assert "4902" not in caplog.text
    assert len(session.calls) == 1


def test_get_waste_data_raw_wraps_request_errors():
    """HTTP and network errors are raised as ValueError for the coordinator."""
    with pytest.raises(ValueError):
        _get(FakeSession(FakeResponse({}, status_code=503)))
    with pytest.raises(ValueError):
        _get(FakeSession(requests.exceptions.ConnectionError("down")))


def test_get_waste_data_raw_wraps_a_body_that_is_not_json(caplog):
    """An HTML error page instead of JSON is raised as ValueError.

    With current requests a JSON decode error is a RequestException, so it is
    reported through the request error path.
    """
    with pytest.raises(ValueError):
        _get(FakeSession(FakeResponse(json_error=True)))
    assert "AFVALINFOLIJN request error" in caplog.text


@pytest.mark.parametrize(
    "streams",
    [{"response": {"ResponseCode": "99"}}, {"response": None}, []],
)
def test_get_waste_data_raw_wraps_invalid_data(streams, caplog):
    """An answer that isn't OK, or isn't an object, is raised as ValueError."""
    with pytest.raises(ValueError, match="Invalid and/or no data"):
        _get(_session(streams=streams))
    assert "AFVALINFOLIJN: Invalid and/or no data received" in caplog.text


def test_get_waste_data_raw_rejects_an_unknown_provider():
    """Only the Afvalinfolijn providers are accepted."""
    with pytest.raises(ValueError):
        afvalinfolijn.get_waste_data_raw(
            "rova", "4902AA", "5", "", session=FakeSession()
        )
