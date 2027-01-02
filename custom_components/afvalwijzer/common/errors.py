"""Errors a collector can raise."""

from __future__ import annotations


class UnknownAddressError(ValueError):
    """The provider answered that it has no schedule for the address."""
