import asyncio
import socket
import time
import unittest
from unittest import mock

from _util import wait_until
from fake_lhb import EVENT, FakeLhb, sync_parts
from samples import HOME_XML, SP_INFO
from roap import device as device_module
from roap import protocol
from roap import selector
from roap import state as st
from roap.device import RoapDevice, query_once
from roap.keys import KEYS
from roap.selector import SelectorError
from roap.state import player_state


class DeviceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # shorter pauses of the source selection (localhost answers at once)
        self.patches = [
            mock.patch.object(selector, "STEP_TIMEOUT", 0.3),
            mock.patch.object(selector, "ANCHOR_SETTLE", 0.05),
            mock.patch.object(selector, "OPTICAL_SETTLE", 0.05),
            mock.patch.object(selector, "TUNER_SETTLE", 0.05),
            mock.patch.object(selector, "STEP_GAP", 0.05),
        ]
        for patcher in self.patches:
            patcher.start()
        self.devices = []
        self.fakes = []

    async def asyncTearDown(self):
        for device in self.devices:
            await device.stop()
        for fake in self.fakes:
            fake.close()
        for patcher in self.patches:
            patcher.stop()

    async def make(self, view="FM", *, keepalive=0.2, external_source=None, restored=None, reported=None, **fake_kwargs):
        fake = FakeLhb(view, **fake_kwargs)
        if reported is not None:
            fake.reported = reported
        await fake.start()
        self.fakes.append(fake)
        device = RoapDevice(
            "127.0.0.1",
            device_port=fake.port,
            local_port=0,
            bind_host="127.0.0.1",
            keepalive=keepalive,
            debounce=0.05,
            response_timeout=0.3,
            key_gap=0.0,
            confirm_interval=0.1,
            external_source=external_source,
        )
        self.devices.append(device)
        device.restore_source(restored)
        self.calls = 0

        def count():
            self.calls += 1

        device.add_listener(count)
        await device.start()
        return fake, device

    async def test_initial_check_reads_radio_and_sample_rate(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.view == "radio" and device.state.sample_rate == 44100)
        self.assertEqual(device.state.source, st.SOURCE_FM)
        self.assertEqual(device.state.radio["freq"], "88.20")
        self.assertEqual(player_state(device.state), "playing")

    async def test_home_view_from_four_parts(self):
        fake, device = await self.make("HOME")
        await wait_until(lambda: device.state.view == "home")
        self.assertEqual(device.state.source, st.SOURCE_HOME)

    async def test_press_sends_down_and_up(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        await device.press("VOLUME_UP")
        await wait_until(lambda: (24, 1) in fake.keys)
        self.assertEqual([k for k in fake.keys if k[0] == 24], [(24, 2), (24, 1)])

    async def test_forbidden_key_not_sent(self):
        fake, device = await self.make("FM")
        with self.assertRaises(ValueError):
            await device.press("INPUT")
        await asyncio.sleep(0.1)
        self.assertEqual(fake.keys, [])

    async def test_remote_change_to_optical_is_external(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.view == "radio")
        fake.remote_change("OPTICAL")
        await wait_until(lambda: device.state.view == "external")
        self.assertEqual((device.state.source, device.state.source_certain), (st.SOURCE_EXTERNAL, False))
        self.assertEqual(player_state(device.state), "on")

    async def test_select_optical(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        await device.select_source(st.SOURCE_OPTICAL)
        self.assertEqual(fake.downs(), [KEYS["TUNER"], KEYS["OPTICAL"]])
        self.assertEqual((fake.actual, fake.reported), ("OPTICAL", "FM"))  # silent keys
        self.assertEqual((device.state.source, device.state.source_certain), (st.SOURCE_OPTICAL, True))
        await asyncio.sleep(0.5)  # periodic checks (the device reports a stale radio) don't change the source
        self.assertEqual(device.state.source, st.SOURCE_OPTICAL)

    async def test_select_optical_when_already_on_it(self):
        # OPTICAL on the optical input would open the home menu, and that can switch on the TV
        for tv_on in (True, False):
            with self.subTest(tv_on=tv_on):
                fake, device = await self.make("OPTICAL", tv_on=tv_on)
                views = []
                device.add_listener(lambda views=views, device=device: views.append(device.state.view))
                await wait_until(lambda: device.state.available)
                for _ in range(2):
                    await device.select_source(st.SOURCE_OPTICAL)
                    self.assertEqual(fake.actual, "OPTICAL")
                    self.assertEqual(self._source(device), (st.SOURCE_OPTICAL, True, "external"))
                self.assertNotIn("home", views)

    async def test_select_bluetooth(self):
        fake, device = await self.make("OPTICAL")
        await wait_until(lambda: device.state.available)
        await device.select_source(st.SOURCE_BT)
        self.assertEqual(fake.downs(), [KEYS["TUNER"], KEYS["OPTICAL"], KEYS["TUNER"], KEYS["TUNER"], KEYS["FUNCTION"]])
        self.assertEqual(fake.view, "BT")
        self.assertEqual((device.state.source, device.state.source_certain), (st.SOURCE_BT, True))

    async def test_select_lgss(self):
        fake, device = await self.make("AUX")
        await wait_until(lambda: device.state.available)
        await device.select_source(st.SOURCE_LGSS)
        self.assertEqual(fake.downs(), [KEYS["TUNER"], KEYS["OPTICAL"], KEYS["TUNER"], KEYS["TUNER"]] + [KEYS["FUNCTION"]] * 2)
        self.assertEqual(fake.view, "LGSS")
        self.assertEqual(device.state.source, st.SOURCE_LGSS)

    async def test_select_end_to_end_optical_fm_aux(self):
        optical, tuner, function = KEYS["OPTICAL"], KEYS["TUNER"], KEYS["FUNCTION"]
        for tv_on in (True, False):
            with self.subTest(tv_on=tv_on):
                fake, device = await self.make("BT", tv_on=tv_on)
                await wait_until(lambda: device.state.available)
                await device.select_source(st.SOURCE_FM)
                self.assertEqual(fake.downs(), [tuner, optical, tuner, tuner])
                self.assertEqual(fake.actual, "FM")
                self.assertEqual(self._source(device), (st.SOURCE_FM, True, "radio"))
                await wait_until(lambda: device.state.radio.get("freq") == "88.20")  # TUNER from Bluetooth is reported
                await device.select_source(st.SOURCE_AUX)
                self.assertEqual(fake.downs()[4:], [tuner, optical, tuner, tuner] + [function] * 3)
                self.assertEqual(fake.actual, "AUX")
                self.assertEqual(self._source(device), (st.SOURCE_AUX, True, "external"))
                await device.select_source(st.SOURCE_OPTICAL)
                self.assertEqual(fake.downs()[11:], [tuner, optical])
                self.assertEqual((fake.actual, fake.reported), ("OPTICAL", "AUX"))
                self.assertEqual(self._source(device), (st.SOURCE_OPTICAL, True, "external"))
                self.assertNotIn(47, fake.downs())
                self.assertNotIn(KEYS["HOME"], fake.downs())

    async def test_select_optical_from_home_menu(self):
        # the device reports TUNER from the home menu: that event doesn't change the source
        fake, device = await self.make("HOME")
        await wait_until(lambda: device.state.view == "home")
        await device.select_source(st.SOURCE_OPTICAL)
        self.assertEqual((fake.actual, fake.reported), ("OPTICAL", "FM"))
        await asyncio.sleep(0.4)
        self.assertEqual(
            (device.state.source, device.state.source_certain, device.state.view), (st.SOURCE_OPTICAL, True, "external")
        )

    async def test_select_failure_sets_unknown_and_clears_hold(self):
        # FUNCTION step without an event: unknown source, the hold ends, and the next response is applied
        fake, device = await self.make("OPTICAL", keepalive=60.0, function_works=False)
        await wait_until(lambda: device.state.available)
        with self.assertRaises(SelectorError):
            await device.select_source(st.SOURCE_BT)
        self.assertEqual(fake.downs(), [KEYS["TUNER"], KEYS["OPTICAL"], KEYS["TUNER"], KEYS["TUNER"], KEYS["FUNCTION"]])
        self.assertEqual((device.state.source, device.state.source_certain), (st.SOURCE_UNKNOWN, False))
        self.assertFalse(device._status_stale)
        self.assertEqual((fake.actual, fake.reported), ("FM", "OPTICAL"))  # the device reports an external input
        await device._check()
        self.assertEqual(self._source(device), (st.SOURCE_EXTERNAL, False, "external"))

    async def _assert_interrupted_selection(self, fake, device):
        """After an interrupted selection: unknown source, not certain, no hold, and the next response is applied."""
        self.assertFalse(device._selecting)
        self.assertEqual((device.state.source, device.state.source_certain), (st.SOURCE_UNKNOWN, False))
        self.assertFalse(device._status_stale)
        self.assertEqual(fake.reported, "AUX")  # the device reports a stale external input
        await device._check()
        self.assertEqual(self._source(device), (st.SOURCE_EXTERNAL, False, "external"))

    async def test_select_interrupted_by_connection_error_sets_unknown(self):
        # ConnectionError from press in the middle of a selection: the exception gets through, the state is unknown
        fake, device = await self.make("AUX", keepalive=60.0)
        await wait_until(lambda: device.state.view == "external")
        send = device._transport.send
        function_down = protocol.encode_key(KEYS["FUNCTION"], protocol.ACTION_DOWN)

        def failing_send(data):
            if data == function_down:
                raise ConnectionError("the UDP connection is closed")
            send(data)

        device._transport.send = failing_send
        before = self.calls
        with self.assertRaises(ConnectionError):
            await device.select_source(st.SOURCE_BT)
        self.assertEqual(fake.downs(), [KEYS["TUNER"], KEYS["OPTICAL"], KEYS["TUNER"], KEYS["TUNER"]])
        self.assertGreater(self.calls, before)
        device._transport.send = send
        await self._assert_interrupted_selection(fake, device)

    async def test_select_cancelled_sets_unknown(self):
        # cancelled selection after silent keys: CancelledError gets through and the state is unknown;
        # with a signal on the optical input the hold would else keep the old source for good
        fake, device = await self.make("AUX", keepalive=60.0, pc_signal=True)
        await wait_until(lambda: device.state.view == "external")
        with mock.patch.object(selector, "STEP_GAP", 5.0):
            task = asyncio.get_running_loop().create_task(device.select_source(st.SOURCE_AUX))
            await wait_until(lambda: fake.downs() == [KEYS["TUNER"], KEYS["OPTICAL"], KEYS["TUNER"], KEYS["TUNER"]])
            await asyncio.sleep(0.1)  # the selection waits in STEP_GAP before the first FUNCTION
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(fake.diverged)  # precondition: the device reports FAIL
        await self._assert_interrupted_selection(fake, device)

    async def test_select_when_off_raises(self):
        fake, device = await self.make("OFF")
        with self.assertRaises(SelectorError):
            await device.select_source(st.SOURCE_FM)
        self.assertEqual(fake.keys, [])

    async def test_goes_off_after_two_missed_checks(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        fake.view = "OFF"
        await wait_until(lambda: not device.state.available, timeout=3.0)
        self.assertEqual(player_state(device.state), "off")
        self.assertEqual(device.state, st.DeviceState())

    async def test_power_off(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        await device.power_off()
        await wait_until(lambda: not device.state.available, timeout=2.0)
        self.assertEqual(fake.downs(), [KEYS["POWER"]])

    async def test_power_off_ignored_when_off(self):
        fake, device = await self.make("OFF")
        await device.power_off()
        self.assertEqual(fake.keys, [])

    async def test_comes_back_on(self):
        fake, device = await self.make("OFF")
        await asyncio.sleep(0.5)
        self.assertFalse(device.state.available)
        fake.view = "FM"
        await wait_until(lambda: device.state.view == "radio", timeout=2.0)

    async def test_mute_is_assumed(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        await device.toggle_mute()
        self.assertTrue(device.state.muted_assumed)
        await wait_until(lambda: fake.downs() == [KEYS["MUTE"]])

    async def test_notifies_only_on_change(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.view == "radio" and device.state.sample_rate == 44100)
        settled = self.calls
        await asyncio.sleep(1.0)  # about 5 periodic checks without a change
        self.assertEqual(self.calls, settled)

    async def test_query_once(self):
        fake = FakeLhb("FM")
        await fake.start()
        self.fakes.append(fake)
        self.assertTrue(
            await query_once("127.0.0.1", device_port=fake.port, local_port=0, bind_host="127.0.0.1", timeout=0.5)
        )
        fake.view = "OFF"
        self.assertFalse(
            await query_once("127.0.0.1", device_port=fake.port, local_port=0, bind_host="127.0.0.1", timeout=0.3)
        )

    # --- robustness -----------------------------------------------------------

    async def test_keepalive_survives_exception(self):
        original = RoapDevice._check
        counter = {"n": 0}

        async def flaky(self):
            counter["n"] += 1
            if counter["n"] == 1:
                raise RuntimeError("check failed")
            await original(self)

        with mock.patch.object(RoapDevice, "_check", flaky):
            with self.assertLogs("roap.device", level="ERROR"):
                fake, device = await self.make("FM")
                await wait_until(lambda: device.state.view == "radio")
        self.assertGreaterEqual(counter["n"], 2)

    async def test_spawned_task_exception_is_logged(self):
        fake, device = await self.make("FM")

        async def boom():
            raise RuntimeError("task failed")

        with self.assertLogs("roap.device", level="ERROR"):
            device._spawn(boom())
            await asyncio.sleep(0.1)

    async def test_garbage_and_truncated_packets_are_dropped(self):
        device = RoapDevice("127.0.0.1")
        self.devices.append(device)
        before = device.state.view
        device._on_datagram(b"\xff\xfe\xfd\x00garbage")
        device._on_datagram(sync_parts(HOME_XML)[0][:10])
        device._on_datagram(b"")
        self.assertEqual(device.state.view, before)

    async def test_hostile_sync_payload_does_not_escape(self):
        device = RoapDevice("127.0.0.1")
        self.devices.append(device)
        with mock.patch("roap.device.parse_sync_status", side_effect=RuntimeError("hostile content")):
            with self.assertLogs("roap.device", level="ERROR"):
                for packet in sync_parts(HOME_XML):
                    device._on_datagram(packet)
        device._on_datagram(SP_INFO)  # the next valid packet is handled
        self.assertEqual(device.state.sample_rate, 44100)

    async def test_last_own_window_rules(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        never = float("-inf")
        device._last_own = never
        await device.press("VOLUME_UP")
        self.assertNotEqual(device._last_own, never)
        for name in ("OPTICAL", "FUNCTION"):
            device._last_own = never
            await device.press(name)
            self.assertEqual(device._last_own, never, name)

    async def test_last_own_counts_source_keys_during_select(self):
        fake, device = await self.make("OPTICAL")
        await wait_until(lambda: device.state.available)
        device._last_own = float("-inf")
        await device.select_source(st.SOURCE_BT)
        self.assertNotEqual(device._last_own, float("-inf"))

    async def test_event_burst_causes_single_refresh(self):
        fake, device = await self.make("FM", keepalive=60.0, events_per_key=5)
        await wait_until(lambda: device.state.view == "radio" and device.state.sample_rate == 44100)
        await asyncio.sleep(0.3)
        before = fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO)
        fake.remote_change("HOME")
        await wait_until(lambda: device.state.view == "home")
        await asyncio.sleep(0.5)
        self.assertEqual(fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO), before + 1)

    async def test_stop_leaves_no_tasks_and_press_fails(self):
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        await device.stop()
        self.assertEqual(device._tasks, set())
        self.assertIsNone(device._keepalive_task)
        with self.assertRaises(ConnectionError):
            await device.press("VOLUME_UP")

    async def test_query_once_network_error_returns_false(self):
        loop = asyncio.get_running_loop()
        with mock.patch.object(loop, "create_datagram_endpoint", side_effect=OSError("bind")):
            self.assertFalse(await query_once("127.0.0.1", local_port=0, bind_host="127.0.0.1", timeout=0.2))

    # --- start, stop, switch off -----------------------------------------------

    async def test_restart_on_same_port_right_after_stop(self):
        # stop() must release the port before it returns (reload of a config entry)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_socket:
            probe_socket.bind(("127.0.0.1", 0))
            port = probe_socket.getsockname()[1]
        fake = FakeLhb("FM")
        await fake.start()
        self.fakes.append(fake)

        def new_device():
            device = RoapDevice(
                "127.0.0.1", device_port=fake.port, local_port=port, bind_host="127.0.0.1",
                keepalive=60.0, debounce=0.05, response_timeout=0.3, key_gap=0.0,
            )
            self.devices.append(device)
            return device

        first = new_device()
        await first.start()
        self.assertEqual(first._transport.local_port, port)
        await first.stop()
        second = new_device()
        with self.assertNoLogs("roap.transport", level="WARNING"):
            await second.start()
        self.assertEqual(second._transport.local_port, port)

    async def test_no_refresh_scheduled_after_stop(self):
        # after stop() an event schedules nothing
        fake, device = await self.make("FM")
        await wait_until(lambda: device.state.available)
        await device.stop()
        device._on_datagram(EVENT)
        self.assertIsNone(device._refresh_handle)
        self.assertEqual(device._tasks, set())
        device._spawn(asyncio.sleep(0))
        self.assertEqual(device._tasks, set())

    async def test_start_is_idempotent_and_fails_after_stop(self):
        fake, device = await self.make("FM")
        port = device._transport.local_port
        keepalive = device._keepalive_task
        await device.start()  # already running: nothing happens
        self.assertEqual(device._transport.local_port, port)
        self.assertIs(device._keepalive_task, keepalive)
        await device.stop()
        with self.assertRaises(RuntimeError):
            await device.start()

    async def test_power_off_twice_sends_power_once(self):
        # a second switch off while the first is being confirmed must not send POWER again
        fake, device = await self.make("FM", power_off_delay=1.0)
        await wait_until(lambda: device.state.available)
        await device.power_off()
        await asyncio.sleep(0.3)
        await device.power_off()
        self.assertEqual(fake.downs(), [KEYS["POWER"]])
        await wait_until(lambda: not device.state.available, timeout=4.0)
        self.assertEqual(fake.downs(), [KEYS["POWER"]])
        self.assertEqual(fake.view, "OFF")

    async def test_power_off_concurrent_calls_send_power_once(self):
        fake, device = await self.make("FM", power_off_delay=1.0)
        await wait_until(lambda: device.state.available)
        device._key_gap = 0.05
        await asyncio.gather(device.power_off(), device.power_off())
        self.assertEqual(fake.downs(), [KEYS["POWER"]])

    async def test_mute_not_toggled_when_unavailable(self):
        # the key is sent, but the assumed mute doesn't change and nobody is notified
        fake, device = await self.make("OFF")
        before = self.calls
        await device.toggle_mute()
        self.assertFalse(device.state.muted_assumed)
        self.assertEqual(self.calls, before)

    async def test_unknown_view_type_is_logged_at_debug(self):
        # an unknown view type goes to the debug log
        device = RoapDevice("127.0.0.1")
        self.devices.append(device)
        xml = HOME_XML.replace(b"<type>home</type>", b"<type>smartShare</type>")
        with self.assertLogs("roap.device", level="DEBUG") as logs:
            for packet in sync_parts(xml):
                device._on_datagram(packet)
        self.assertTrue(
            any("unknown view type" in line and "smartShare" in line for line in logs.output), logs.output
        )

    async def test_known_view_types_not_logged_as_unknown(self):
        device = RoapDevice("127.0.0.1")
        self.devices.append(device)
        with self.assertLogs("roap.device", level="DEBUG") as logs:  # at least "is on"
            for packet in sync_parts(HOME_XML):
                device._on_datagram(packet)
        self.assertFalse(any("unknown view type" in line for line in logs.output), logs.output)

    async def test_non_playback_event_status_is_logged_at_debug(self):
        # other statuses of an event go to the debug log
        device = RoapDevice("127.0.0.1")
        self.devices.append(device)
        with self.assertLogs("roap.device", level="DEBUG") as logs:
            device._on_datagram(EVENT)
        self.assertTrue(any("{6: 1}" in line for line in logs.output), logs.output)

    # --- stale report after a silent key (hold) ---------------------------------

    def _source(self, device):
        return device.state.source, device.state.source_certain, device.state.view

    async def test_hold_after_silent_optical(self):
        with mock.patch.object(device_module, "SILENT_GUARD", 0.6):
            fake, device = await self.make("FM", keepalive=60.0)
            await wait_until(lambda: device.state.view == "radio")
            await device.select_source(st.SOURCE_OPTICAL)
            expected = (st.SOURCE_OPTICAL, True, "external")
            self.assertEqual(fake.reported, "FM")  # the device still reports the radio
            self.assertTrue(device._status_stale)
            self.assertEqual(self._source(device), expected)
            # periodic check: the stale radio is not applied
            demands = fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO)
            await device._check()
            self.assertGreater(fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO), demands)
            self.assertEqual(self._source(device), expected)
            # late event within SILENT_GUARD: a refresh happens, the state and the flag stay
            demands = fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO)
            fake.send_events()
            await wait_until(lambda: fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO) > demands)
            await asyncio.sleep(0.05)
            self.assertLess(time.monotonic() - device._silent_at, device_module.SILENT_GUARD)  # precondition
            self.assertEqual(self._source(device), expected)
            self.assertTrue(device._status_stale)
            # an event after SILENT_GUARD (remote control) clears the flag, and the next refresh is applied
            await asyncio.sleep(device_module.SILENT_GUARD)
            fake.remote_change("HOME")
            await wait_until(lambda: device.state.view == "home")
            self.assertFalse(device._status_stale)
            self.assertEqual(self._source(device), (st.SOURCE_HOME, True, "home"))

    async def test_event_after_guard_lets_next_refresh_apply(self):
        # a change by the remote control after SILENT_GUARD: the event clears the flag,
        # and the refresh applies the new response (the time of the silent key is moved instead of waiting)
        fake, device = await self.make("FM", keepalive=60.0)
        await wait_until(lambda: device.state.view == "radio")
        await device.select_source(st.SOURCE_OPTICAL)
        self.assertTrue(device._status_stale)
        device._silent_at -= device_module.SILENT_GUARD
        fake.remote_change("HOME")
        self.assertEqual(fake.reported, "HOME")  # precondition: the report did change
        await wait_until(lambda: not device._status_stale)
        await wait_until(lambda: device.state.view == "home")
        self.assertEqual(self._source(device), (st.SOURCE_HOME, True, "home"))

    async def _volume_after_silent_key(self, fake, device):
        """VOLUME_UP after a silent key and SILENT_GUARD: the device sends an event, the report stays."""
        device._silent_at -= device_module.SILENT_GUARD
        demands = fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO)
        await device.press("VOLUME_UP")
        await wait_until(lambda: fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO) > demands)  # refresh
        await asyncio.sleep(0.05)
        self.assertEqual((fake.actual, fake.reported), ("OPTICAL", "FM"))  # the device still reports a stale FM

    async def test_volume_after_optical_keeps_hold(self):
        # an event after our own key that doesn't change the source belongs to that key: the hold stays
        fake, device = await self.make("FM", keepalive=60.0)
        await wait_until(lambda: device.state.view == "radio")
        await device.select_source(st.SOURCE_OPTICAL)
        await self._volume_after_silent_key(fake, device)
        self.assertTrue(device._status_stale)
        self.assertEqual(self._source(device), (st.SOURCE_OPTICAL, True, "external"))

    async def test_remote_change_after_own_window_applies(self):
        # silent OPTICAL outside a selection, volume (hold stays), then a remote change after OWN_ACTION_WINDOW
        fake, device = await self.make("FM", keepalive=60.0)
        await wait_until(lambda: device.state.view == "radio")
        await device.press("OPTICAL")
        await self._volume_after_silent_key(fake, device)
        self.assertTrue(device._status_stale)
        self.assertEqual(self._source(device), (st.SOURCE_OPTICAL, True, "external"))
        shift = device_module.OWN_ACTION_WINDOW + 0.1  # the window of our own action passes without waiting
        device._silent_at -= shift
        device._last_own -= shift
        device._last_plain_key -= shift
        fake.remote_change("BT")  # event and updated report (external input, can't be told apart)
        self.assertEqual(fake.reported, "BT")
        await wait_until(lambda: not device._status_stale)
        await wait_until(lambda: not device.state.source_certain)
        self.assertEqual(self._source(device), (st.SOURCE_EXTERNAL, False, "external"))

    async def test_press_tuner_outside_selection(self):
        fake, device = await self.make("AUX", keepalive=60.0)
        await wait_until(lambda: device.state.view == "external")
        before = self.calls
        await device.press("TUNER")
        self.assertEqual(self._source(device), (st.SOURCE_FM, True, "radio"))
        self.assertEqual(device.state.radio, {})
        self.assertEqual(device.state.media, {})
        self.assertEqual(device.state.playback, "playing")
        self.assertGreater(self.calls, before)
        self.assertTrue(device._status_stale)
        await wait_until(lambda: fake.downs() == [70])
        self.assertEqual((fake.actual, fake.reported), ("FM", "AUX"))
        await device._check()  # the device reports a stale external input: the state stays
        self.assertEqual(self._source(device), (st.SOURCE_FM, True, "radio"))

    async def test_press_optical_outside_selection(self):
        fake, device = await self.make("FM", keepalive=60.0)
        await wait_until(lambda: device.state.view == "radio")
        before = self.calls
        await device.press("OPTICAL")
        self.assertEqual(self._source(device), (st.SOURCE_OPTICAL, True, "external"))
        self.assertEqual((device.state.radio, device.state.media, device.state.playback), ({}, {}, None))
        self.assertGreater(self.calls, before)
        self.assertTrue(device._status_stale)
        await device._check()
        self.assertEqual(self._source(device), (st.SOURCE_OPTICAL, True, "external"))

    async def test_press_silent_key_when_unavailable_keeps_state(self):
        fake, device = await self.make("OFF")
        before = self.calls
        for name in ("TUNER", "OPTICAL"):
            await device.press(name)
        self.assertEqual(device.state, st.DeviceState())
        self.assertEqual(self.calls, before)

    async def test_stale_cleared_by_set_off_and_stop(self):
        fake, device = await self.make("FM", keepalive=60.0)
        await wait_until(lambda: device.state.available)
        await device.press("OPTICAL")
        self.assertTrue(device._status_stale)
        device._set_off()
        self.assertFalse(device._status_stale)
        self.assertFalse(device.state.available)
        device._status_stale = True
        device._set_off()  # already off: the flag is cleared all the same
        self.assertFalse(device._status_stale)
        device._status_stale = True
        await device.stop()
        self.assertFalse(device._status_stale)

    async def test_stale_starts_false_after_coming_back_on(self):
        device = RoapDevice("127.0.0.1")
        self.devices.append(device)
        device._status_stale = True
        device._on_datagram(SP_INFO)  # first packet after being unavailable
        self.assertTrue(device.state.available)
        self.assertFalse(device._status_stale)

    # --- the target of a selection is held, not verified --------------------------

    async def test_hold_after_selection_only_home_clears(self):
        # FM, Bluetooth, LG Sound Sync, AUX and optical are held; selecting the home menu ends the hold
        fake, device = await self.make("BT", keepalive=60.0)
        await wait_until(lambda: device.state.available)
        for source in (st.SOURCE_FM, st.SOURCE_BT, st.SOURCE_LGSS, st.SOURCE_AUX, st.SOURCE_OPTICAL):
            await device.select_source(source)
            self.assertTrue(device._status_stale, source)
            self.assertEqual((device.state.source, device.state.source_certain), (source, True))
        await device.select_source(st.SOURCE_HOME)
        self.assertFalse(device._status_stale)
        self.assertEqual(self._source(device), (st.SOURCE_HOME, True, "home"))

    async def test_select_with_pc_signal_holds_target_tv_on(self):
        await self._select_with_pc_signal_holds_target(tv_on=True)

    async def test_select_with_pc_signal_holds_target_tv_off(self):
        await self._select_with_pc_signal_holds_target(tv_on=False)

    async def _select_with_pc_signal_holds_target(self, *, tv_on):
        # with a signal on the optical input the device reports FAIL for good after a silent key (even on FM);
        # the target is shown as certain, and neither a check nor a late event overwrites it
        o, t, f = KEYS["OPTICAL"], KEYS["TUNER"], KEYS["FUNCTION"]
        cases = (
            (st.SOURCE_FM, "FM", "radio", [t, o, t, t]),
            (st.SOURCE_BT, "BT", "external", [t, o, t, t, f]),
            (st.SOURCE_AUX, "AUX", "external", [t, o, t, t, f, f, f]),
            (st.SOURCE_OPTICAL, "OPTICAL", "external", [t, o]),
        )
        for source, name, view, keys in cases:
            with self.subTest(source=source, tv_on=tv_on):
                fake, device = await self.make("LGSS", keepalive=60.0, tv_on=tv_on, pc_signal=True)
                await wait_until(lambda: device.state.view == "external")
                await device.select_source(source)
                self.assertEqual(fake.downs(), keys)
                self.assertEqual(fake.actual, name)
                self.assertTrue(fake.diverged)  # precondition: the device reports FAIL
                expected = (source, True, view)
                self.assertEqual(self._source(device), expected)
                self.assertTrue(device._status_stale)
                await device._check()
                self.assertEqual(self._source(device), expected)
                demands = fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO)
                fake.send_events()  # late event of our own action (within SILENT_GUARD)
                await wait_until(lambda: fake.demands.count(protocol.DEMAND_SYNC_STATUS_INFO) > demands)
                await asyncio.sleep(0.05)
                self.assertLess(time.monotonic() - device._silent_at, device_module.SILENT_GUARD)
                self.assertEqual(self._source(device), expected)
                self.assertEqual(device.state.radio, {})
                self.assertTrue(device._status_stale)

    async def test_fm_hold_fills_radio_from_consistent_answer(self):
        # while FM is held, a "radio" response adds the frequency; the source and its certainty stay
        fake, device = await self.make("AUX", keepalive=60.0)
        await wait_until(lambda: device.state.view == "external")
        await device.select_source(st.SOURCE_FM)
        expected = (st.SOURCE_FM, True, "radio")
        self.assertEqual(self._source(device), expected)
        self.assertEqual(device.state.radio, {})
        self.assertEqual(fake.reported, "AUX")  # the device reports a stale external input
        await device._check()  # FAIL is ignored while FM is held
        self.assertEqual((self._source(device), device.state.radio), (expected, {}))
        fake.reported = "FM"  # the device starts to report the radio
        before = self.calls
        await device._check()
        self.assertEqual(device.state.radio["freq"], "88.20")
        self.assertEqual(device.state.radio["preset"], "PR01")
        self.assertEqual(self._source(device), expected)
        self.assertEqual(device.state.playback, "playing")
        self.assertGreater(self.calls, before)
        self.assertTrue(device._status_stale)  # still held
        fake.reported = "HOME"  # the menu is ignored while FM is held
        await device._check()
        self.assertEqual(self._source(device), expected)
        self.assertEqual(device.state.radio["freq"], "88.20")
        self.assertTrue(device._status_stale)

    async def test_external_hold_ignores_radio_and_home_answers(self):
        fake, device = await self.make("FM", keepalive=60.0)
        await wait_until(lambda: device.state.view == "radio")
        await device.select_source(st.SOURCE_BT)
        expected = (st.SOURCE_BT, True, "external")
        self.assertEqual(self._source(device), expected)
        for reported in ("FM", "HOME", "BT"):
            with self.subTest(reported):
                fake.reported = reported
                await device._check()
                self.assertEqual(self._source(device), expected)
                self.assertEqual((device.state.radio, device.state.media, device.state.playback), ({}, {}, None))
                self.assertTrue(device._status_stale)

    async def test_hold_starts_at_end_of_selection(self):
        # events of our own FUNCTION steps come during the selection (even after SILENT_GUARD);
        # the hold starts after the last key press, so they don't end it
        with mock.patch.object(device_module, "SILENT_GUARD", 0.0):
            fake, device = await self.make("FM", keepalive=60.0)
            await wait_until(lambda: device.state.view == "radio")
            seen = []
            on_event = device._on_event

            def record(event):
                seen.append(time.monotonic())
                on_event(event)

            device._on_event = record
            await device.select_source(st.SOURCE_AUX)
            self.assertGreaterEqual(len(seen), 3)  # precondition: the events of all three steps came
            self.assertTrue(device._status_stale)
            self.assertGreaterEqual(device._silent_at, max(seen))
            self.assertEqual(self._source(device), (st.SOURCE_AUX, True, "external"))

    async def test_select_home_after_hold_with_pc_signal(self):
        # home menu: HOME once, the menu is verified; it repairs the report and ends the hold
        fake, device = await self.make("AUX", keepalive=60.0, pc_signal=True)
        await wait_until(lambda: device.state.available)
        await device.select_source(st.SOURCE_FM)
        self.assertTrue(fake.diverged)
        self.assertTrue(device._status_stale)
        await device.select_source(st.SOURCE_HOME)
        self.assertEqual(fake.downs()[4:], [KEYS["HOME"]])
        self.assertFalse(fake.diverged)
        self.assertFalse(device._status_stale)
        self.assertEqual(self._source(device), (st.SOURCE_HOME, True, "home"))

    # --- the assumed source of an external input ----------------------------------

    ASSUMED = (st.SOURCE_OPTICAL, False, "external")
    NOT_KNOWN = (st.SOURCE_EXTERNAL, False, "external")

    async def test_assumed_after_switching_on(self):
        fake, device = await self.make("OPTICAL", external_source=st.SOURCE_OPTICAL)
        await wait_until(lambda: device.state.view == "external")
        self.assertEqual(self._source(device), self.ASSUMED)
        fake.send_events()  # the device sends events of its own while it starts
        await asyncio.sleep(0.4)
        self.assertEqual(self._source(device), self.ASSUMED)

    async def test_nothing_assumed_without_the_option(self):
        for option in (None, "none", st.SOURCE_FM, "nonsense"):
            with self.subTest(option):
                _, device = await self.make("OPTICAL", external_source=option)
                await wait_until(lambda: device.state.view == "external")
                self.assertEqual(self._source(device), self.NOT_KNOWN)

    async def test_assumed_after_the_home_menu(self):
        with mock.patch.object(device_module, "WAKE_WINDOW", 0.0):
            fake, device = await self.make("HOME", external_source=st.SOURCE_OPTICAL)
            await wait_until(lambda: device.state.view == "home")
            fake.remote_change("OPTICAL")
            await wait_until(lambda: device.state.view == "external")
            self.assertEqual(self._source(device), self.ASSUMED)

    async def test_not_assumed_after_a_change_by_the_remote_control(self):
        with mock.patch.object(device_module, "WAKE_WINDOW", 0.0):
            fake, device = await self.make("OPTICAL", external_source=st.SOURCE_OPTICAL)
            await wait_until(lambda: self._source(device) == self.ASSUMED)
            fake.remote_change("AUX")  # between external inputs
            await wait_until(lambda: self._source(device) == self.NOT_KNOWN)
            fake.remote_change("FM")
            await wait_until(lambda: device.state.view == "radio")
            fake.remote_change("BT")  # from the radio
            await wait_until(lambda: self._source(device) == self.NOT_KNOWN)

    async def test_not_assumed_after_a_selection(self):
        with (
            mock.patch.object(device_module, "SILENT_GUARD", 0.0),
            mock.patch.object(device_module, "OWN_ACTION_WINDOW", 0.0),
        ):
            fake, device = await self.make("OPTICAL", external_source=st.SOURCE_OPTICAL)
            await wait_until(lambda: device.state.view == "external")
            await device.select_source(st.SOURCE_AUX)
            fake.remote_change("BT")
            await wait_until(lambda: self._source(device) == self.NOT_KNOWN)

    async def test_not_assumed_after_a_failed_selection(self):
        fake, device = await self.make(
            "HOME", keepalive=60.0, function_works=False, external_source=st.SOURCE_OPTICAL
        )
        await wait_until(lambda: device.state.view == "home")
        with self.assertRaises(SelectorError):
            await device.select_source(st.SOURCE_BT)
        fake.reported = "OPTICAL"
        await device._check()
        self.assertEqual(self._source(device), self.NOT_KNOWN)

    async def test_restored_source_wins_over_the_option(self):
        _, device = await self.make("BT", external_source=st.SOURCE_OPTICAL, restored=st.SOURCE_BT)
        await wait_until(lambda: device.state.view == "external")
        self.assertEqual(self._source(device), (st.SOURCE_BT, False, "external"))

    async def test_source_restored_after_the_first_answer(self):
        _, device = await self.make("BT", external_source=st.SOURCE_OPTICAL)
        await wait_until(lambda: self._source(device) == self.ASSUMED)
        before = self.calls
        device.restore_source(st.SOURCE_BT)
        self.assertEqual(self._source(device), (st.SOURCE_BT, False, "external"))
        self.assertEqual(self.calls, before + 1)

    async def test_restored_radio_with_an_external_report_is_not_known(self):
        # after a silent key the device can report an external input on FM too
        _, device = await self.make("OPTICAL", external_source=st.SOURCE_OPTICAL, restored=st.SOURCE_FM)
        await wait_until(lambda: device.state.view == "external")
        self.assertEqual(self._source(device), self.NOT_KNOWN)

    async def test_useless_restored_sources_are_ignored(self):
        for restored in (None, st.SOURCE_HOME, st.SOURCE_EXTERNAL, st.SOURCE_UNKNOWN, "nonsense"):
            with self.subTest(restored):
                _, device = await self.make("OPTICAL", external_source=st.SOURCE_OPTICAL, restored=restored)
                await wait_until(lambda: device.state.view == "external")
                self.assertEqual(self._source(device), self.ASSUMED)

    async def test_restored_source_does_not_change_a_known_one(self):
        _, device = await self.make("HOME")
        await wait_until(lambda: device.state.view == "home")
        device.restore_source(st.SOURCE_BT)
        self.assertEqual(self._source(device), (st.SOURCE_HOME, True, "home"))
        with mock.patch.object(device_module, "WAKE_WINDOW", 0.0):  # too late: the radio is not an old report
            _, device = await self.make("FM")
            await wait_until(lambda: device.state.view == "radio")
            device.restore_source(st.SOURCE_BT)
            self.assertEqual(self._source(device), (st.SOURCE_FM, True, "radio"))

    async def test_old_radio_report_does_not_replace_the_restored_source(self):
        # OPTICAL is silent, so a new connection still gets the radio from before it
        fake, device = await self.make("OPTICAL", reported="FM", keepalive=0.05, restored=st.SOURCE_OPTICAL)
        await wait_until(lambda: device.state.view is not None)
        self.assertEqual(self._source(device), self.ASSUMED)
        self.assertEqual((device.state.radio, player_state(device.state)), ({}, "on"))
        with mock.patch.object(device_module, "WAKE_WINDOW", 0.0):  # the periodic check gets it for good
            asked = len(fake.demands)
            await wait_until(lambda: len(fake.demands) >= asked + 3)
            self.assertEqual(self._source(device), self.ASSUMED)

    async def test_old_radio_report_with_the_events_of_a_new_connection(self):
        with mock.patch.object(device_module, "SILENT_GUARD", 0.0):
            fake, device = await self.make("OPTICAL", reported="FM", keepalive=60.0, restored=st.SOURCE_OPTICAL)
            await wait_until(lambda: self._source(device) == self.ASSUMED)
            asked = len(fake.demands)
            fake.send_events()
            await wait_until(lambda: len(fake.demands) > asked)
            await asyncio.sleep(0.05)
            self.assertEqual(self._source(device), self.ASSUMED)

    async def test_old_radio_report_before_the_source_is_restored(self):
        _, device = await self.make("OPTICAL", reported="FM", keepalive=60.0)
        await wait_until(lambda: device.state.view == "radio")
        before = self.calls
        device.restore_source(st.SOURCE_OPTICAL)
        self.assertEqual(self._source(device), self.ASSUMED)
        self.assertEqual(self.calls, before + 1)

    async def test_radio_is_certain_when_it_was_the_restored_source(self):
        _, device = await self.make("FM", external_source=st.SOURCE_OPTICAL, restored=st.SOURCE_FM)
        await wait_until(lambda: device.state.view == "radio")
        self.assertEqual(self._source(device), (st.SOURCE_FM, True, "radio"))

    async def test_radio_after_the_connection_is_a_real_change(self):
        with mock.patch.object(device_module, "SILENT_GUARD", 0.0):
            fake, device = await self.make("OPTICAL", reported="FM", keepalive=60.0, restored=st.SOURCE_OPTICAL)
            await wait_until(lambda: self._source(device) == self.ASSUMED)
            with mock.patch.object(device_module, "WAKE_WINDOW", 0.0):
                fake.remote_change("FM")
                await wait_until(lambda: self._source(device) == (st.SOURCE_FM, True, "radio"))

    async def test_radio_after_our_source_key_is_a_real_change(self):
        with mock.patch.object(device_module, "SILENT_GUARD", 0.0):
            fake, device = await self.make("OPTICAL", reported="FM", keepalive=60.0, restored=st.SOURCE_OPTICAL)
            await wait_until(lambda: self._source(device) == self.ASSUMED)
            await device.press("FUNCTION")  # from the optical input to FM
            await wait_until(lambda: self._source(device) == (st.SOURCE_FM, True, "radio"))
            self.assertEqual(fake.actual, "FM")

    async def test_restored_source_is_forgotten_when_off(self):
        # switched off after the restart, and off already at the start
        fake, device = await self.make("BT", external_source=st.SOURCE_OPTICAL, restored=st.SOURCE_BT)
        await wait_until(lambda: device.state.source == st.SOURCE_BT)
        fake.view = "OFF"
        await wait_until(lambda: not device.state.available, timeout=3.0)
        fake.view = "OPTICAL"
        await wait_until(lambda: self._source(device) == self.ASSUMED)
        fake, device = await self.make("OFF", external_source=st.SOURCE_OPTICAL, restored=st.SOURCE_BT)
        await wait_until(lambda: device._restored_source is None)
        fake.view = "OPTICAL"
        await wait_until(lambda: self._source(device) == self.ASSUMED)


if __name__ == "__main__":
    unittest.main()
