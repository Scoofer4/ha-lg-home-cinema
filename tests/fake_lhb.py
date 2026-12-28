"""A simulated device on 127.0.0.1 (UDP); it behaves as measured on an LHB755.

`actual` is what the display shows, `reported` is what the device reports in SYNC_STATUS_INFO. The FUNCTION
cycle depends on the TV. OPTICAL and TUNER switch silently: no event, and the reported state is not updated
(except OPTICAL from the home menu, and TUNER from Bluetooth and the home menu). OPTICAL on the optical input
opens the home menu. TUNER switches to FM from optical, Bluetooth, LG Sound Sync, AUX and the home menu; from
ARC it was not verified, and the model takes it as "no change".
`pc_signal` (a live signal on the optical input): after a silent key the reported state is off for good
(`diverged`). SYNC_STATUS_INFO is then FAIL even on FM, and FUNCTION sends 1 event; only HOME (or ARC) repairs it.
Setting `view` changes both and repairs the report (switch on, switch off, setup by a test).
"""

from __future__ import annotations

import asyncio

from samples import HOME_XML, RADIO_XML, SP_INFO, sync_parts
from roap import protocol
from roap.keys import KEYS
from roap.protocol import parse_fields

FAIL = bytes.fromhex("08 02 22 0a 08 03 22 06 08 05 1a 02 38 01")
EVENT = bytes.fromhex("08 04 32 06 08 06 12 02 30 01")
CYCLE_TV_ON = ["FM", "BT", "LGSS", "AUX", "HOME"]
CYCLE_TV_OFF = ["FM", "BT", "LGSS", "AUX", "HOME", "OPTICAL"]
CYCLE = CYCLE_TV_ON


class FakeLhb(asyncio.DatagramProtocol):
    def __init__(self, view="FM", *, tv_on=True, tuner_works=True, function_works=True, events_per_key=3,
                 power_off_delay=0.0, pc_signal=False):
        self.actual = view  # "OFF" = standby (no network)
        self.reported = view
        self.tv_on = tv_on
        self.pc_signal = pc_signal
        self.diverged = False  # the report is off after a silent key with a signal on the optical input
        self.power_off_delay = power_off_delay  # still answers as switched on for this many seconds after POWER
        self._power_handle = None
        self.tuner_works = tuner_works
        self.function_works = function_works
        self.events_per_key = events_per_key
        self.keys: list[tuple[int, int]] = []
        self.demands: list[int] = []
        self.last_addr = None
        self.transport = None
        self.port = None
        self.radio_xml = RADIO_XML
        self.home_xml = HOME_XML

    @property
    def view(self) -> str:
        return self.actual

    @view.setter
    def view(self, value: str) -> None:
        self.actual = value
        self.reported = value
        self.diverged = False

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=("127.0.0.1", 0))
        self.port = self.transport.get_extra_info("sockname")[1]
        return self.port

    def close(self) -> None:
        if self._power_handle is not None:
            self._power_handle.cancel()
        self.transport.close()

    def downs(self) -> list[int]:
        return [code for code, action in self.keys if action == protocol.ACTION_DOWN]

    def datagram_received(self, data, addr):
        if self.actual == "OFF":
            return
        self.last_addr = addr
        top = parse_fields(data)
        msg_type = top[1][0]
        if msg_type == protocol.MSG_COMMAND:
            key = parse_fields(parse_fields(top[5][0])[2][0])
            code, action = key[1][0], key[2][0]
            self.keys.append((code, action))
            if action == protocol.ACTION_DOWN:
                if self._apply_key(code) and self.actual != "OFF":
                    self._events(addr)
        elif msg_type == protocol.MSG_REQUEST:
            demand = parse_fields(parse_fields(top[3][0])[4][0])[1][0]
            self.demands.append(demand)
            if demand == protocol.DEMAND_SYNC_STATUS_INFO:
                for packet in self._sync_reply():
                    self.transport.sendto(packet, addr)
            elif demand == protocol.DEMAND_SP_INFO:
                self.transport.sendto(SP_INFO, addr)

    def remote_change(self, view: str) -> None:
        """A change by the remote control: new state, updated report, and a series of events.

        Only the home menu or ARC repairs a diverged report; else only the display changes, and 1 event comes.
        """
        if self.diverged and view not in ("HOME", "ARC"):
            self.actual = view
        else:
            self.view = view
        self._events(self.last_addr)

    def send_events(self) -> None:
        """A series of events without a change (like a late event of an earlier action)."""
        self._events(self.last_addr)

    def _events(self, addr) -> None:
        for _ in range(1 if self.diverged else self.events_per_key):  # a diverged device sends 1 event
            self.transport.sendto(EVENT, addr)

    def _silent(self) -> bool:
        """A silent key: no event and no updated report; with a signal on the optical input the report diverges."""
        if self.pc_signal:
            self.diverged = True
        return False

    def _apply_key(self, code: int) -> bool:
        """Apply a key; True = the device updated its report, and sends events."""
        before = self.actual
        if code == KEYS["POWER"]:
            if self.power_off_delay > 0:
                loop = asyncio.get_running_loop()
                self._power_handle = loop.call_later(self.power_off_delay, setattr, self, "view", "OFF")
            else:
                self.view = "OFF"
            return True
        if code == KEYS["OPTICAL"]:
            if before == "OPTICAL":  # already there: the device opens the home menu
                self.view = "HOME"
                return True
            self.actual = "OPTICAL"
            if before == "HOME":  # from the home menu: with an event and an update
                self.reported = self.actual
                return True
            return self._silent()  # silent: the report stays stale
        if code == 70:  # TUNER
            if not self.tuner_works:
                return False
            if before == "HOME":  # from the home menu: with an event and an update
                self.view = "FM"
                return True
            if before != "ARC":  # not verified from ARC: no change
                self.actual = "FM"
            if before == "BT":  # from Bluetooth: with an event and an update (a diverged report stays)
                if not self.diverged:
                    self.reported = self.actual
                return True
            return self._silent()
        if code == KEYS["HOME"]:
            self.view = "HOME"  # the menu repairs the report
            return True
        if code == KEYS["FUNCTION"]:
            if not self.function_works:
                return False  # a key press without effect: no event
            cycle = CYCLE_TV_ON if self.tv_on else CYCLE_TV_OFF
            after = cycle[(cycle.index(before) + 1) % len(cycle)] if before in cycle else "FM"
            if self.diverged:
                self.actual = after  # the report stays FAIL
            else:
                self.view = after
            return True
        return True  # other keys: just events

    def _sync_reply(self) -> list[bytes]:
        if self.diverged:
            return [FAIL]  # diverged report = external input, even on FM
        if self.reported == "FM":
            return sync_parts(self.radio_xml)
        if self.reported == "HOME":
            return sync_parts(self.home_xml)
        return [FAIL]
