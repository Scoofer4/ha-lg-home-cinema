"""UDP connection to the device (asyncio); only accepts packets from the IP address of the device."""

from __future__ import annotations

import asyncio
import logging
from typing import Callable

_LOGGER = logging.getLogger(__name__)


class RoapTransport(asyncio.DatagramProtocol):
    def __init__(self, host: str, port: int, on_message: Callable[[bytes], None]) -> None:
        self._host = host
        self._port = port
        self._on_message = on_message
        self._transport: asyncio.DatagramTransport | None = None
        self.local_port: int | None = None
        self._lost: asyncio.Future[None] | None = None

    async def open(self, local_port: int, bind_host: str = "0.0.0.0") -> int:
        """Bind to local_port; when it is taken, warn and use a random port."""
        loop = asyncio.get_running_loop()
        try:
            await loop.create_datagram_endpoint(lambda: self, local_addr=(bind_host, local_port))
        except OSError as err:
            if local_port == 0:
                raise
            _LOGGER.warning(
                "UDP port %s is in use (%s), using a random port; events of the device may not arrive",
                local_port,
                err,
            )
            await loop.create_datagram_endpoint(lambda: self, local_addr=(bind_host, 0))
        assert self._transport is not None
        self.local_port = self._transport.get_extra_info("sockname")[1]
        return self.local_port

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]
        self._lost = asyncio.get_running_loop().create_future()

    def connection_lost(self, exc: Exception | None) -> None:
        self._transport = None
        if self._lost is not None and not self._lost.done():
            self._lost.set_result(None)

    def send(self, data: bytes) -> None:
        if self._transport is None or self._transport.is_closing():
            raise ConnectionError("the UDP connection is not open")
        self._transport.sendto(data, (self._host, self._port))

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def aclose(self, timeout: float = 1.0) -> None:
        """Close the connection and wait until the loop released the socket, so the port can be reused.

        The wait is limited; after the timeout we just carry on. Safe to call more than once.
        """
        self.close()
        lost = self._lost
        if lost is None or lost.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(lost), timeout)
        except TimeoutError:
            _LOGGER.debug("Release of the UDP socket not confirmed within %s s", timeout)

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        if addr[0] != self._host:
            return
        self._on_message(data)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP error: %s", exc)
