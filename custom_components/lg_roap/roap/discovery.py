"""Discovery of LG ROAP devices (UDP 9740)."""

from __future__ import annotations

import asyncio
import logging
import re
import struct
import zlib
from dataclasses import dataclass

_LOGGER = logging.getLogger(__name__)

DISCOVERY_PORT = 9740
DEFAULT_CLIENT_MAC = "02:00:00:00:00:01"
CLIENT_NAME = b"android"
_MARK = b"\x00\x00\x00\x08_lg_roap"
_MAC = re.compile(rb"^[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}$")
_HEADER = struct.Struct(">IBI")


@dataclass(frozen=True)
class DiscoveryInfo:
    host: str
    mac: str
    model: str
    port: int


def encode_request(mac: str = DEFAULT_CLIENT_MAC) -> bytes:
    """[CRC32 BE][0x01][length BE][MAC 17 B][8]_lg_roap[7]android."""
    mac_bytes = mac.encode("ascii")
    if not _MAC.match(mac_bytes):
        raise ValueError(f"invalid MAC address: {mac}")
    payload = (
        mac_bytes
        + struct.pack(">I", 8)
        + b"_lg_roap"
        + struct.pack(">I", len(CLIENT_NAME))
        + CLIENT_NAME
    )
    return _HEADER.pack(zlib.crc32(payload), 1, len(payload)) + payload


def parse_response(data: bytes, host: str) -> DiscoveryInfo | None:
    """Reply of a device: MAC, type (like av.bh.15y), control port in the last 4 bytes."""
    if len(data) < _HEADER.size + 17 + len(_MARK) + 8:
        return None
    crc, version, length = _HEADER.unpack(data[: _HEADER.size])
    payload = data[_HEADER.size:]
    if version != 1 or length != len(payload) or zlib.crc32(payload) != crc:
        return None
    mac = payload[:17]
    if not _MAC.match(mac):
        return None
    index = payload.find(_MARK)
    if index < 0:
        return None
    pos = index + len(_MARK)
    if pos + 4 > len(payload):
        return None
    (model_length,) = struct.unpack(">I", payload[pos:pos + 4])
    pos += 4
    if model_length > 64 or pos + model_length > len(payload) - 4:
        return None
    model = payload[pos:pos + model_length].decode("ascii", errors="replace")
    (port,) = struct.unpack(">I", payload[-4:])
    if not 0 < port < 65536:
        return None
    return DiscoveryInfo(host=host, mac=mac.decode("ascii").lower(), model=model, port=port)


class _Collector(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.found: dict[str, DiscoveryInfo] = {}

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        info = parse_response(data, addr[0])
        if info is not None:
            self.found.setdefault(info.mac, info)


async def discover(
    timeout: float = 2.0,
    *,
    target: str = "255.255.255.255",
    port: int = DISCOVERY_PORT,
    bind_host: str = "0.0.0.0",
) -> list[DiscoveryInfo]:
    """Send a request (broadcast, or to one IP address) and collect replies until the timeout."""
    loop = asyncio.get_running_loop()
    try:
        transport, collector = await loop.create_datagram_endpoint(
            _Collector, local_addr=(bind_host, 0), allow_broadcast=True
        )
    except OSError as err:
        _LOGGER.debug("LG ROAP discovery: cannot open the UDP connection (%s)", err)
        return []
    try:
        transport.sendto(encode_request(), (target, port))
        await asyncio.sleep(timeout)
    except OSError as err:
        _LOGGER.debug("LG ROAP discovery: cannot send the request (%s)", err)
        return []
    finally:
        transport.close()
    return list(collector.found.values())


async def probe(
    host: str,
    timeout: float = 2.0,
    *,
    port: int = DISCOVERY_PORT,
    bind_host: str = "0.0.0.0",
) -> DiscoveryInfo | None:
    """Ask one IP address; None means no reply."""
    try:
        found = await discover(timeout, target=host, port=port, bind_host=bind_host)
    except OSError as err:
        _LOGGER.debug("LG ROAP request to %s failed (%s)", host, err)
        return None
    for info in found:
        if info.host == host:
            return info
    return None
