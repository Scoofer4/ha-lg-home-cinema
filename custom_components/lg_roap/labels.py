"""Names of the sources, in the language of Home Assistant."""

from __future__ import annotations

from .roap.state import (
    SOURCE_AUX,
    SOURCE_BT,
    SOURCE_EXTERNAL,
    SOURCE_FM,
    SOURCE_HOME,
    SOURCE_LGSS,
    SOURCE_OPTICAL,
    SOURCE_UNKNOWN,
    SOURCES,
)

DEFAULT_LANGUAGE = "en"
SOURCE_LABELS: dict[str, dict[str, str]] = {
    "en": {
        SOURCE_OPTICAL: "Optical",
        SOURCE_FM: "FM radio",
        SOURCE_BT: "Bluetooth",
        SOURCE_LGSS: "LG Sound Sync",
        SOURCE_AUX: "AUX",
        SOURCE_HOME: "Home menu",
        SOURCE_EXTERNAL: "External input",
        SOURCE_UNKNOWN: "Unknown source",
    },
    "cs": {
        SOURCE_OPTICAL: "Optika",
        SOURCE_FM: "Rádio FM",
        SOURCE_BT: "Bluetooth",
        SOURCE_LGSS: "LG Sound Sync",
        SOURCE_AUX: "AUX",
        SOURCE_HOME: "Domů (menu)",
        SOURCE_EXTERNAL: "Vnější vstup",
        SOURCE_UNKNOWN: "Zdroj neznámý",
    },
}
DECIMAL_SEPARATOR = {"cs": ","}


def source_labels(language: str) -> dict[str, str]:
    """Return the names of the sources, in English when the language is not translated."""
    return SOURCE_LABELS.get(language, SOURCE_LABELS[DEFAULT_LANGUAGE])


def decimal_separator(language: str) -> str:
    """Return the decimal separator for the radio frequency."""
    return DECIMAL_SEPARATOR.get(language, ".")


def source_id(value: str) -> str | None:
    """Return the id for an id or a name in any language, or None when it can't be selected."""
    if value in SOURCES:
        return value
    for labels in SOURCE_LABELS.values():
        for source in SOURCES:
            if labels[source] == value:
                return source
    return None
