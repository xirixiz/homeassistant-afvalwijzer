"""Tests for the Afvalinfolijn collector (Afvalinfolijn and Afvalinzicht apps)."""

import json
import logging

import pytest
import requests

from custom_components.afvalwijzer.collector import afvalinfolijn
from tests.fakes import FakeResponse, FakeSession

URL = "https://api.afvalinfolijn.nl"
OK = {"ResponseCode": "00", "ResponseMessage": "OK"}

ADDRESS = {
    "adm_id": 57,
    "adm_name": "Gemeente Oosterhout",
    "adr_id": 1234567,
    "adr_straat": "Teststraat",
    "adr_huisnummer": "5",
    "adr_huisletter": "",
    "adr_toevoeging": "",
    "adr_aanduiding": "",
    "adr_postcode": "4902 AA",
    "adr_plaats": "Oosterhout",
}
LOGIN = {"response": OK, "adressen": [ADDRESS]}
STREAMS = {
    "response": OK,
    "afvalstromen": [
        {"fra_id": 72873, "fra_name": "Fijn huishoudelijk restafval"},
        {"fra_id": 72874, "fra_name": "Groente, fruit en tuinafval"},
        {"fra_id": 72875, "fra_name": "Plastic, Blik en Drankenkartons"},
        {"fra_id": 72876, "fra_name": "Papier"},
        {"fra_id": 72877, "fra_name": "Glas"},
    ],
}
PICKUPS = {
    "response": OK,
    "inzameldagen": [
        {"RouteId": 1, "ID": 1, "fra_id": 72875, "rtd_datum": "2026-12-11T00:00:00"},
        {"RouteId": 2, "ID": 2, "fra_id": 72874, "rtd_datum": "2026-12-19T00:00:00"},
        {"RouteId": 3, "ID": 3, "fra_id": 72873, "rtd_datum": "2026-12-29T00:00:00"},
        {"RouteId": 4, "ID": 4, "fra_id": 72876, "rtd_datum": "2027-01-05T00:00:00"},
        {"RouteId": 5, "ID": 5, "fra_id": 72874, "rtd_datum": "2027-01-02T00:00:00"},
    ],
}


def _session(login=LOGIN, streams=STREAMS, pickups=PICKUPS):
    return FakeSession(
        FakeResponse(login), FakeResponse(streams), FakeResponse(pickups)
    )


def _sent(call):
    """Return the transaction a request sent."""
    return json.loads(call[2]["data"].decode("utf-8"))


def _get(session, suffix="", **kwargs):
    return afvalinfolijn.get_waste_data_raw(
        "afvalinzicht", "4902 aa", " 5 ", suffix, session=session, **kwargs
    )


# --- building blocks ----------------------------------------------------------------


def test_build_url_removes_the_trailing_slash(monkeypatch):
    """The provider's URL is used without a trailing slash."""
    monkeypatch.setitem(
        afvalinfolijn.SENSOR_COLLECTORS_AFVALINFOLIJN, "test", "https://x.nl/"
    )
    assert afvalinfolijn._build_url("test") == "https://x.nl"


@pytest.mark.parametrize("provider", ["afvalinfolijn", "afvalinzicht"])
def test_every_app_uses_the_same_api(provider):
    """The apps share one API; the municipality follows from the address."""
    assert afvalinfolijn._build_url(provider) == URL


def test_build_url_rejects_an_unknown_provider():
    """Only the Afvalinfolijn providers are accepted."""
    with pytest.raises(ValueError, match="Invalid provider"):
        afvalinfolijn._build_url("rova")


def test_transmit_posts_the_transaction_like_the_app():
    """The command and the info go in a JSON body, labelled as a form."""
    session = FakeSession(FakeResponse(LOGIN))

    answer = afvalinfolijn._transmit(
        session, URL, 4, {"adm_id": 57, "adr_id": 1}, timeout=(1, 2), verify=True
    )

    method, url, kwargs = session.calls[0]
    assert (method, url) == ("POST", URL)
    assert _sent(session.calls[0]) == {
        "Request": {"cmd": 4, "info": {"adm_id": 57, "adr_id": 1}}
    }
    assert kwargs["headers"]["Content-Type"].startswith(
        "application/x-www-form-urlencoded"
    )
    assert (kwargs["timeout"], kwargs["verify"]) == ((1, 2), True)
    assert answer == LOGIN


@pytest.mark.parametrize(
    "payload",
    [
        {"response": {"ResponseCode": "99", "ResponseMessage": "Fout"}},
        {"response": None},
        {},
    ],
)
def test_transmit_rejects_an_answer_that_is_not_ok(payload):
    """Only response code 00 is a success."""
    with pytest.raises(ValueError, match="answered with code"):
        afvalinfolijn._transmit(
            FakeSession(FakeResponse(payload)), URL, 1, {}, timeout=(1, 1), verify=True
        )


def test_transmit_rejects_an_answer_that_is_not_an_object():
    """A list or other JSON value isn't a transaction."""
    with pytest.raises(TypeError):
        afvalinfolijn._transmit(
            FakeSession(FakeResponse([])), URL, 1, {}, timeout=(1, 1), verify=True
        )


# --- the address --------------------------------------------------------------------


def _address(letter="", addition=""):
    return {**ADDRESS, "adr_huisletter": letter, "adr_toevoeging": addition}


@pytest.mark.parametrize(
    ("suffix", "expected"),
    [
        ("", 0),
        ("a", 1),
        ("A", 1),
        ("2", 2),
        ("bis", 3),
        ("-bis", 3),
    ],
)
def test_select_address_picks_the_one_with_the_suffix(suffix, expected):
    """The suffix is compared without case and punctuation, to letter + addition."""
    addresses = [_address(), _address("A"), _address("", "2"), _address("", "BIS")]

    assert afvalinfolijn._select_address(addresses, suffix) is addresses[expected]


def test_select_address_falls_back_to_the_first():
    """The API matched the address already; an unknown suffix doesn't reject it."""
    addresses = [_address("A"), _address("B")]

    assert afvalinfolijn._select_address(addresses, "Z") is addresses[0]


def test_select_address_without_addresses_is_none():
    """No address, nothing to select."""
    assert afvalinfolijn._select_address([], "") is None


@pytest.mark.parametrize(
    ("suffix", "sent"),
    [("", "5"), ("M", "5 M")],
)
def test_login_sends_the_house_number_with_the_suffix(suffix, sent):
    """The app has one field for the number and its suffix."""
    session = FakeSession(FakeResponse(LOGIN))

    ids = afvalinfolijn._log_in(
        session, URL, "4902AA", "5", suffix, timeout=(1, 1), verify=True
    )

    assert _sent(session.calls[0]) == {
        "Request": {"cmd": 1, "info": {"adr_postcode": "4902AA", "adr_huisnr": sent}}
    }
    assert ids == {"adm_id": 57, "adr_id": 1234567}


@pytest.mark.parametrize(
    "login", [{"response": OK, "adressen": []}, {"response": OK, "adressen": None}]
)
def test_login_without_addresses_is_an_unknown_address(login):
    """The API answers OK with no addresses for an address it doesn't know."""
    with pytest.raises(afvalinfolijn._AddressNotFoundError):
        afvalinfolijn._log_in(
            FakeSession(FakeResponse(login)),
            URL,
            "4902AA",
            "1",
            "",
            timeout=(1, 1),
            verify=True,
        )


# --- the pickups --------------------------------------------------------------------


def test_streams_and_pickups_are_asked_for_the_address():
    """Both commands carry the ids of the municipality and the address."""
    session = FakeSession(FakeResponse(STREAMS), FakeResponse(PICKUPS))
    ids = {"adm_id": 57, "adr_id": 1234567}

    raw = afvalinfolijn._fetch_waste_data_raw_temp(
        session, URL, ids, timeout=(1, 1), verify=True
    )

    assert [_sent(call) for call in session.calls] == [
        {"Request": {"cmd": 3, "info": ids}},
        {"Request": {"cmd": 4, "info": ids}},
    ]
    assert raw == {
        "afvalstromen": STREAMS["afvalstromen"],
        "inzameldagen": PICKUPS["inzameldagen"],
    }


def test_missing_lists_are_empty():
    """An OK answer without the list is no streams or no pickups."""
    session = FakeSession(FakeResponse({"response": OK}))

    raw = afvalinfolijn._fetch_waste_data_raw_temp(
        session, URL, {}, timeout=(1, 1), verify=True
    )

    assert raw == {"afvalstromen": [], "inzameldagen": []}


def test_pickups_are_named_mapped_and_sorted():
    """Each pickup gets its stream's name, mapped to a standard type."""
    raw = {
        "afvalstromen": STREAMS["afvalstromen"],
        "inzameldagen": PICKUPS["inzameldagen"],
    }

    assert afvalinfolijn._parse_waste_data_raw(raw) == [
        {"type": "pmd", "date": "2026-12-11"},
        {"type": "gft", "date": "2026-12-19"},
        {"type": "restafval", "date": "2026-12-29"},
        {"type": "gft", "date": "2027-01-02"},
        {"type": "papier", "date": "2027-01-05"},
    ]


def test_pickups_without_a_known_stream_or_date_are_skipped():
    """A stream id that isn't listed, a stream without a name, or no date."""
    raw = {
        "afvalstromen": [{"fra_id": 1, "fra_name": "Papier"}, {"fra_id": 2}],
        "inzameldagen": [
            {"fra_id": 9, "rtd_datum": "2027-01-05T00:00:00"},
            {"fra_id": 2, "rtd_datum": "2027-01-05T00:00:00"},
            {"fra_id": 1, "rtd_datum": None},
            {"fra_id": 1, "rtd_datum": "2027-01-06T00:00:00"},
            {"fra_id": 1, "rtd_datum": "2027-01-06T00:00:00"},
        ],
    }

    assert afvalinfolijn._parse_waste_data_raw(raw) == [
        {"type": "papier", "date": "2027-01-06"}
    ]


def test_pickup_with_a_date_we_cannot_read_is_invalid():
    """A date in another format fails the refresh rather than guessing."""
    raw = {
        "afvalstromen": [{"fra_id": 1, "fra_name": "Papier"}],
        "inzameldagen": [{"fra_id": 1, "rtd_datum": "05-01-2027"}],
    }

    with pytest.raises(ValueError):
        afvalinfolijn._parse_waste_data_raw(raw)


# --- the whole flow -----------------------------------------------------------------


def test_get_waste_data_raw_returns_the_schedule():
    """Log in, then ask the streams and the pickups of that address."""
    session = _session()

    result = _get(session, suffix=" m ")

    assert len(result) == 5
    assert result[0] == {"type": "pmd", "date": "2026-12-11"}
    assert [_sent(call)["Request"]["cmd"] for call in session.calls] == [1, 3, 4]
    assert _sent(session.calls[0])["Request"]["info"] == {
        "adr_postcode": "4902AA",
        "adr_huisnr": "5 M",
    }


def test_every_request_has_the_timeout():
    """The timeout is passed to each request."""
    session = _session()

    _get(session, timeout=(2, 3))

    assert all(kwargs["timeout"] == (2, 3) for _, _, kwargs in session.calls)


def test_address_without_pickups_has_an_empty_schedule():
    """A known address without kerbside pickups (a shop, say) has none."""
    assert _get(_session(pickups={"response": OK, "inzameldagen": []})) == []


def test_unknown_address_is_raised_without_the_address(caplog):
    """The error says what to check, but not the address itself."""
    session = _session(login={"response": OK, "adressen": []})

    with caplog.at_level(logging.DEBUG), pytest.raises(ValueError) as raised:
        _get(session)

    assert "address not found" in str(raised.value)
    assert "check the postal code" in caplog.text
    for text in (caplog.text, str(raised.value)):
        assert "4902" not in text
    assert len(session.calls) == 1


def test_request_errors_are_raised_as_value_errors(caplog):
    """HTTP and connection errors fail the refresh, described by type and status."""
    with pytest.raises(ValueError, match="HTTPError 503"):
        _get(FakeSession(FakeResponse({}, status_code=503)))
    with pytest.raises(ValueError, match="ConnectionError"):
        _get(FakeSession(requests.exceptions.ConnectionError("down")))
    assert "AFVALINFOLIJN request error" in caplog.text


def test_an_answer_that_is_not_json_is_a_request_error():
    """Requests' JSONDecodeError is a RequestException, so it takes that path."""
    with pytest.raises(ValueError, match="request failed \\(JSONDecodeError\\)"):
        _get(FakeSession(FakeResponse(json_error=True)))


def test_an_answer_that_is_not_ok_is_invalid_data(caplog):
    """A response code other than 00 fails the refresh."""
    session = _session(streams={"response": {"ResponseCode": "99"}})

    with pytest.raises(ValueError, match="Invalid and/or no data received"):
        _get(session)
    assert "AFVALINFOLIJN: Invalid and/or no data received" in caplog.text


def test_get_waste_data_raw_rejects_an_unknown_provider():
    """Only the Afvalinfolijn providers are accepted."""
    with pytest.raises(ValueError, match="Invalid provider"):
        afvalinfolijn.get_waste_data_raw(
            "rova", "4902AA", "5", "", session=FakeSession()
        )
