import asyncio
import unittest

from samples import HOME_XML, sync_parts
from roap import protocol
from roap.transport import RoapTransport


class TransportTest(unittest.IsolatedAsyncioTestCase):
    def test_fake_encoder_matches_device_packets(self):
        # header and trailer of a full part as recorded from the device (512 B of data)
        first = sync_parts(HOME_XML)[0]
        header = "08 02 22 96 04 08 03 22 91 04 08 05 1a 02 38 00 20 01 42 80 04"
        self.assertEqual(first[:21], bytes.fromhex(header))
        self.assertEqual(first[21:533], HOME_XML[:512])
        self.assertEqual(first[533:], bytes.fromhex("48 80 04 50") + protocol._varint(len(HOME_XML)))

    def test_only_device_ip_is_accepted(self):
        received = []
        transport = RoapTransport("192.0.2.169", 9741, received.append)
        transport.datagram_received(b"other", ("192.0.2.50", 9741))
        transport.datagram_received(b"ours", ("192.0.2.169", 9741))
        self.assertEqual(received, [b"ours"])

    async def test_port_fallback(self):
        loop = asyncio.get_running_loop()
        blocker, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0))
        busy = blocker.get_extra_info("sockname")[1]
        transport = RoapTransport("127.0.0.1", 9741, lambda data: None)
        try:
            with self.assertLogs("roap.transport", level="WARNING"):
                port = await transport.open(busy, "127.0.0.1")
            self.assertNotEqual(port, busy)
        finally:
            transport.close()
            blocker.close()

    async def test_aclose_twice_is_safe(self):
        transport = RoapTransport("127.0.0.1", 9741, lambda data: None)
        await transport.open(0, "127.0.0.1")
        await transport.aclose()
        await transport.aclose()
        with self.assertRaises(ConnectionError):
            transport.send(b"x")

    async def test_aclose_without_open(self):
        await RoapTransport("127.0.0.1", 9741, lambda data: None).aclose()

    async def test_send_when_closed(self):
        transport = RoapTransport("127.0.0.1", 9741, lambda data: None)
        with self.assertRaises(ConnectionError):
            transport.send(b"x")


if __name__ == "__main__":
    unittest.main()
