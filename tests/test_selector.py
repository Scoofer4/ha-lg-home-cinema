import asyncio
import unittest
from unittest import mock

import _util  # noqa: F401
from roap import selector
from roap import state as st
from roap.selector import SelectorError, select_source
from roap.sync_xml import SyncInfo

# Model of the device (verified on an LHB755, the display is the truth; TV on and off).
CYCLE_TV_ON = ["FM", "BT", "LGSS", "AUX", "HOME"]
CYCLE_TV_OFF = ["FM", "BT", "LGSS", "AUX", "HOME", "OPTICAL"]
# TUNER from ARC is not verified: the model takes it as "no change".
TUNER_UNVERIFIED = frozenset({"ARC"})
STARTS = ["OPTICAL", "FM", "BT", "LGSS", "AUX", "HOME", "ARC"]
TARGETS = {
    st.SOURCE_OPTICAL: "OPTICAL",
    st.SOURCE_FM: "FM",
    st.SOURCE_BT: "BT",
    st.SOURCE_LGSS: "LGSS",
    st.SOURCE_AUX: "AUX",
    st.SOURCE_HOME: "HOME",
}
NON_HOME_TARGETS = (st.SOURCE_OPTICAL, st.SOURCE_FM, st.SOURCE_BT, st.SOURCE_LGSS, st.SOURCE_AUX)
FM_BASED_TARGETS = (st.SOURCE_FM, st.SOURCE_BT, st.SOURCE_LGSS, st.SOURCE_AUX)
STEP_TARGETS = (st.SOURCE_BT, st.SOURCE_LGSS, st.SOURCE_AUX)
OPTICAL_KEYS = ["TUNER", "OPTICAL"]
FM_KEYS = OPTICAL_KEYS + ["TUNER", "TUNER"]
EXPECTED_KEYS = {
    st.SOURCE_OPTICAL: OPTICAL_KEYS,
    st.SOURCE_FM: FM_KEYS,
    st.SOURCE_BT: FM_KEYS + ["FUNCTION"],
    st.SOURCE_LGSS: FM_KEYS + ["FUNCTION"] * 2,
    st.SOURCE_AUX: FM_KEYS + ["FUNCTION"] * 3,
    st.SOURCE_HOME: ["HOME"],
}
# Exact sequences of key presses, pauses, waits and queries with the real constants.
OPTICAL_LOG = [("press", "TUNER"), ("sleep", 2.5), ("press", "OPTICAL"), ("sleep", 2.0)]
FM_LOG = OPTICAL_LOG + [
    ("press", "TUNER"), ("sleep", 1.5),
    ("press", "TUNER"), ("sleep", 1.5),
]
STEP_LOG = [("sleep", 1.0), ("press", "FUNCTION"), ("wait", 3.0)]
EXPECTED_LOG = {
    st.SOURCE_OPTICAL: OPTICAL_LOG,
    st.SOURCE_FM: FM_LOG,
    st.SOURCE_BT: FM_LOG + STEP_LOG,
    st.SOURCE_LGSS: FM_LOG + STEP_LOG * 2,
    st.SOURCE_AUX: FM_LOG + STEP_LOG * 3,
    st.SOURCE_HOME: [("press", "HOME"), ("wait", 3.0), ("query", "home")],
}
# Timing of the model (measured): an event comes about 0.74 s after the key press; RoapDevice waits for
# 0.4 s of silence after a series of events. A query takes 0 s. The home menu loads in 1.8-8.1 s.
EVENT_AT = 0.74
DEBOUNCE = 0.4
HOME_LOADS = (1.8, 4.1, 8.1)
REMOVED_NAMES = (
    "_goto_fm", "_confirm_radio", "_poll_view", "_poll_count", "_function_after_fm", "_is_radio", "_is_external", "_now",
    "RADIO_MIN_AGE", "RADIO_CONFIRM_TIMEOUT", "MAX_FM_STEPS", "EXTERNAL_CONFIRM_TIMEOUT", "VIEW_POLL_INTERVAL",
    "REQUIRE_STEP_EVENT", "_POLL_COUNT_INTERVAL", "ANCHOR_KEY", "MAX_FUNCTION_STEPS",
)


class Clock:
    """Virtual time: pauses of the selector and waits of the model move it, nothing really waits."""

    def __init__(self):
        self.t = 0.0
        self.io = None  # the last created FakeIO; pauses go to its log

    async def sleep(self, delay):
        self.t += max(0.0, delay)
        if self.io is not None:
            self.io.log.append(("sleep", delay))


CLOCK = Clock()


def _view_name(name):
    if name == "FM":
        return "radio"
    if name == "HOME":
        return "home"
    return "external"  # external input, ARC and a diverged report (SYNC_STATUS_INFO_FAIL)


class FakeIO:
    """Model of the device in the virtual time of CLOCK (no network).

    `actual` is what the display shows, `reported` is what the device reports in SYNC_STATUS_INFO.
    OPTICAL switches to optical, but on the optical input it opens the home menu (`menu_opened`). TUNER switches
    to FM from everywhere except ARC (not verified, no change). FUNCTION goes round the cycle (it depends on
    the TV), and from optical to FM. HOME opens the menu, which loads `home_load` seconds after the key press.
    Events: FUNCTION and HOME always (`event_at` seconds after the key press), with an updated report; OPTICAL only
    from the home menu and on the optical input, TUNER only from Bluetooth and the home menu. Else the key is silent: the report stays stale until an event.
    `pc_signal`: after a silent key the report is off for good (`diverged`): a query returns FAIL (external input)
    even on FM, and FUNCTION still sends an event; only HOME repairs it (or ARC: the start "ARC" is not diverged).
    Faults: `lose_optical`, `lose_tuner`, `lose_function` = which key presses (from 1) get lost in the network;
    `events=False` = keys without events; `responsive=False` = no answer to a query.
    """

    def __init__(self, start="OPTICAL", *, tv_on=True, pc_signal=False, event_at=EVENT_AT, home_load=0.0,
                 events=True, responsive=True, lose_optical=(), lose_tuner=(), lose_function=()):
        self.actual = start
        self.reported = start
        self.tv_on = tv_on
        self.pc_signal = pc_signal
        self.diverged = False
        self.event_at = event_at
        self.home_load = home_load
        self.events = events
        self.responsive = responsive
        self.lost = {
            "OPTICAL": frozenset(lose_optical),
            "TUNER": frozenset(lose_tuner),
            "FUNCTION": frozenset(lose_function),
        }
        self.counts = {}
        self.menu_opened = False  # by a key other than HOME
        self.pressed = []
        self.wait_timeouts = []
        self.queries = 0
        self.log = []
        self._event = False
        self._pressed_at = CLOCK.t
        self._menu_at = float("-inf")
        self._before_menu = start
        CLOCK.io = self

    def _after_key(self, *, event):
        """A silent key leaves the report stale (or diverged with `pc_signal`); else an event and an update."""
        if not event:
            if self.pc_signal:
                self.diverged = True  # for good, until HOME
            return
        self._event = self.events
        if not self.diverged:
            self.reported = self.actual

    async def press(self, name):
        self.pressed.append(name)
        self.log.append(("press", name))
        self._event = False  # the series of the previous key is over
        self._pressed_at = CLOCK.t
        count = self.counts[name] = self.counts.get(name, 0) + 1
        if count in self.lost.get(name, ()):
            return  # lost in the network: the device didn't get it
        before = self.actual
        if name == "OPTICAL":
            if before == "OPTICAL":  # already there: the device opens the home menu
                self.menu_opened = True
                self._open_menu()
            else:
                self.actual = "OPTICAL"
                self._after_key(event=before == "HOME")  # from the home menu with an event
        elif name == "TUNER":
            if before not in TUNER_UNVERIFIED:
                self.actual = "FM"
            self._after_key(event=before in ("BT", "HOME"))  # from Bluetooth and the home menu with an event
        elif name == "FUNCTION":
            cycle = CYCLE_TV_ON if self.tv_on else CYCLE_TV_OFF
            self.actual = cycle[(cycle.index(before) + 1) % len(cycle)] if before in cycle else "FM"
            self._after_key(event=True)
        elif name == "HOME":
            self._open_menu()

    def _open_menu(self):
        self._before_menu = "FAIL" if self.diverged else self.reported
        self.diverged = False  # the home menu repairs the report
        self.actual = "HOME"
        self._menu_at = CLOCK.t + self.home_load
        self._after_key(event=True)

    async def wait_view_change(self, timeout):
        self.wait_timeouts.append(timeout)
        self.log.append(("wait", timeout))
        await asyncio.sleep(0)  # gives way to the event loop, so wait_for in a test can stop an endless loop
        if self._event:
            arrive = self._pressed_at + self.event_at
            if arrive <= CLOCK.t + timeout:
                self._event = False  # the series of events is used up
                CLOCK.t = max(CLOCK.t, arrive + DEBOUNCE)
                return True
        CLOCK.t += max(0.0, timeout)
        return False

    async def query_view(self):
        self.queries += 1
        if not self.responsive:
            self.log.append(("query", None))
            return False, None
        if self.diverged:
            shown = "FAIL"
        elif self.reported == "HOME" and CLOCK.t < self._menu_at:
            shown = self._before_menu  # the menu is still loading
        else:
            shown = self.reported
        self.log.append(("query", _view_name(shown)))
        if shown == "FM":
            return True, SyncInfo("radio", {"freq": "88.20", "band": "FM"})
        if shown == "HOME":
            return True, SyncInfo("home")
        return True, None


async def _view(io):
    answered, info = await io.query_view()
    assert answered
    return _view_name("FM" if info is not None and info.view == "radio" else "HOME" if info is not None else "")


class SelectorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # virtual time: real constants of the pauses, nothing waits
        CLOCK.t = 0.0
        CLOCK.io = None
        patcher = mock.patch.object(selector, "asyncio", mock.Mock(sleep=CLOCK.sleep))
        patcher.start()
        self.addCleanup(patcher.stop)

    # --- constants --------------------------------------------------------------

    def test_constants(self):
        self.assertEqual(selector.ANCHOR_SETTLE, 2.5)
        self.assertEqual(selector.OPTICAL_SETTLE, 2.0)
        self.assertEqual(selector.TUNER_SETTLE, 1.5)
        self.assertEqual(selector.STEP_GAP, 1.0)
        self.assertEqual(selector.STEP_TIMEOUT, 3.0)
        self.assertEqual(selector.HOME_TIMEOUT, 12.0)
        self.assertGreater(selector.HOME_TIMEOUT, max(HOME_LOADS))
        self.assertEqual(selector.FUNCTION_AFTER_FM, {st.SOURCE_BT: 1, st.SOURCE_LGSS: 2, st.SOURCE_AUX: 3})
        for name in REMOVED_NAMES:
            self.assertFalse(hasattr(selector, name), name)

    # --- the model itself ---------------------------------------------------------

    async def test_model_transitions(self):
        for tv_on in (True, False):
            for start in STARTS:
                with self.subTest(key="OPTICAL", start=start, tv_on=tv_on):
                    io = FakeIO(start, tv_on=tv_on)
                    await io.press("OPTICAL")
                    self.assertEqual(io.actual, "HOME" if start == "OPTICAL" else "OPTICAL")
                with self.subTest(key="TUNER", start=start, tv_on=tv_on):
                    io = FakeIO(start, tv_on=tv_on)
                    await io.press("TUNER")
                    self.assertEqual(io.actual, start if start in TUNER_UNVERIFIED else "FM")
        cycles = {
            True: ["OPTICAL", "FM", "BT", "LGSS", "AUX", "HOME", "FM"],
            False: ["OPTICAL", "FM", "BT", "LGSS", "AUX", "HOME", "OPTICAL", "FM"],
        }
        for tv_on, expected in cycles.items():
            with self.subTest(key="FUNCTION", tv_on=tv_on):
                io = FakeIO("OPTICAL", tv_on=tv_on)
                seen = [io.actual]
                for _ in expected[1:]:
                    await io.press("FUNCTION")
                    seen.append(io.actual)
                self.assertEqual(seen, expected)

    async def test_model_pc_signal(self):
        # with a signal on the optical input: FAIL after a silent key, FUNCTION sends events, HOME repairs it
        io = FakeIO("FM", pc_signal=True)
        self.assertEqual(await _view(io), "radio")
        await io.press("OPTICAL")
        await io.press("TUNER")
        self.assertEqual((io.actual, await _view(io)), ("FM", "external"))
        await io.press("FUNCTION")
        self.assertTrue(await io.wait_view_change(3.0))
        self.assertEqual((io.actual, await _view(io)), ("BT", "external"))
        await io.press("TUNER")
        await io.press("FUNCTION")
        self.assertEqual((io.actual, await _view(io)), ("BT", "external"))
        await io.press("HOME")
        await io.wait_view_change(3.0)
        self.assertEqual((io.actual, await _view(io)), ("HOME", "home"))
        # without the signal: a silent key leaves a stale report only until the next event
        io = FakeIO("FM")
        await io.press("OPTICAL")
        self.assertEqual((io.actual, await _view(io)), ("OPTICAL", "radio"))
        await io.press("FUNCTION")
        self.assertEqual((io.actual, await _view(io)), ("FM", "radio"))
        await io.press("FUNCTION")
        self.assertEqual((io.actual, await _view(io)), ("BT", "external"))

    # --- matrix target x start x TV x pc_signal --------------------------------------

    async def test_matrix_target_start_tv_pc_signal(self):
        for source, name in TARGETS.items():
            for start in STARTS:
                for tv_on in (True, False):
                    for pc_signal in (False, True):
                        with self.subTest(source=source, start=start, tv_on=tv_on, pc_signal=pc_signal):
                            io = FakeIO(start, tv_on=tv_on, pc_signal=pc_signal)
                            info = await select_source(io, source)
                            self.assertEqual(io.actual, name)
                            self.assertEqual(io.pressed, EXPECTED_KEYS[source])
                            self.assertEqual(io.log, EXPECTED_LOG[source])
                            if source == st.SOURCE_HOME:
                                self.assertEqual(info.view, "home")
                            else:
                                self.assertIsNone(info)
                                self.assertEqual(io.queries, 0)

    async def test_no_selection_opens_the_home_menu(self):
        # a real error: OPTICAL on the optical input opened the home menu, and that switched on the TV
        for source in NON_HOME_TARGETS:
            for start in STARTS:
                for tv_on in (True, False):
                    for pc_signal in (False, True):
                        with self.subTest(source=source, start=start, tv_on=tv_on, pc_signal=pc_signal):
                            io = FakeIO(start, tv_on=tv_on, pc_signal=pc_signal)
                            for _ in range(2):  # the second time from the target itself
                                await select_source(io, source)
                                self.assertFalse(io.menu_opened)
                                self.assertEqual(io.actual, TARGETS[source])

    async def test_pc_signal_reaches_target(self):
        # a real error: with a signal on the optical input the device reports FAIL for good after a silent key;
        # selecting FM, Bluetooth, LG Sound Sync and AUX must still end on the target
        for source in FM_BASED_TARGETS:
            for start in STARTS:
                for tv_on in (True, False):
                    with self.subTest(source=source, start=start, tv_on=tv_on):
                        io = FakeIO(start, tv_on=tv_on, pc_signal=True)
                        try:
                            await select_source(io, source)
                        except SelectorError as err:
                            self.fail(f"{source} from {start}: error {err}, display {io.actual}")
                        self.assertEqual(io.actual, TARGETS[source])
                        self.assertTrue(io.diverged)  # precondition: the report diverged

    async def test_durations_virtual_time(self):
        # duration of a selection (README) without key_gap: pauses from the constants, event after 0.74 s
        # and 0.4 s of silence after each FUNCTION
        expected = {
            st.SOURCE_OPTICAL: 4.5, st.SOURCE_FM: 7.5, st.SOURCE_BT: 9.64, st.SOURCE_LGSS: 11.78, st.SOURCE_AUX: 13.92,
        }
        for source, duration in expected.items():
            with self.subTest(source):
                CLOCK.t = 0.0
                await select_source(FakeIO("AUX", pc_signal=True), source)
                self.assertAlmostEqual(CLOCK.t, duration)
        for load, duration in ((1.8, 4.14), (4.1, 4.14), (8.1, 10.14)):
            with self.subTest(home_load=load):
                CLOCK.t = 0.0
                await select_source(FakeIO("AUX", home_load=load), st.SOURCE_HOME)
                self.assertAlmostEqual(CLOCK.t, duration)

    # --- no verification by the state --------------------------------------------------

    async def test_non_home_targets_never_query(self):
        # only the home menu is verified: other selections work even when the device answers nothing
        for source in NON_HOME_TARGETS:
            for pc_signal in (False, True):
                with self.subTest(source=source, pc_signal=pc_signal):
                    io = FakeIO("BT", pc_signal=pc_signal, responsive=False)
                    self.assertIsNone(await select_source(io, source))
                    self.assertEqual(io.actual, TARGETS[source])
                    self.assertEqual(io.queries, 0)

    async def test_lost_keys_not_detected_known_limit(self):
        # known limitation (README): a silent key lost in the network is not noticed
        io = FakeIO("AUX", lose_optical={1})
        self.assertIsNone(await select_source(io, st.SOURCE_OPTICAL))
        self.assertEqual(io.actual, "FM")
        io = FakeIO("OPTICAL", lose_tuner={1})
        self.assertIsNone(await select_source(io, st.SOURCE_OPTICAL))
        self.assertEqual(io.actual, "HOME")
        io = FakeIO("AUX", lose_tuner={1, 2, 3})
        self.assertIsNone(await select_source(io, st.SOURCE_FM))
        self.assertEqual(io.actual, "OPTICAL")

    # --- faults -------------------------------------------------------------------

    async def test_lost_optical_tuner_corrects(self):
        # lost OPTICAL: TUNER switches to FM from all these starts, the result is the target
        for source in FM_BASED_TARGETS:
            for start in ("FM", "BT", "LGSS", "AUX", "OPTICAL"):
                for tv_on in (True, False):
                    for pc_signal in (False, True):
                        with self.subTest(source=source, start=start, tv_on=tv_on, pc_signal=pc_signal):
                            io = FakeIO(start, tv_on=tv_on, pc_signal=pc_signal, lose_optical={1})
                            self.assertIsNone(await select_source(io, source))
                            self.assertEqual(io.actual, TARGETS[source])
                            self.assertEqual(io.pressed, EXPECTED_KEYS[source])

    async def test_lost_one_tuner_other_corrects(self):
        # one lost TUNER: another one switches to FM, TUNER on FM does nothing
        for lost in ({1}, {2}, {3}):
            for source in FM_BASED_TARGETS:
                for start in STARTS:
                    for tv_on in (True, False):
                        for pc_signal in (False, True):
                            with self.subTest(lost=lost, source=source, start=start, tv_on=tv_on, pc_signal=pc_signal):
                                io = FakeIO(start, tv_on=tv_on, pc_signal=pc_signal, lose_tuner=lost)
                                self.assertIsNone(await select_source(io, source))
                                self.assertEqual(io.actual, TARGETS[source])
                                self.assertEqual(io.log, EXPECTED_LOG[source])

    async def test_lost_function_raises(self):
        # FUNCTION step without an event = a lost key press: an error, no more key presses, no query
        for source in STEP_TARGETS:
            for n in range(1, selector.FUNCTION_AFTER_FM[source] + 1):
                for start in ("FM", "AUX", "HOME"):
                    for tv_on in (True, False):
                        for pc_signal in (False, True):
                            with self.subTest(source=source, n=n, start=start, tv_on=tv_on, pc_signal=pc_signal):
                                io = FakeIO(start, tv_on=tv_on, pc_signal=pc_signal, lose_function={n})
                                with self.assertRaises(SelectorError) as ctx:
                                    await select_source(io, source)
                                self.assertIn("without an event", str(ctx.exception))
                                self.assertEqual(io.pressed, FM_KEYS + ["FUNCTION"] * n)
                                self.assertEqual(io.queries, 0)

    async def test_function_without_event_raises(self):
        # FUNCTION works but no event comes: the selection ends with an error after the first step
        for source in STEP_TARGETS:
            with self.subTest(source):
                io = FakeIO("AUX", events=False)
                with self.assertRaises(SelectorError) as ctx:
                    await select_source(io, source)
                self.assertIn("without an event", str(ctx.exception))
                self.assertEqual(io.pressed, FM_KEYS + ["FUNCTION"])
                self.assertEqual(io.wait_timeouts, [selector.STEP_TIMEOUT])

    async def test_home_and_input_never_pressed(self):
        # HOME only for the home menu (it can switch the TV on), INPUT never: the whole matrix, with faults
        faults = (
            {}, {"lose_optical": {1}}, {"lose_tuner": {1}}, {"lose_tuner": {1, 2, 3}}, {"lose_function": {1}},
            {"lose_function": {2}}, {"lose_function": {3}}, {"events": False}, {"responsive": False},
            {"lose_optical": {1}, "lose_tuner": {1, 2, 3}}, {"home_load": 99.0},
        )
        for source in st.SOURCES:
            for start in STARTS:
                for tv_on in (True, False):
                    for pc_signal in (False, True):
                        for fault in faults:
                            io = FakeIO(start, tv_on=tv_on, pc_signal=pc_signal, **fault)
                            try:
                                await select_source(io, source)
                            except SelectorError:
                                pass
                            case = (source, start, tv_on, pc_signal, fault)
                            self.assertNotIn("INPUT", io.pressed, case)
                            self.assertLessEqual(len(io.pressed), len(EXPECTED_KEYS[source]), case)
                            if source == st.SOURCE_HOME:
                                self.assertEqual(io.pressed, ["HOME"], case)
                            else:
                                self.assertNotIn("HOME", io.pressed, case)
                                self.assertEqual(io.queries, 0, case)

    # --- home menu ------------------------------------------------------------------

    async def test_home_direct(self):
        io = FakeIO()
        info = await select_source(io, st.SOURCE_HOME)
        self.assertEqual(info.view, "home")
        self.assertEqual(io.pressed, ["HOME"])

    async def test_home_menu_load_times(self):
        # the menu loads in 1.8-8.1 s from all starts; HOME repairs a diverged report
        for load in HOME_LOADS:
            for start in STARTS:
                for pc_signal in (False, True):
                    with self.subTest(load=load, start=start, pc_signal=pc_signal):
                        io = FakeIO(start, home_load=load, pc_signal=pc_signal)
                        io.diverged = pc_signal
                        info = await select_source(io, st.SOURCE_HOME)
                        self.assertEqual(info.view, "home")
                        self.assertEqual(io.pressed, ["HOME"])
                        self.assertTrue(all(t <= selector.STEP_TIMEOUT for t in io.wait_timeouts))
                        self.assertLessEqual(sum(io.wait_timeouts), selector.HOME_TIMEOUT)

    async def test_home_menu_after_8_1_s(self):
        # the longest measured load (8.1 s) fits into HOME_TIMEOUT
        io = FakeIO("OPTICAL", home_load=8.1)
        info = await select_source(io, st.SOURCE_HOME)
        self.assertEqual(info.view, "home")
        self.assertEqual(io.wait_timeouts, [3.0, 3.0, 3.0, 3.0])
        self.assertEqual([entry for entry in io.log if entry[0] == "query"], [("query", "external")] * 3 + [("query", "home")])
        self.assertAlmostEqual(CLOCK.t, 10.14)

    async def test_home_slow_menu(self):
        io = FakeIO("OPTICAL", home_load=2.0)
        info = await select_source(io, st.SOURCE_HOME)
        self.assertEqual(info.view, "home")
        self.assertEqual(io.pressed, ["HOME"])
        self.assertEqual(io.wait_timeouts, [3.0, 3.0])

    async def test_home_menu_never_appears(self):
        io = FakeIO("OPTICAL", home_load=99.0)
        with self.assertRaises(SelectorError) as ctx:
            await select_source(io, st.SOURCE_HOME)
        self.assertIn("does not show the menu", str(ctx.exception))
        self.assertEqual(io.pressed, ["HOME"])
        self.assertEqual(sum(io.wait_timeouts), selector.HOME_TIMEOUT)
        self.assertTrue(all(t <= selector.STEP_TIMEOUT for t in io.wait_timeouts))

    async def test_home_unresponsive_while_waiting(self):
        io = FakeIO("OPTICAL", home_load=2.0, responsive=False)
        with self.assertRaises(SelectorError) as ctx:
            await select_source(io, st.SOURCE_HOME)
        self.assertIn("did not answer", str(ctx.exception))
        self.assertEqual(io.pressed, ["HOME"])

    async def test_home_already_in_menu(self):
        io = FakeIO("HOME")
        info = await select_source(io, st.SOURCE_HOME)
        self.assertEqual(info.view, "home")
        self.assertEqual(io.pressed, ["HOME"])
        self.assertEqual(io.wait_timeouts, [selector.STEP_TIMEOUT])

    async def test_zero_constants_never_loop_forever(self):
        base = dict(ANCHOR_SETTLE=0, OPTICAL_SETTLE=0, TUNER_SETTLE=0, STEP_GAP=0)
        cases = (
            dict(base, STEP_TIMEOUT=0, HOME_TIMEOUT=12.0),
            dict(base, STEP_TIMEOUT=-1.0, HOME_TIMEOUT=12.0),
            dict(base, STEP_TIMEOUT=0, HOME_TIMEOUT=0),
            dict(base, STEP_TIMEOUT=3.0, HOME_TIMEOUT=-1.0),
        )
        for consts in cases:
            for source in st.SOURCES:
                for kwargs in ({"home_load": 99.0}, {"events": False}):
                    with self.subTest(consts=consts, source=source, kwargs=kwargs):
                        io = FakeIO("OPTICAL", **kwargs)
                        with mock.patch.multiple(selector, **consts):
                            try:
                                await asyncio.wait_for(select_source(io, source), 2.0)
                            except SelectorError:
                                pass
                        self.assertLessEqual(io.queries, 1)
                        self.assertLessEqual(len(io.pressed), len(EXPECTED_KEYS[source]))

    async def test_unknown_source(self):
        io = FakeIO()
        with self.assertRaises(ValueError):
            await select_source(io, "ARC")
        self.assertEqual(io.pressed, [])


if __name__ == "__main__":
    unittest.main()
