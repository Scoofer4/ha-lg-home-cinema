import asyncio
import struct
import unittest
import zlib
from unittest import mock

from samples import DEVICE_MAC, DISCOVERY_REPLY
from roap import discovery
from roap.discovery import encode_request, parse_response


class _Responder(asyncio.DatagramProtocol):
    """Answers a valid request with a reply of a device."""

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        crc, version, length = struct.unpack(">IBI", data[:9])
        if version == 1 and zlib.crc32(data[9:]) == crc and b"_lg_roap" in data:
            self.transport.sendto(DISCOVERY_REPLY, addr)


class DiscoveryTest(unittest.IsolatedAsyncioTestCase):
    def test_request_layout(self):
        request = encode_request("02:00:00:00:00:01")
        self.assertEqual(len(request), 49)
        crc, version, length = struct.unpack(">IBI", request[:9])
        self.assertEqual((version, length), (1, 40))
        self.assertEqual(crc, zlib.crc32(request[9:]))
        self.assertEqual(request[9:26], b"02:00:00:00:00:01")
        self.assertIn(b"\x00\x00\x00\x08_lg_roap", request)
        self.assertTrue(request.endswith(b"\x00\x00\x00\x07android"))

    def test_invalid_mac(self):
        with self.assertRaises(ValueError):
            encode_request("nonsense")

    def test_parse_captured_reply(self):
        info = parse_response(DISCOVERY_REPLY, "192.0.2.169")
        self.assertEqual(info.mac, DEVICE_MAC)
        self.assertEqual(info.model, "av.bh.15y")
        self.assertEqual(info.port, 9741)
        self.assertEqual(info.host, "192.0.2.169")

    def test_bad_crc_and_garbage(self):
        data = bytearray(DISCOVERY_REPLY)
        data[20] ^= 0xFF
        self.assertIsNone(parse_response(bytes(data), "h"))
        self.assertIsNone(parse_response(b"abc", "h"))

    def test_own_request_is_not_a_reply(self):
        self.assertIsNone(parse_response(encode_request(), "h"))

    async def test_probe_loopback(self):
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(_Responder, local_addr=("127.0.0.1", 0))
        port = transport.get_extra_info("sockname")[1]
        try:
            info = await discovery.probe("127.0.0.1", 0.3, port=port, bind_host="127.0.0.1")
        finally:
            transport.close()
        self.assertEqual(info.mac, DEVICE_MAC)
        self.assertEqual(info.host, "127.0.0.1")

    def _rebuild(self, mutate, version=1):
        payload = bytearray(DISCOVERY_REPLY[9:])
        mutate(payload)
        payload = bytes(payload)
        return struct.pack(">IBI", zlib.crc32(payload), version, len(payload)) + payload

    def test_parse_rejects_malformed_replies(self):
        def long_model(payload):
            index = payload.find(b"\x00\x00\x00\x08_lg_roap") + 12
            payload[index:index + 4] = struct.pack(">I", 65)

        def zero_port(payload):
            payload[-4:] = struct.pack(">I", 0)

        self.assertIsNone(parse_response(self._rebuild(long_model), "h"))
        self.assertIsNone(parse_response(self._rebuild(zero_port), "h"))
        self.assertIsNone(parse_response(self._rebuild(lambda p: None, version=2), "h"))
        self.assertIsNone(parse_response(DISCOVERY_REPLY[:30], "h"))
        self.assertIsNotNone(parse_response(self._rebuild(lambda p: None), "h"))  # checks the helper itself

    async def test_network_errors_are_swallowed(self):
        loop = asyncio.get_running_loop()
        with mock.patch.object(loop, "create_datagram_endpoint", side_effect=OSError("bind")):
            self.assertEqual(await discovery.discover(0.1, bind_host="127.0.0.1"), [])
            self.assertIsNone(await discovery.probe("127.0.0.1", 0.1, bind_host="127.0.0.1"))


if __name__ == "__main__":
    unittest.main()
