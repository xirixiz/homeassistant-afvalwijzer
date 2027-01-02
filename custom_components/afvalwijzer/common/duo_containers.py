"""Duo containers: one container that holds two waste types.

Some providers (e.g. Burgerportaal for Tilburg, Goirle and BAR) return a duo
container as two waste types collected on the same day. A duo container
definition merges those two types into one waste type named after the
container.

Format (the ``duo_containers`` option): comma separated entries of
``name:type1+type2``, for example::

    Restafval/GFT:restafval+gft, Papier/PMD:papier+pmd

The waste types are the ones the integration produces (after renaming and
splitting), in lowercase. Without the option nothing changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .sensor_utils import RESERVED_SENSOR_KIND_KEYS


@dataclass(frozen=True, slots=True)
class DuoContainer:
    """A container holding two waste types."""

    name: str
    types: tuple[str, str]

    @property
    def key(self) -> str:
        """Return the waste type key the merged container is known by."""
        return self.name.strip().lower()


def parse_duo_containers(raw: Any) -> list[DuoContainer]:
    """Parse the ``duo_containers`` option.

    An empty value gives an empty list. Raise ValueError for an invalid value.
    """
    text = str(raw or "").strip()
    if not text:
        return []

    containers: list[DuoContainer] = []
    keys: set[str] = set()
    used_types: set[str] = set()

    for entry in text.split(","):
        entry = entry.strip()
        if not entry:
            continue

        name, sep, types_part = entry.partition(":")
        name = name.strip()
        types = [t.strip().lower() for t in types_part.split("+") if t.strip()]

        if not sep or not name or len(types) != 2 or types[0] == types[1]:
            raise ValueError(f"Invalid duo container: {entry!r}")

        container = DuoContainer(name=name, types=(types[0], types[1]))
        if container.key in RESERVED_SENSOR_KIND_KEYS:
            raise ValueError(f"Name of a built-in sensor: {name!r}")
        if container.key in keys or container.key in used_types:
            raise ValueError(f"Duplicate duo container name: {name!r}")
        if container.key in container.types or used_types & set(container.types):
            raise ValueError(f"Waste type used more than once: {entry!r}")

        keys.add(container.key)
        used_types.update(container.types)
        containers.append(container)

    return containers


def safe_parse_duo_containers(raw: Any) -> list[DuoContainer]:
    """Like parse_duo_containers, but an invalid value counts as no containers."""
    try:
        return parse_duo_containers(raw)
    except ValueError:
        return []


def merge_duo_containers(
    items: list[dict[str, Any]],
    containers: list[DuoContainer],
    exclude: set[str],
) -> list[dict[str, Any]]:
    """Replace the two types of each duo container by the container's key.

    A pickup of either type becomes a pickup of the container, so the
    container's date is the next pickup of either type. Both types on the same
    date give a single pickup. A type in ``exclude`` is dropped before merging.
    """
    if not containers:
        return items

    key_by_type = {t: c.key for c in containers for t in c.types}

    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, Any]] = set()
    for item in items:
        item_type = item["type"].strip().lower()
        container_key = key_by_type.get(item_type)
        if container_key is None:
            merged.append(item)
            continue
        if item_type in exclude:
            continue
        if (container_key, item["date"]) in seen:
            continue
        seen.add((container_key, item["date"]))
        merged.append({**item, "type": container_key})
    return merged
