# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the plain-language traces shown in view mode."""

from pathlib import Path

from ichnos.metadata import Tag, read_tags
from ichnos.presets import Preset, preset_removals
from ichnos.traces import _decimal, removed_count, summarize_traces


def test_decimal_coordinates() -> None:
    assert _decimal("37 deg 37' 54.48\" N") == "37.6318° N"
    assert _decimal("22 deg 43' 37.56\"", "East") == "22.7271° E"
    assert _decimal("not a coordinate") is None


def test_tagged_photo_has_location_name_and_serial(tagged_jpeg: Path) -> None:
    traces = summarize_traces(read_tags(tagged_jpeg))
    kinds = [trace.kind for trace in traces]
    assert kinds == ["location", "personal", "device"]
    location, personal, device = traces
    assert location.detail == "37.6318° N, 22.7271° E"
    assert personal.detail == "Jane Example"
    assert device.label == "Camera serial number"
    assert device.detail == "3A1F0C9E"


def test_plain_photo_has_no_traces(plain_jpeg: Path) -> None:
    assert summarize_traces(read_tags(plain_jpeg)) == []


def test_presets_decide_which_traces_are_removed(tagged_jpeg: Path) -> None:
    meta = read_tags(tagged_jpeg)
    location, personal, device = summarize_traces(meta)

    only_location = preset_removals(meta, Preset.LOCATION)
    assert location.removed_by(only_location)
    assert not personal.removed_by(only_location)
    assert not device.removed_by(only_location)

    share_safe = preset_removals(meta, Preset.SHARE_SAFE)
    assert all(t.removed_by(share_safe) for t in (location, personal, device))


def test_removed_count(tagged_jpeg: Path) -> None:
    meta = read_tags(tagged_jpeg)
    assert removed_count(meta, preset_removals(meta, Preset.STRIP_ALL)) == len(meta.removable)
    assert removed_count(meta, {}) == 0


def test_place_names_are_used_without_coordinates() -> None:
    from ichnos.metadata import FileMetadata

    meta = FileMetadata(
        Path("x.jpg"),
        [
            Tag("XMP", "XMP-photoshop", "City", "Argos"),
            Tag("XMP", "XMP-photoshop", "Country", "Greece"),
        ],
    )
    (location,) = summarize_traces(meta)
    assert location.detail == "Argos, Greece"


def test_maker_notes_stand_in_for_a_missing_serial_number() -> None:
    from ichnos.metadata import FileMetadata

    meta = FileMetadata(Path("x.jpg"), [Tag("MakerNotes", "Canon", "FirmwareVersion", "1.0")])
    (device,) = summarize_traces(meta)
    assert device.label == "Camera maker notes"
    assert device.targets == {("MakerNotes", "all")}
