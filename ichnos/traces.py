# SPDX-License-Identifier: GPL-3.0-or-later
"""Summarise a photo's metadata as a few plain-language "traces".

The tag table lists every tag. View mode instead answers one question at a
glance: what does this photo reveal about where it was taken, who took it and
with what? Each trace groups the tags behind it, so it can say whether the
current preset removes it.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from ichnos.metadata import FileMetadata, RemovalTarget, Tag
from ichnos.presets import Reason, privacy_reason

SERIAL_NAMES = frozenset(
    {
        "SerialNumber", "BodySerialNumber", "CameraSerialNumber",
        "InternalSerialNumber", "LensSerialNumber",
    }
)  # fmt: skip
PLACE_NAMES = ("Sublocation", "Sub-location", "City", "State", "Province-State", "Country")
DMS = re.compile(r"(\d+(?:\.\d+)?) deg (\d+(?:\.\d+)?)' (\d+(?:\.\d+)?)\"\s*([NSEW])?")


@dataclass(frozen=True)
class Trace:
    kind: str  # "location", "personal", "device" or "thumbnail"
    label: str
    detail: str
    targets: frozenset[RemovalTarget]

    def removed_by(self, removals: Collection[RemovalTarget]) -> bool:
        """True when every tag behind this trace is in the removals."""
        return bool(self.targets) and all(target in removals for target in self.targets)


def _decimal(text: str, ref: str = "") -> str | None:
    """'37 deg 37' 54.48" N' -> '37.6318° N'."""
    match = DMS.search(text)
    if match is None:
        return None
    degrees, minutes, seconds, found_ref = match.groups()
    value = float(degrees) + float(minutes) / 60 + float(seconds) / 3600
    ref = found_ref or ref[:1].upper()
    return f"{value:.4f}° {ref}".rstrip()


def _value(meta: FileMetadata, group: str, name: str) -> str:
    tag = meta.find(group, name)
    return tag.display_value if tag is not None else ""


def _coordinates(meta: FileMetadata) -> str | None:
    for group in ("Composite", "XMP-exif"):
        lat = _decimal(_value(meta, group, "GPSLatitude"))
        lon = _decimal(_value(meta, group, "GPSLongitude"))
        if lat and lon:
            return f"{lat}, {lon}"
    lat = _decimal(_value(meta, "GPS", "GPSLatitude"), _value(meta, "GPS", "GPSLatitudeRef"))
    lon = _decimal(_value(meta, "GPS", "GPSLongitude"), _value(meta, "GPS", "GPSLongitudeRef"))
    if lat and lon:
        return f"{lat}, {lon}"
    return None


def _places(tags: list[Tag]) -> str | None:
    found = []
    for name in PLACE_NAMES:
        for tag in tags:
            value = tag.display_value.strip()
            if tag.name == name and value and value not in found:
                found.append(value)
    return ", ".join(found) or None


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def summarize_traces(meta: FileMetadata) -> list[Trace]:
    """The traces this photo carries, in a fixed order: location, person, device, thumbnail."""
    by_reason: dict[Reason, list[Tag]] = {}
    for tag in meta.removable:
        reason = privacy_reason(tag)
        if reason is not None:
            by_reason.setdefault(reason, []).append(tag)

    def targets(*reasons: Reason) -> frozenset[RemovalTarget]:
        return frozenset(t.removal_target for r in reasons for t in by_reason.get(r, []))

    traces: list[Trace] = []

    location = by_reason.get(Reason.LOCATION, [])
    if location:
        detail = _coordinates(meta) or _places(location) or _plural(len(location), "location tag")
        traces.append(Trace("location", "Location", detail, targets(Reason.LOCATION)))

    personal = by_reason.get(Reason.PERSONAL, [])
    if personal:
        name = next((t.display_value for t in personal if t.display_value.strip()), "")
        traces.append(
            Trace("personal", "Author's name", name or "name tags", targets(Reason.PERSONAL))
        )

    device = by_reason.get(Reason.DEVICE, [])
    maker_notes = by_reason.get(Reason.MAKER_NOTES, [])
    serial = next((t for t in device if t.name in SERIAL_NAMES and t.display_value), None)
    if serial is not None:
        label, detail = "Camera serial number", serial.display_value
    elif maker_notes:
        label, detail = "Camera maker notes", "hidden vendor data, can include serial numbers"
    elif device:
        label, detail = "Unique photo ID", device[0].display_value
    else:
        label = ""
    if label:
        traces.append(Trace("device", label, detail, targets(Reason.DEVICE, Reason.MAKER_NOTES)))

    if by_reason.get(Reason.THUMBNAIL):
        traces.append(
            Trace(
                "thumbnail",
                "Hidden thumbnail",
                "can show the photo before it was cropped",
                targets(Reason.THUMBNAIL),
            )
        )
    return traces


def removed_count(meta: FileMetadata, removals: Collection[RemovalTarget]) -> int:
    """How many of the file's removable tags a set of removals takes out."""
    return sum(1 for tag in meta.removable if tag.removal_target in removals)
