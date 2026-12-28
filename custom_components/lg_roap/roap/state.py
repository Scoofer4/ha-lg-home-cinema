"""State of the device, and how its responses change it."""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .sync_xml import SyncInfo

# Stable ids; what users see is in labels.py
SOURCE_OPTICAL = "optical"
SOURCE_FM = "fm_radio"
SOURCE_BT = "bluetooth"
SOURCE_LGSS = "lg_sound_sync"
SOURCE_AUX = "aux"
SOURCE_HOME = "home_menu"
SOURCE_EXTERNAL = "external"
SOURCE_UNKNOWN = "unknown"

SOURCES: tuple[str, ...] = (
    SOURCE_OPTICAL,
    SOURCE_FM,
    SOURCE_BT,
    SOURCE_LGSS,
    SOURCE_AUX,
    SOURCE_HOME,
)
# The device reports all of these only as "an external input".
EXTERNAL_SOURCES: frozenset[str] = frozenset({SOURCE_OPTICAL, SOURCE_BT, SOURCE_LGSS, SOURCE_AUX})

VIEW_HOME = "home"
VIEW_RADIO = "radio"
VIEW_EXTERNAL = "external"
VIEW_APP = "app"

RADIO_KEYS = ("freq", "band", "preset", "stereo", "station")
MEDIA_KEYS = (
    "title",
    "artist",
    "album",
    "initTime",
    "totalTime",
    "coverArt",
    "mediaType",
    "linkedMediaType",
    "linkedMediaName",
)

# PlaybackStatus: 0 unknown, 1 error, 2 playing, 3 stopped, 4 paused, 5 forward, 6 backward, 7 slow, 8 now playing
PLAYBACK_MAP: dict[int, str] = {
    1: "stopped",
    2: "playing",
    3: "stopped",
    4: "paused",
    5: "playing",
    6: "playing",
    7: "playing",
    8: "playing",
}


@dataclass
class DeviceState:
    """What we know about the device; `available` False means off, or not on the network."""

    available: bool = False
    view: str | None = None
    source: str | None = None
    source_certain: bool = False
    playback: str | None = None
    radio: dict[str, str] = field(default_factory=dict)
    media: dict[str, str] = field(default_factory=dict)
    sample_rate: int | None = None
    muted_assumed: bool = False

    def reset(self) -> None:
        self.available = False
        self.view = None
        self.source = None
        self.source_certain = False
        self.playback = None
        self.radio = {}
        self.media = {}
        self.sample_rate = None
        self.muted_assumed = False


def apply_sync(
    state: DeviceState,
    info: SyncInfo | None,
    *,
    own_action: bool,
    event_driven: bool,
) -> None:
    """Apply the response to a view demand; info None is SYNC_STATUS_INFO_FAIL (an external input)."""
    state.available = True
    if info is None:
        was_external = state.view == VIEW_EXTERNAL
        state.view = VIEW_EXTERNAL
        state.radio = {}
        state.media = {}
        state.playback = None
        keep = state.source in EXTERNAL_SOURCES and (
            own_action or (was_external and not event_driven)
        )
        if not keep:
            state.source = SOURCE_EXTERNAL
            state.source_certain = False
        return
    if info.view == VIEW_RADIO:
        state.view = VIEW_RADIO
        state.source = SOURCE_FM
        state.source_certain = True
        state.radio = {k: info.values[k] for k in RADIO_KEYS if k in info.values}
        state.media = {}
        state.playback = "playing"
        return
    if not info.view and not info.values and not info.items:
        return  # unreadable or empty XML holds no information, keep the state
    state.source = SOURCE_HOME
    state.source_certain = True
    state.radio = {}
    if info.view in (VIEW_HOME, VIEW_APP):
        state.view = info.view
        state.media = {}
        state.playback = None
        return
    state.view = info.view or "playback"
    state.media = {k: info.values[k] for k in MEDIA_KEYS if k in info.values}
    if state.playback is None:
        state.playback = "playing"


def apply_playback(state: DeviceState, value: int) -> bool:
    """Apply a PLAYBACK_STATUS event; True when the state changed."""
    new = PLAYBACK_MAP.get(value)
    if new is None or new == state.playback:
        return False
    state.playback = new
    return True


def player_state(state: DeviceState) -> str:
    """One of off, on, playing, paused."""
    if not state.available:
        return "off"
    if state.view == VIEW_RADIO:
        return "playing"
    if state.view in (None, VIEW_HOME, VIEW_EXTERNAL, VIEW_APP):
        return "on"
    if state.playback == "paused":
        return "paused"
    if state.playback == "stopped":
        return "on"
    return "playing"


def radio_title(radio: dict[str, str], decimal: str = ".") -> str | None:
    """Like FM 88.20 MHz."""
    freq = radio.get("freq")
    if not freq:
        return None
    band = radio.get("band", "FM")
    unit = "MHz" if band.upper() == "FM" else "kHz"
    return f"{band} {freq.replace('.', decimal)} {unit}"


def radio_station(radio: dict[str, str]) -> str | None:
    """Name of the RDS station; PS NONE means there is no RDS."""
    station = radio.get("station", "").strip()
    if not station or station.upper() == "PS NONE":
        return None
    return station


def safe_cover_url(url: str | None, host: str) -> str | None:
    """URL of the cover art, only when it is on the device itself (http or https, exactly its IP address).

    The image proxy of Home Assistant downloads this URL from the server, so other hosts are refused.
    """
    if not url or any(ch == "\\" or ord(ch) <= 32 for ch in url):
        return None
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or hostname != host:
        return None
    return url


def parse_time(value: str | None) -> int | None:
    """HH:MM:SS, MM:SS or seconds, in seconds."""
    if not value:
        return None
    parts = value.strip().split(":")
    if len(parts) > 3:
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    if any(number < 0 for number in numbers):
        return None
    total = 0
    for number in numbers:
        total = total * 60 + number
    return total
