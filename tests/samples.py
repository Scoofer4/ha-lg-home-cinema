"""Messages in the format of the device, with made-up content (no recordings from a real home)."""

from __future__ import annotations

import struct
import zlib

import _util  # noqa: F401  # adds the roap package to the path
from roap import protocol
from roap.protocol import _field_bytes, _field_varint

DEVICE_MAC = "02:00:00:aa:bb:cc"

EVENT = bytes.fromhex("08 04 32 06 08 06 12 02 30 01")
SP_INFO = bytes.fromhex("08 02 22 0e 08 03 22 0a 08 06 1a 02 40 00 30 c4 d8 02")
EXTSPK = (
    bytes.fromhex("08 02 22 39 08 03 22 35 08 08 1a 02 50 00 20 01 42 27")
    + b"<extspkList><mute>0</mute></extspkList>"
    + bytes.fromhex("48 27 50 27")
)

_EMPTY_TAGS = ("linkedMediaType", "linkedMediaName", "mediaType", "path", "title", "artist", "album", "coverArt")


def _view_xml(view: str, values: dict[str, str], items: str = "") -> bytes:
    empty = "".join(f"\t\t<{tag}></{tag}>\n" for tag in _EMPTY_TAGS)
    filled = "".join(f"\t\t<{tag}>{value}</{tag}>\n" for tag, value in values.items())
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<syncStatus>\n'
        f"\t<type>{view}</type> <!-- home, radio, playback -->\n"
        f"\t<basicInformation>\n{empty}{filled}\t</basicInformation>\n"
        f"\t<itemList>{items}</itemList>\n</syncStatus>\n"
    ).encode()


def _item(index: int, name: str, kind: str) -> str:
    return (
        f"<item><itemIndex>{index}</itemIndex><name>{name}</name><enable>Y</enable>"
        f"<itemType>DLNA</itemType><mdType>{kind}</mdType></item>"
    )


RADIO_XML = _view_xml(
    "radio", {"freq": "88.20", "band": "FM", "preset": "PR01", "stereo": "mono", "station": "PS NONE"}
)
HOME_XML = _view_xml(
    "home",
    {"numOfContents": "6", "offsetIndex": "0", "endIndex": "6"},
    "".join(
        _item(2 * row + column + 1, name, kind)
        for row, kind in enumerate(("MOVIE", "PHOTO", "MUSIC"))
        for column, name in enumerate(("Server A", "Server B: Media"))
    )
    + "<!-- padding so the view needs four parts -->" * 10,
)
CP_LIST_XML = (
    "<cpList>"
    + "".join(
        f"<item><ItemIndex>{index}</ItemIndex><name>App {index}</name><thumbnail>{'QUJD' * 1000}</thumbnail></item>"
        for index in range(4)
    )
    + "</cpList>"
).encode()


def demand_parts(demand_type: int, result_field: int, data: bytes, chunk: int) -> list[bytes]:
    """Encode data as DEMAND responses in parts, like the device does."""
    packets = []
    for part, start in enumerate(range(0, len(data), chunk), start=1):
        piece = data[start:start + chunk]
        demand = (
            _field_varint(1, demand_type)
            + _field_bytes(3, _field_varint(result_field, 0))
            + _field_varint(4, part)
            + _field_bytes(8, piece)
            + _field_varint(9, len(piece))
            + _field_varint(10, len(data))
        )
        response = _field_varint(1, protocol.REQ_DEMAND) + _field_bytes(4, demand)
        packets.append(_field_varint(1, protocol.MSG_RESPONSE) + _field_bytes(4, response))
    return packets


def sync_parts(xml: bytes, chunk: int = 512) -> list[bytes]:
    """Encode a view XML as responses to SYNC_STATUS_INFO."""
    return demand_parts(protocol.DEMAND_SYNC_STATUS_INFO, protocol.RESULT_SYNC_STATUS_INFO, xml, chunk)


HOME_PARTS = sync_parts(HOME_XML)
CP_LIST_PARTS = demand_parts(protocol.DEMAND_CP_LIST, 9, CP_LIST_XML, 10240)


def _discovery_reply() -> bytes:
    model = b"av.bh.15y"
    payload = (
        DEVICE_MAC.encode()
        + struct.pack(">I", 8)
        + b"_lg_roap"
        + struct.pack(">I", len(model))
        + model
        + bytes(3)
        + struct.pack(">I", 9741)
    )
    return struct.pack(">IBI", zlib.crc32(payload), 1, len(payload)) + payload


DISCOVERY_REPLY = _discovery_reply()
