import time
import unittest

from samples import CP_LIST_PARTS, CP_LIST_XML, EXTSPK, HOME_PARTS, HOME_XML, RADIO_XML
from roap import protocol
from roap.protocol import DemandResponse
from roap.sync_xml import MAX_VALUE_LEN, ChunkAssembler, SyncInfo, parse_sync_status


def home_parts():
    return [protocol.decode(part) for part in HOME_PARTS]


class ParseTest(unittest.TestCase):
    def test_radio(self):
        info = parse_sync_status(RADIO_XML.decode("utf-8"))
        self.assertEqual(info.view, "radio")
        self.assertEqual(
            info.values,
            {"freq": "88.20", "band": "FM", "preset": "PR01", "stereo": "mono", "station": "PS NONE"},
        )
        self.assertEqual(info.items, ())

    def test_home(self):
        info = parse_sync_status(HOME_XML.decode("utf-8"))
        self.assertEqual(info.view, "home")
        self.assertEqual(info.values["numOfContents"], "6")
        self.assertEqual(len(info.items), 6)
        self.assertEqual(info.items[0], "Server A")
        self.assertEqual(info.items[1], "Server B: Media")

    def test_comments_ignored(self):
        xml = "<!-- <type>radio</type> --><type>home</type>"
        self.assertEqual(parse_sync_status(xml).view, "home")

    def test_entities_unescaped(self):
        xml = "<type>playback</type><basicInformation><title>Rock &amp; Roll</title></basicInformation>"
        self.assertEqual(parse_sync_status(xml).values["title"], "Rock & Roll")

    def test_garbage(self):
        info = parse_sync_status("nonsense <<<")
        self.assertEqual((info.view, info.values, info.items), ("", {}, ()))

    def test_unclosed_comment_drops_rest(self):
        info = parse_sync_status("<type>home</type><!-- <type>radio</type>")
        self.assertEqual(info.view, "home")

    def test_hostile_input_is_linear(self):
        cases = {
            "comments": "<!--" * 16000,
            "items": "<itemList>" + "<item>" * 10000 + "</itemList>",
            "lists": "<itemList>" * 6000,
            "basic": "<basicInformation>" * 3600,
        }
        for name, xml in cases.items():
            with self.subTest(name):
                start = time.monotonic()
                info = parse_sync_status(xml)
                self.assertLess(time.monotonic() - start, 1.0)
                self.assertIsInstance(info, SyncInfo)


class AssemblerTest(unittest.TestCase):
    def test_home_four_parts(self):
        asm = ChunkAssembler()
        results = [asm.add(part) for part in home_parts()]
        self.assertEqual(results[:3], [None, None, None])
        self.assertEqual(len(results[3]), len(HOME_XML))
        info = parse_sync_status(results[3].decode("utf-8"))
        self.assertEqual(info.view, "home")
        self.assertEqual(len(info.items), 6)

    def test_cp_list_two_parts(self):
        asm = ChunkAssembler()
        first = asm.add(protocol.decode(CP_LIST_PARTS[0]))
        data = asm.add(protocol.decode(CP_LIST_PARTS[1]))
        self.assertIsNone(first)
        self.assertEqual(len(data), len(CP_LIST_XML))
        self.assertEqual(data, CP_LIST_XML)

    def test_single_part(self):
        data = ChunkAssembler().add(protocol.decode(EXTSPK))
        self.assertEqual(data, b"<extspkList><mute>0</mute></extspkList>")

    def test_timeout_drops_incomplete(self):
        now = [0.0]
        asm = ChunkAssembler(timeout=2.0, clock=lambda: now[0])
        parts = home_parts()
        asm.add(parts[0])
        now[0] = 2.5
        self.assertEqual([asm.add(p) for p in parts[1:]], [None, None, None])

    def test_out_of_order_dropped(self):
        asm = ChunkAssembler()
        p1, p2, p3, p4 = home_parts()
        self.assertEqual([asm.add(p) for p in (p1, p3, p2, p4)], [None, None, None, None])

    def test_restart_with_part_one(self):
        asm = ChunkAssembler()
        p1, p2, p3, p4 = home_parts()
        asm.add(p1)
        asm.add(p2)
        results = [asm.add(p) for p in (p1, p2, p3, p4)]
        self.assertEqual(len(results[3]), len(HOME_XML))

    def test_too_large_rejected(self):
        huge = DemandResponse(5, {}, 1, b"x", 10**6, None)
        self.assertIsNone(ChunkAssembler().add(huge))


class LengthLimitTest(unittest.TestCase):
    def test_long_values_and_item_names_are_truncated(self):
        long = "x" * 1000
        xml = (
            f"<syncStatus><type>playback</type><basicInformation><title>{long}</title>"
            f"<artist>ok</artist></basicInformation>"
            f"<itemList><item><name>{long}</name></item><item><name>short</name></item></itemList></syncStatus>"
        )
        info = parse_sync_status(xml)
        self.assertEqual(len(info.values["title"]), MAX_VALUE_LEN)
        self.assertEqual(info.values["artist"], "ok")
        self.assertEqual(len(info.items[0]), MAX_VALUE_LEN)
        self.assertEqual(info.items[1], "short")
        self.assertEqual(MAX_VALUE_LEN, 255)


if __name__ == "__main__":
    unittest.main()
