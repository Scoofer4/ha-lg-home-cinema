"""Encoding and decoding of LG ROAP messages (protobuf without a library, only the fields we need)."""

from __future__ import annotations

from dataclasses import dataclass, field

# ROAPMessage.type
MSG_REQUEST = 1
MSG_RESPONSE = 2
MSG_COMMAND = 3
MSG_EVENT = 4

# RequestMessage.type / ResponseMessage.type
REQ_DATA = 2
REQ_DEMAND = 3

# DemandType
DEMAND_CAPABILITY = 2
DEMAND_SYNC_STATUS_INFO = 5
DEMAND_SP_INFO = 6
DEMAND_CP_LIST = 7
DEMAND_EXTSPK_LIST = 8

# EventType, and the fields in a status message
EVENT_PLAYBACK_STATUS = 2
EVENT_SYNC_STATUS = 6
STATUS_PLAYBACK = 2
STATUS_SYNC = 6

# Result of a SYNC_STATUS_INFO demand (field 7 of the result)
RESULT_SYNC_STATUS_INFO = 7
SYNC_INFO_OK = 0
SYNC_INFO_FAIL = 1
SYNC_INFO_TEXT = 2
SYNC_INFO_TOUCH = 3

# Key action
ACTION_UP = 1
ACTION_DOWN = 2


class DecodeError(ValueError):
    """Invalid or truncated protobuf message."""


def _varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("cannot encode a negative number")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field_varint(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


def _field_bytes(number: int, data: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(data)) + data


def encode_key(code: int, action: int) -> bytes:
    """A key: COMMAND, empty session, KeyCommand(code, action)."""
    key = _field_varint(1, code) + _field_varint(2, action)
    command = _field_varint(1, 1) + _field_bytes(2, key)
    return _field_varint(1, MSG_COMMAND) + _field_bytes(2, b"") + _field_bytes(5, command)


def encode_demand(demand_type: int) -> bytes:
    """A DEMAND request (like SYNC_STATUS_INFO), empty session."""
    request = _field_varint(1, REQ_DEMAND) + _field_bytes(4, _field_varint(1, demand_type))
    return _field_varint(1, MSG_REQUEST) + _field_bytes(2, b"") + _field_bytes(3, request)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise DecodeError("truncated number")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise DecodeError("number too long")


def parse_fields(buf: bytes) -> dict[int, list[int | bytes]]:
    """Split a protobuf message into fields {number: [values]}."""
    fields: dict[int, list[int | bytes]] = {}
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        number, wire = tag >> 3, tag & 7
        if number == 0:
            raise DecodeError("field with number 0")
        if wire == 0:
            value, pos = _read_varint(buf, pos)
        elif wire == 1:
            if pos + 8 > len(buf):
                raise DecodeError("truncated 8 bytes")
            value = int.from_bytes(buf[pos:pos + 8], "little")
            pos += 8
        elif wire == 2:
            length, pos = _read_varint(buf, pos)
            if pos + length > len(buf):
                raise DecodeError("truncated data")
            value = bytes(buf[pos:pos + length])
            pos += length
        elif wire == 5:
            if pos + 4 > len(buf):
                raise DecodeError("truncated 4 bytes")
            value = int.from_bytes(buf[pos:pos + 4], "little")
            pos += 4
        else:
            raise DecodeError(f"unsupported wire type {wire}")
        fields.setdefault(number, []).append(value)
    return fields


def _int(fields: dict[int, list[int | bytes]], number: int, default: int | None = None) -> int | None:
    values = fields.get(number)
    if not values:
        return default
    if not isinstance(values[0], int):
        raise DecodeError(f"field {number} is not a number")
    return values[0]


def _bytes(fields: dict[int, list[int | bytes]], number: int) -> bytes | None:
    values = fields.get(number)
    if not values:
        return None
    if not isinstance(values[0], bytes):
        raise DecodeError(f"field {number} is not data")
    return values[0]


def _ints(raw: bytes | None) -> dict[int, int]:
    if raw is None:
        return {}
    return {n: v[0] for n, v in parse_fields(raw).items() if isinstance(v[0], int)}


@dataclass(frozen=True)
class Event:
    """An event of the device (like SYNC_STATUS)."""

    event_type: int
    status: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True)
class DemandResponse:
    """Response to a DEMAND; XML data can arrive in parts."""

    demand_type: int
    result: dict[int, int]
    part: int
    data: bytes
    total_length: int
    n_data: int | None


def decode(buf: bytes) -> Event | DemandResponse | None:
    """Decode a datagram; None for unknown messages, DecodeError for broken ones."""
    top = parse_fields(buf)
    msg_type = _int(top, 1)
    if msg_type == MSG_EVENT:
        raw = _bytes(top, 6)
        if raw is None:
            return None
        event = parse_fields(raw)
        return Event(event_type=_int(event, 1, 0), status=_ints(_bytes(event, 2)))
    if msg_type == MSG_RESPONSE:
        raw = _bytes(top, 4)
        if raw is None:
            return None
        response = parse_fields(raw)
        if _int(response, 1) != REQ_DEMAND:
            return None
        raw_demand = _bytes(response, 4)
        if raw_demand is None:
            return None
        demand = parse_fields(raw_demand)
        data = _bytes(demand, 8) or b""
        return DemandResponse(
            demand_type=_int(demand, 1, 0),
            result=_ints(_bytes(demand, 3)),
            part=_int(demand, 4, 1),
            data=data,
            total_length=_int(demand, 10, len(data)),
            n_data=_int(demand, 6),
        )
    return None
