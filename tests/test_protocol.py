import unittest

from samples import CP_LIST_PARTS, CP_LIST_XML, EVENT, HOME_PARTS, HOME_XML, SP_INFO
from roap import protocol
from roap.protocol import DecodeError, DemandResponse, Event

FAIL = bytes.fromhex("0802220a0803220608051a023801")


class EncodeTest(unittest.TestCase):
    def test_key_matches_verified_packet(self):
        # verified on the device: VOLUME_UP down and up
        self.assertEqual(
            protocol.encode_key(24, protocol.ACTION_DOWN),
            bytes.fromhex("08 03 12 00 2a 08 08 01 12 04 08 18 10 02"),
        )
        self.assertEqual(
            protocol.encode_key(24, protocol.ACTION_UP),
            bytes.fromhex("08 03 12 00 2a 08 08 01 12 04 08 18 10 01"),
        )

    def test_demand_sync_status_matches_verified_packet(self):
        self.assertEqual(
            protocol.encode_demand(protocol.DEMAND_SYNC_STATUS_INFO),
            bytes.fromhex("08 01 12 00 1a 06 08 03 22 02 08 05"),
        )

    def test_varint_multi_byte(self):
        self.assertEqual(protocol._varint(300), b"\xac\x02")
        with self.assertRaises(ValueError):
            protocol._varint(-1)


class DecodeTest(unittest.TestCase):
    def test_event(self):
        msg = protocol.decode(EVENT)
        self.assertIsInstance(msg, Event)
        self.assertEqual(msg.event_type, protocol.EVENT_SYNC_STATUS)
        self.assertEqual(msg.status, {protocol.STATUS_SYNC: 1})

    def test_sp_info(self):
        msg = protocol.decode(SP_INFO)
        self.assertIsInstance(msg, DemandResponse)
        self.assertEqual(msg.demand_type, protocol.DEMAND_SP_INFO)
        self.assertEqual(msg.n_data, 44100)

    def test_fail(self):
        msg = protocol.decode(FAIL)
        self.assertEqual(msg.demand_type, protocol.DEMAND_SYNC_STATUS_INFO)
        self.assertEqual(msg.result, {protocol.RESULT_SYNC_STATUS_INFO: protocol.SYNC_INFO_FAIL})
        self.assertEqual(msg.data, b"")

    def test_sync_first_part(self):
        msg = protocol.decode(HOME_PARTS[0])
        self.assertEqual(msg.demand_type, protocol.DEMAND_SYNC_STATUS_INFO)
        self.assertEqual(msg.result, {protocol.RESULT_SYNC_STATUS_INFO: protocol.SYNC_INFO_OK})
        self.assertEqual(msg.part, 1)
        self.assertEqual(len(msg.data), 512)
        self.assertEqual(msg.total_length, len(HOME_XML))

    def test_cp_list_first_part(self):
        msg = protocol.decode(CP_LIST_PARTS[0])
        self.assertEqual(msg.demand_type, protocol.DEMAND_CP_LIST)
        self.assertEqual(msg.part, 1)
        self.assertEqual(msg.total_length, len(CP_LIST_XML))

    def test_truncated_raises(self):
        with self.assertRaises(DecodeError):
            protocol.decode(HOME_PARTS[0][:-20])

    def test_unsupported_wire_type_raises(self):
        with self.assertRaises(DecodeError):
            protocol.parse_fields(b"\x0b")

    def test_unknown_and_own_messages_are_ignored(self):
        self.assertIsNone(protocol.decode(protocol._field_varint(1, 9)))
        self.assertIsNone(protocol.decode(protocol.encode_key(24, protocol.ACTION_DOWN)))
        self.assertIsNone(protocol.decode(protocol.encode_demand(5)))


if __name__ == "__main__":
    unittest.main()
