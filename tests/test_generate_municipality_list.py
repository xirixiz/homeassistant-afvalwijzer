"""Tests for the generator of MUNICIPALITIES.md."""

from custom_components.afvalwijzer.config_flow import ALL_COLLECTORS

from .generate_municipality_list import HEADER, read_test_addresses, render


def test_every_test_address_is_read_and_names_a_real_provider():
    """Addresses that are commented out count too."""
    addresses = read_test_addresses()

    assert len(addresses) > 300
    assert {address["provider"] for address in addresses} <= set(ALL_COLLECTORS)


def test_render_lists_each_kind_of_municipality(monkeypatch):
    """Providers are listed once, and exceptions are spelled out."""
    monkeypatch.setattr(
        "tests.generate_municipality_list.WITHOUT_WORKING_PROVIDER", {"Leiden"}
    )
    covered = {
        "Súdwest-Fryslân": [("sudwestfryslan", "8601AA")],
        "'s-Hertogenbosch": [("afvalstoffendienst", "5222AA")] * 2,
        "Oosterhout": [("mijnafvalwijzer", "4901AA"), ("afvalinzicht", "4902AA")],
        "Leiden": [("mijnafvalwijzer", "2318MD")],
    }

    text = render({*covered, "Weert", "Nieuwstad"}, covered)

    assert text.removeprefix(HEADER).splitlines() == [
        "| Leiden | No working provider at the moment |",
        "| Nieuwstad | Unknown |",
        "| Oosterhout | `afvalinzicht` or `mijnafvalwijzer` |",
        "| 's-Hertogenbosch | `afvalstoffendienst` |",
        "| Súdwest-Fryslân | `sudwestfryslan` |",
        "| Weert | Not supported |",
    ]
