"""Finding an Echo's entities whatever shape Home Assistant gave their ids."""

from __future__ import annotations

import pytest

from custom_components.libreecho.devices import matches_object_id


@pytest.mark.parametrize(
    ("unique_id", "object_id"),
    [
        # Home Assistant 2026.10 and later
        ("AA:BB:CC:DD:EE:FF/0/text/Room", "room"),
        ("AA:BB:CC:DD:EE:FF/0/switch/Room EQ", "room_eq"),
        ("AA:BB:CC:DD:EE:FF/0/text_sensor/Room EQ filters", "room_eq_filters"),
        ("AA:BB:CC:DD:EE:FF/0/switch/Do not disturb", "do_not_disturb"),
        # older installs that have not been migrated
        ("aabbccddeeff-text-room", "room"),
        ("aabbccddeeff-switch-Room EQ", "room_eq"),
        ("aabbccddeeff-textsensor-room_eq_filters", "room_eq_filters"),
    ],
)
def test_every_id_shape_is_recognised(unique_id: str, object_id: str) -> None:
    assert matches_object_id(unique_id, object_id)


@pytest.mark.parametrize(
    ("unique_id", "object_id"),
    [
        ("AA:BB:CC:DD:EE:FF/0/switch/Do not disturb schedule", "do_not_disturb"),
        ("AA:BB:CC:DD:EE:FF/0/switch/Room EQ", "room"),
        ("aabbccddeeff-switch-room_eq", "room"),
        ("aabbccddeeff-text-living-room", "room"),
        ("room", "room"),
    ],
)
def test_a_longer_name_is_not_mistaken_for_a_shorter_one(
    unique_id: str, object_id: str
) -> None:
    assert not matches_object_id(unique_id, object_id)
