"""Municipalities that left a provider, to suggest the new one in a repair."""

from __future__ import annotations

# New provider and 4-digit postal codes (from PDOK) per municipality that left
# mijnafvalwijzer on 2027-01-01. Altena has no provider name of its own; breda
# uses the same Burgerportaal organisation.
_MOVED_MUNICIPALITIES: dict[str, tuple[str, str]] = {
    "Altena": (
        "breda",
        (
            "4251 4254 4255 4261 4264 4265 4266 4267 4268 4269 4271 4273 "
            "4281 4283 4284 4285 4286 4287 4288"
        ),
    ),
    "Best": (
        "best",
        "5681 5682 5683 5684 5685",
    ),
    "Borger-Odoorn": (
        "areareiniging",
        (
            "7871 7872 7873 7874 7875 7876 7877 9521 9523 9524 9525 9526 "
            "9527 9528 9531 9533 9534 9535 9536 9537 9564 9571 9573 9574"
        ),
    ),
    "De Bilt": (
        "rova",
        "3615 3721 3722 3723 3731 3732 3737 3738 3739",
    ),
    "De Ronde Venen": (
        "cyclus",
        "1391 1396 1426 1427 3641 3642 3643 3645 3646 3648",
    ),
    "Houten": (
        "rmn",
        "3991 3992 3993 3994 3995 3997 3998 3999",
    ),
    "Leiden": (
        "leiden",
        (
            "2311 2312 2313 2314 2315 2316 2317 2318 2321 2322 2323 2324 "
            "2331 2332 2333 2334"
        ),
    ),
    "Leusden": (
        "rova",
        "3791 3831 3832 3833 3834 3835",
    ),
    "Stichtse Vecht": (
        "cyclus",
        (
            "1393 3601 3602 3603 3604 3605 3606 3607 3608 3611 3612 3621 "
            "3626 3628 3631 3632 3633 3634"
        ),
    ),
    "Utrechtse Heuvelrug": (
        "acv",
        "3941 3951 3953 3956 3958 3959 3971 3972",
    ),
    "Wijk bij Duurstede": (
        "acv",
        "3945 3947 3961 3962",
    ),
}

_NEW_PROVIDERS = {
    digits: provider
    for provider, postal_codes in _MOVED_MUNICIPALITIES.values()
    for digits in postal_codes.split()
}


def suggest_new_provider(postal_code: str) -> str | None:
    """Return the provider a postal code moved to, if it is known."""
    return _NEW_PROVIDERS.get(postal_code.strip()[:4])
