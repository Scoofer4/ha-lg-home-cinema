import unittest

import _util  # noqa: F401
from roap import state as st
from roap.state import DeviceState, apply_playback, apply_sync, player_state
from roap.sync_xml import SyncInfo

RADIO = SyncInfo(
    "radio",
    {"freq": "88.20", "band": "FM", "preset": "PR01", "stereo": "mono", "station": "PS NONE"},
)
HOME = SyncInfo("home", {"numOfContents": "6"}, ("Server A",))


def state_with(**kwargs):
    state = DeviceState(available=True)
    for key, value in kwargs.items():
        setattr(state, key, value)
    return state


class ApplySyncTest(unittest.TestCase):
    def test_radio(self):
        state = DeviceState()
        apply_sync(state, RADIO, own_action=False, event_driven=False)
        self.assertTrue(state.available)
        self.assertEqual((state.view, state.source, state.source_certain), ("radio", st.SOURCE_FM, True))
        self.assertEqual(state.radio["freq"], "88.20")
        self.assertEqual(player_state(state), "playing")

    def test_home(self):
        state = DeviceState()
        apply_sync(state, HOME, own_action=False, event_driven=False)
        self.assertEqual((state.view, state.source), ("home", st.SOURCE_HOME))
        self.assertEqual(player_state(state), "on")

    def test_remote_change_to_external_is_uncertain(self):
        state = state_with(view="radio", source=st.SOURCE_FM, source_certain=True, radio={"freq": "88.20"})
        apply_sync(state, None, own_action=False, event_driven=True)
        self.assertEqual((state.view, state.source, state.source_certain), ("external", st.SOURCE_EXTERNAL, False))
        self.assertEqual(state.radio, {})
        self.assertEqual(player_state(state), "on")

    def test_own_action_keeps_known_external_source(self):
        state = state_with(view="external", source=st.SOURCE_OPTICAL, source_certain=True)
        apply_sync(state, None, own_action=True, event_driven=True)
        self.assertEqual((state.source, state.source_certain), (st.SOURCE_OPTICAL, True))

    def test_own_action_from_radio_becomes_external(self):
        state = state_with(view="radio", source=st.SOURCE_FM, source_certain=True)
        apply_sync(state, None, own_action=True, event_driven=True)
        self.assertEqual((state.source, state.source_certain), (st.SOURCE_EXTERNAL, False))

    def test_keepalive_keeps_known_external_source(self):
        state = state_with(view="external", source=st.SOURCE_BT, source_certain=True)
        apply_sync(state, None, own_action=False, event_driven=False)
        self.assertEqual((state.source, state.source_certain), (st.SOURCE_BT, True))

    def test_remote_event_on_known_external_becomes_uncertain(self):
        state = state_with(view="external", source=st.SOURCE_OPTICAL, source_certain=True)
        apply_sync(state, None, own_action=False, event_driven=True)
        self.assertEqual((state.source, state.source_certain), (st.SOURCE_EXTERNAL, False))

    def test_playback_view(self):
        state = DeviceState()
        info = SyncInfo("playback", {"title": "Song", "artist": "Band", "totalTime": "00:03:25"})
        apply_sync(state, info, own_action=False, event_driven=True)
        self.assertEqual(state.view, "playback")
        self.assertEqual(state.source, st.SOURCE_HOME)
        self.assertEqual(state.media["title"], "Song")
        self.assertEqual(player_state(state), "playing")

    def test_app_view(self):
        state = DeviceState()
        apply_sync(state, SyncInfo(st.VIEW_APP), own_action=False, event_driven=True)
        self.assertEqual(player_state(state), "on")
        self.assertEqual(state.source, st.SOURCE_HOME)

    def test_empty_info_keeps_state(self):
        state = DeviceState()
        apply_sync(state, RADIO, own_action=False, event_driven=False)
        apply_sync(state, SyncInfo(""), own_action=False, event_driven=True)
        self.assertEqual((state.view, state.source, state.source_certain), ("radio", st.SOURCE_FM, True))
        self.assertEqual(state.radio["freq"], "88.20")
        self.assertEqual(player_state(state), "playing")

    def test_empty_view_with_values_is_playback(self):
        state = DeviceState()
        apply_sync(state, SyncInfo("", {st.MEDIA_KEYS[0]: "x"}), own_action=False, event_driven=False)
        self.assertEqual(state.view, "playback")


class PlaybackTest(unittest.TestCase):
    def test_pause_and_repeat(self):
        state = state_with(view="playback", playback="playing")
        self.assertTrue(apply_playback(state, 4))
        self.assertEqual(player_state(state), "paused")
        self.assertFalse(apply_playback(state, 4))
        self.assertFalse(apply_playback(state, 0))

    def test_stopped_is_on(self):
        state = state_with(view="playback", playback="playing")
        apply_playback(state, 3)
        self.assertEqual(player_state(state), "on")


class OffAndHelpersTest(unittest.TestCase):
    def test_off(self):
        self.assertEqual(player_state(DeviceState()), "off")
        state = state_with(view="radio", source=st.SOURCE_FM, muted_assumed=True, sample_rate=44100)
        state.reset()
        self.assertEqual(state, DeviceState())

    def test_radio_title(self):
        self.assertEqual(st.radio_title({"freq": "88.20", "band": "FM"}), "FM 88.20 MHz")
        self.assertEqual(st.radio_title({"freq": "88.20", "band": "FM"}, ","), "FM 88,20 MHz")
        self.assertEqual(st.radio_title({"freq": "1035", "band": "AM"}), "AM 1035 kHz")
        self.assertIsNone(st.radio_title({}))

    def test_radio_station(self):
        self.assertIsNone(st.radio_station({"station": "PS NONE"}))
        self.assertIsNone(st.radio_station({"station": "  "}))
        self.assertEqual(st.radio_station({"station": "CRo 2"}), "CRo 2")

    def test_parse_time(self):
        self.assertEqual(st.parse_time("00:03:25"), 205)
        self.assertEqual(st.parse_time("3:25"), 205)
        self.assertEqual(st.parse_time("245"), 245)
        for bad in ("", None, "x", "1:2:3:4", "-5"):
            self.assertIsNone(st.parse_time(bad))


class SafeCoverUrlTest(unittest.TestCase):
    HOST = "192.0.2.169"

    def test_same_host_passes(self):
        for url in (f"http://{self.HOST}/cover.jpg", f"https://{self.HOST}:8443/a/b.png?x=1", f"HTTP://{self.HOST}/x"):
            self.assertEqual(st.safe_cover_url(url, self.HOST), url)

    def test_everything_else_is_none(self):
        for url in (
            "http://192.0.2.170/cover.jpg",
            "https://example.com/cover.jpg",
            f"file://{self.HOST}/cover.jpg",
            f"ftp://{self.HOST}/cover.jpg",
            "javascript:alert(1)",
            None,
            "",
            f"http://{self.HOST}.evil/cover.jpg",
            f"http://evil.{self.HOST}/cover.jpg",
            "http://user@evil.example/cover.jpg",
            f"http://{self.HOST}@evil.example/cover.jpg",
            f"http://evil.example\\@{self.HOST}/cover.jpg",
            f"http://{self.HOST}/a b",
            "http://[::1/cover.jpg",
            "//192.0.2.169/cover.jpg",
            "/cover.jpg",
        ):
            self.assertIsNone(st.safe_cover_url(url, self.HOST), url)


if __name__ == "__main__":
    unittest.main()
