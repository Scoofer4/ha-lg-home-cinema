"""Remote control keys of LG ROAP home cinemas."""

from __future__ import annotations

# Keys that make sense for a home cinema, with their ROAP key codes.
KEYS: dict[str, int] = {
    "POWER": 1,
    "0": 2, "1": 3, "2": 4, "3": 5, "4": 6,
    "5": 7, "6": 8, "7": 9, "8": 10, "9": 11,
    "UP": 12, "DOWN": 13, "LEFT": 14, "RIGHT": 15,
    "ENTER": 20, "HOME": 21, "BACK": 23,
    "VOLUME_UP": 24, "VOLUME_DOWN": 25, "MUTE": 26,
    "BLUE": 29, "GREEN": 30, "RED": 31, "YELLOW": 32,
    "PLAY": 33, "PAUSE": 34, "STOP": 35,
    "FAST_FORWARD": 36, "FAST_BACKWARD": 37,
    "SKIP_FORWARD": 38, "SKIP_BACKWARD": 39,
    "REPEAT": 42, "INFO": 45, "NEXT": 53, "PREVIOUS": 54,
    "POPUP": 63, "CLEAR": 64, "DISC_MENU": 66,
    "TUNER": 70, "OPTICAL": 77, "3D_SOUND": 87,
    "SOUND_EFFECT": 106, "SPEAKER_LEVEL": 107, "FUNCTION": 108,
}

# INPUT (47) is never sent: on the LHB755 it switches the device off.
FORBIDDEN_CODES: frozenset[int] = frozenset({47})

# Keys that change the source (outside of a source selection they do not count as our own action).
SOURCE_KEYS: frozenset[str] = frozenset({"FUNCTION", "OPTICAL", "TUNER", "HOME"})

# Direct keys that switch silently: no event and no update of SYNC_STATUS_INFO, so the answer of the
# device is stale until its next event.
SILENT_KEYS: frozenset[str] = frozenset({"OPTICAL", "TUNER"})


def key_code(name: str) -> int:
    """Return the code of an allowed key, or raise ValueError."""
    code = KEYS.get(name)
    if code is None or code in FORBIDDEN_CODES:
        raise ValueError(f"key not allowed: {name}")
    return code
