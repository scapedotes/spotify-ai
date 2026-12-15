"""Platform string normalisation for the Platform Breakdown card.

Spotify reports a device as a free-form triple (``product;reason;version``)
with OS builds, model ids and sometimes a truncated parenthesis.  The dashboard
groups those raw strings into a small set of human families (iOS, Android,
Windows, macOS, Linux, Google Cast / TV, Web Player, Sonos / Smart Speakers,
Other) so the chart is readable, while keeping every raw device available in the
expandable "View raw devices (N)" drawer.
"""

from collections import OrderedDict
from dataclasses import dataclass

#: Ordered family labels.  "Other" is always last.
PLATFORM_FAMILIES: tuple[str, ...] = (
    "iOS",
    "Android",
    "Windows",
    "macOS",
    "Linux",
    "Google Cast / TV",
    "Web Player",
    "Sonos / Smart Speakers",
    "Other",
)


@dataclass
class RawPlatform:
    """One cleaned raw platform row before/after family grouping."""

    label: str
    family: str
    plays: int
    hours: float


@dataclass
class PlatformFamilyGroup:
    """A family and its aggregated usage."""

    family: str
    plays: int
    hours: float
    devices: list[RawPlatform]


def clean_platform_name(raw: str | None) -> str:
    """Return a display-safe raw platform string.

    Strips the ``;`` triple separators, collapses whitespace, and completes a
    dangling parenthetical such as ``Windows 10 (10.0.18362`` → ``Windows 10``
    instead of printing an unclosed bracket.
    """
    if not raw:
        return ""
    text = str(raw).strip()
    # Keep the product portion of Spotify's ``product;reason;version`` triple.
    parts = [part.strip() for part in text.split(";") if part.strip()]
    if parts:
        text = parts[0]
    # Drop an unclosed trailing parenthesis (and its truncated build number).
    if "(" in text and ")" not in text[text.rfind("(") :]:
        text = text[: text.rfind("(")].strip()
    # Balanced but noisy hardware/build parentheticals are also hidden.
    while "(" in text and ")" in text:
        start = text.rfind("(")
        end = text.find(")", start)
        if end == -1:
            break
        text = (text[:start] + text[end + 1 :]).strip()
    text = " ".join(text.replace("_", " ").split())
    return text or str(raw).strip()


def classify_platform(raw: str | None) -> str:
    """Map a raw Spotify platform string to one of :data:`PLATFORM_FAMILIES`."""
    value = (raw or "").lower()

    if "ios" in value or "iphone" in value or "ipad" in value or "ipod" in value:
        return "iOS"
    if "android" in value:
        return "Android"
    if "windows" in value:
        return "Windows"
    if "macos" in value or "mac os" in value or "osx" in value or "os x" in value:
        return "macOS"
    if "linux" in value:
        return "Linux"
    if (
        "cast" in value
        or "chromecast" in value
        or "tv" in value
        or "playstation" in value
        or "xbox" in value
        or "roku" in value
        or "fire" in value
        and "tv" in value
    ):
        return "Google Cast / TV"
    if (
        "web" in value
        or "browser" in value
        or "chrome" in value
        or "firefox" in value
        or "safari" in value
        or "edge" in value
    ):
        return "Web Player"
    if "sonos" in value or "speaker" in value or "alexa" in value or "echo" in value:
        return "Sonos / Smart Speakers"
    return "Other"


def normalize_platform_rows(
    rows: list[tuple[str | None, int, float]],
) -> tuple[list[PlatformFamilyGroup], list[RawPlatform]]:
    """Group ``(raw_platform, plays, hours)`` rows into families + raw devices.

    The returned family list is sorted by plays descending and only includes
    families with plays.  ``devices`` keeps every cleaned raw row (deduplicated
    by cleaned label, summed) sorted by plays descending.
    """
    raw_by_label: OrderedDict[str, RawPlatform] = OrderedDict()
    for raw, plays, hours in rows:
        label = clean_platform_name(raw) or "Unknown"
        plays_i = max(0, int(plays or 0))
        hours_f = max(0.0, float(hours or 0.0))
        existing = raw_by_label.get(label)
        if existing is None:
            raw_by_label[label] = RawPlatform(
                label=label,
                family=classify_platform(raw),
                plays=plays_i,
                hours=hours_f,
            )
        else:
            existing.plays += plays_i
            existing.hours += hours_f

    devices = sorted(raw_by_label.values(), key=lambda d: (-d.plays, d.label))
    grouped: dict[str, PlatformFamilyGroup] = {}
    for device in devices:
        group = grouped.get(device.family)
        if group is None:
            group = PlatformFamilyGroup(
                family=device.family,
                plays=0,
                hours=0.0,
                devices=[],
            )
            grouped[device.family] = group
        group.plays += device.plays
        group.hours += device.hours
        group.devices.append(device)

    families = sorted(grouped.values(), key=lambda g: (-g.plays, g.family))
    return families, devices
