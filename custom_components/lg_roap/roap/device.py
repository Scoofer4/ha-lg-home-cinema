"""An LG ROAP device: periodic check, events, keys, and source selection."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import astuple
from typing import Any, Callable, Coroutine

from . import protocol
from .keys import SILENT_KEYS, SOURCE_KEYS, key_code
from .protocol import DecodeError, DemandResponse, Event
from .selector import SelectorError
from .selector import select_source as _select_source
from .state import (
    EXTERNAL_SOURCES,
    RADIO_KEYS,
    SOURCE_EXTERNAL,
    SOURCE_FM,
    SOURCE_HOME,
    SOURCE_OPTICAL,
    SOURCE_UNKNOWN,
    SOURCES,
    VIEW_APP,
    VIEW_EXTERNAL,
    VIEW_HOME,
    VIEW_RADIO,
    DeviceState,
    apply_playback,
    apply_sync,
)
from .sync_xml import ChunkAssembler, SyncInfo, parse_sync_status
from .transport import RoapTransport

_LOGGER = logging.getLogger(__name__)

OWN_ACTION_WINDOW = 3.0
SETTLE_LIMIT = 3.0
# An event within SILENT_GUARD seconds after a silent key, or after a source selection, still belongs to the
# previous action and does not end the stale state. Neither does an event within OWN_ACTION_WINDOW after our
# own key that leaves the source alone (like volume).
SILENT_GUARD = 1.0
# After the device switches on (or we connect), it sends events of its own; an external input reported within
# WAKE_WINDOW seconds is the one it started with.
WAKE_WINDOW = 30.0
_NO_ANSWER = object()
_KNOWN_VIEWS = frozenset({VIEW_HOME, VIEW_RADIO, VIEW_APP})


class RoapDevice:
    """State and control of one device; listeners are called in the event loop."""

    def __init__(
        self,
        host: str,
        *,
        device_port: int = 9741,
        local_port: int = 9741,
        bind_host: str = "0.0.0.0",
        keepalive: float = 20.0,
        debounce: float = 0.4,
        response_timeout: float = 2.0,
        key_gap: float = 0.05,
        missed_limit: int = 2,
        confirm_interval: float = 2.0,
        external_source: str | None = None,
    ) -> None:
        self._host = host
        self.state = DeviceState()
        self._transport = RoapTransport(host, device_port, self._on_datagram)
        self._local_port = local_port
        self._bind_host = bind_host
        self._keepalive = keepalive
        self._debounce = debounce
        self._response_timeout = response_timeout
        self._key_gap = key_gap
        self._missed_limit = missed_limit
        self._confirm_interval = confirm_interval
        self._assembler = ChunkAssembler()
        self._listeners: list[Callable[[], None]] = []
        self._view_future: asyncio.Future[Any] | None = None
        self._view_changed = asyncio.Event()
        self._refresh_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._keepalive_task: asyncio.Task[None] | None = None
        self._select_lock = asyncio.Lock()
        self._selecting = False
        self._last_own = float("-inf")
        # Hold: after a silent key or a source selection (except the home menu) the reported state is wrong
        # (F2 in selector.py), so responses are ignored until the next event. Only a radio view still
        # adds the details of FM, see _apply_during_hold.
        self._status_stale = False
        self._silent_at = float("-inf")
        # Our last key that leaves the source alone (not in SOURCE_KEYS): an event within
        # OWN_ACTION_WINDOW after it belongs to it, and does not end the stale state.
        self._last_plain_key = float("-inf")
        # The source we assume for an external input that nobody selected (the device does not name it), and
        # the last known source from before a restart of Home Assistant; see _assume_external.
        self._external_source = external_source if external_source in EXTERNAL_SOURCES else None
        self._restored_source: str | None = None
        self._woke_at = float("-inf")
        self._missed_checks = 0
        self._power_task: asyncio.Task[None] | None = None
        self._started = False
        self._closed = False

    @property
    def host(self) -> str:
        return self._host

    def restore_source(self, source: str | None) -> None:
        """The last known source from before a restart; used while the device can't tell the current one."""
        if source not in SOURCES or source == SOURCE_HOME:
            return
        self._restored_source = source
        state = self.state
        if state.view == VIEW_RADIO and self._radio_report_is_old():  # the first answer was faster
            self._hold_restored()
            return
        if state.view == VIEW_EXTERNAL and not state.source_certain:  # the first answer was faster
            before = state.source
            state.source = SOURCE_EXTERNAL
            self._assume_external(None)
            if state.source != before:
                self._notify()

    # --- life cycle ---------------------------------------------------------

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(callback)

        return remove

    async def start(self) -> None:
        """Open UDP and start the periodic check; does nothing when started, RuntimeError after stop()."""
        if self._closed:
            raise RuntimeError("this RoapDevice is stopped, create a new one")
        if self._started:
            return
        port = await self._transport.open(self._local_port, self._bind_host)
        self._started = True
        _LOGGER.debug("LG ROAP %s: local UDP port %s", self.host, port)
        self._keepalive_task = asyncio.get_running_loop().create_task(self._keepalive_loop())

    async def stop(self) -> None:
        self._closed = True  # from now on nothing gets scheduled (_schedule_refresh, _spawn)
        self._power_task = None
        self._status_stale = False
        if self._refresh_handle is not None:
            self._refresh_handle.cancel()
            self._refresh_handle = None
        tasks = list(self._tasks)
        if self._keepalive_task is not None:
            tasks.append(self._keepalive_task)
            self._keepalive_task = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._view_future is not None and not self._view_future.done():
            self._view_future.set_result(_NO_ANSWER)
        await self._transport.aclose()  # the port is free before we return

    # --- control ------------------------------------------------------------

    async def press(self, name: str) -> None:
        """Send a key (down and up); ValueError when the key is not allowed."""
        code = key_code(name)
        self._view_changed.clear()
        if name not in SOURCE_KEYS:
            self._last_plain_key = time.monotonic()
        if name not in SOURCE_KEYS or self._selecting:
            self._last_own = time.monotonic()
        if name in SOURCE_KEYS:
            self._woke_at = float("-inf")  # from now on, the device is not on the source it started with
        self._transport.send(protocol.encode_key(code, protocol.ACTION_DOWN))
        if name in SILENT_KEYS and self.state.available:
            self._silent_key_sent(name)
        await asyncio.sleep(self._key_gap)
        self._transport.send(protocol.encode_key(code, protocol.ACTION_UP))

    async def toggle_mute(self) -> None:
        known = self.state.available
        await self.press("MUTE")
        if not known:  # no answer: the key is sent, the assumed mute state stays
            return
        self.state.muted_assumed = not self.state.muted_assumed
        self._notify()

    async def power_off(self) -> None:
        """POWER is a toggle: only send it when the device answers and is not already switching off."""
        if not self.state.available:
            return
        if self._power_task is not None and not self._power_task.done():
            return  # a second press while we wait would switch it on again
        # create the task before the key press, so a concurrent call does not send POWER twice
        task = self._spawn(self._confirm_off())
        self._power_task = task
        try:
            await self.press("POWER")
        except BaseException:
            if task is not None:
                task.cancel()
            if self._power_task is task:
                self._power_task = None
            raise

    async def select_source(self, source: str) -> None:
        if source not in SOURCES:
            raise ValueError(f"unknown source: {source}")
        if not self.state.available:
            raise SelectorError("the device is off")
        async with self._select_lock:
            self._selecting = True
            self._woke_at = float("-inf")  # from now on, the device is not on the source it started with
            if self._refresh_handle is not None:
                self._refresh_handle.cancel()
                self._refresh_handle = None
            try:
                info = await _select_source(self, source)
            except SelectorError as err:
                _LOGGER.warning("LG ROAP %s: source %s not selected: %s", self.host, source, err)
                self._selection_failed()
                raise
            except BaseException as err:
                # interrupted after silent keys (ConnectionError, cancelled task): the real source is unknown
                _LOGGER.debug("LG ROAP %s: selecting source %s interrupted (%r)", self.host, source, err)
                self._selection_failed()
                raise
            finally:
                self._selecting = False
            if source == SOURCE_HOME:
                # the menu is confirmed, and HOME corrects the reported state (F2)
                self._status_stale = False
                apply_sync(self.state, info, own_action=True, event_driven=False)
            else:
                self._hold_selected(source)
            self._notify()

    # --- interface for the selector -----------------------------------------

    async def query_view(self) -> tuple[bool, SyncInfo | None]:
        """Ask for SYNC_STATUS_INFO; (False, None) is no answer, (True, None) an external input."""
        fut = self._view_future
        if fut is None or fut.done():
            fut = asyncio.get_running_loop().create_future()
            self._view_future = fut
            try:
                self._transport.send(protocol.encode_demand(protocol.DEMAND_SYNC_STATUS_INFO))
            except ConnectionError:
                fut.set_result(_NO_ANSWER)
        try:
            result = await asyncio.wait_for(asyncio.shield(fut), self._response_timeout)
        except TimeoutError:
            if not fut.done():
                fut.set_result(_NO_ANSWER)
            result = fut.result()
        if result is _NO_ANSWER:
            return False, None
        return True, result

    async def wait_view_change(self, timeout: float) -> bool:
        """Wait for the first event, and then until the series of events ends."""
        try:
            await asyncio.wait_for(self._view_changed.wait(), timeout)
        except TimeoutError:
            return False
        deadline = time.monotonic() + SETTLE_LIMIT
        while time.monotonic() < deadline:
            self._view_changed.clear()
            try:
                await asyncio.wait_for(self._view_changed.wait(), self._debounce)
            except TimeoutError:
                break
        return True

    # --- receiving ----------------------------------------------------------

    def _on_datagram(self, data: bytes) -> None:
        try:
            msg = protocol.decode(data)
        except DecodeError as err:
            _LOGGER.debug("LG ROAP %s: invalid packet (%s)", self.host, err)
            return
        if msg is None:
            return
        try:
            self._mark_alive()
            if isinstance(msg, Event):
                self._on_event(msg)
            elif isinstance(msg, DemandResponse):
                self._on_demand(msg)
        except Exception:  # drop the packet, keep receiving
            _LOGGER.exception("LG ROAP %s: error while handling a packet", self.host)

    def _mark_alive(self) -> None:
        self._missed_checks = 0
        if self.state.available:
            return
        self.state.available = True
        self._status_stale = False
        self._woke_at = time.monotonic()
        _LOGGER.info("LG ROAP %s is on", self.host)
        self._send_quiet(protocol.encode_demand(protocol.DEMAND_SP_INFO))
        self._notify()

    def _on_event(self, event: Event) -> None:
        if event.event_type != protocol.EVENT_PLAYBACK_STATUS:
            _LOGGER.debug("LG ROAP %s: event %s, status %s", self.host, event.event_type, event.status)
        if event.event_type == protocol.EVENT_PLAYBACK_STATUS:
            value = event.status.get(protocol.STATUS_PLAYBACK)
            if value is not None and apply_playback(self.state, value):
                self._notify()
            return
        if event.event_type != protocol.EVENT_SYNC_STATUS:
            return
        self._view_changed.set()
        now = time.monotonic()
        if (
            self._status_stale
            and now - self._silent_at >= SILENT_GUARD
            and now - self._last_plain_key >= OWN_ACTION_WINDOW
        ):
            # an event means the device updated its state, unless it belongs to our own key
            self._status_stale = False
        if self._selecting:
            return
        self._schedule_refresh(self._debounce)

    def _on_demand(self, resp: DemandResponse) -> None:
        if resp.demand_type == protocol.DEMAND_SP_INFO:
            if resp.n_data and resp.n_data != self.state.sample_rate:
                self.state.sample_rate = resp.n_data
                self._notify()
            return
        if resp.demand_type != protocol.DEMAND_SYNC_STATUS_INFO:
            return
        code = resp.result.get(protocol.RESULT_SYNC_STATUS_INFO, protocol.SYNC_INFO_OK)
        if code == protocol.SYNC_INFO_FAIL:
            self._resolve_view(None)
            return
        if code in (protocol.SYNC_INFO_TEXT, protocol.SYNC_INFO_TOUCH):
            self._resolve_view(SyncInfo(VIEW_APP))
            return
        payload = self._assembler.add(resp)
        if payload is not None:
            info = parse_sync_status(payload.decode("utf-8", errors="replace"))
            if info.view and info.view not in _KNOWN_VIEWS:
                _LOGGER.debug(
                    "LG ROAP %s: unknown view type %r (values: %s)", self.host, info.view, sorted(info.values)
                )
            self._resolve_view(info)

    def _resolve_view(self, info: SyncInfo | None) -> None:
        fut = self._view_future
        if fut is not None and not fut.done():
            fut.set_result(info)

    # --- refreshing the state -----------------------------------------------

    def _schedule_refresh(self, delay: float) -> None:
        if self._closed:
            return
        if self._refresh_handle is not None:
            self._refresh_handle.cancel()
        self._refresh_handle = asyncio.get_running_loop().call_later(delay, self._start_refresh)

    def _start_refresh(self) -> None:
        self._refresh_handle = None
        self._spawn(self._refresh())

    async def _refresh(self) -> None:
        answered, info = await self.query_view()
        if answered and not self._selecting:
            self._apply(info, event_driven=True)

    async def _keepalive_loop(self) -> None:
        while True:
            try:
                await self._check()
            except Exception:  # CancelledError passes; the loop goes on
                _LOGGER.exception("LG ROAP %s: error in the periodic check", self.host)
            await asyncio.sleep(self._keepalive)

    async def _check(self) -> None:
        if self._selecting:
            return
        answered, info = await self.query_view()
        if answered:
            if not self._selecting:
                self._apply(info, event_driven=False)
            return
        if not self.state.available:
            self._restored_source = None  # it was switched off in the meantime
            return
        self._missed_checks += 1
        if self._missed_checks >= self._missed_limit:
            self._set_off()

    async def _confirm_off(self) -> None:
        for _ in range(5):
            await asyncio.sleep(self._confirm_interval)
            if not self.state.available:
                return
            answered, _ = await self.query_view()
            if not answered:
                self._set_off()
                return
        _LOGGER.warning("LG ROAP %s did not switch off after POWER", self.host)

    def _apply(self, info: SyncInfo | None, *, event_driven: bool) -> None:
        if self._status_stale:
            self._apply_during_hold(info)
            return
        if info is not None and info.view == VIEW_RADIO and self._radio_report_is_old():
            self._hold_restored()
            return
        before = astuple(self.state)
        view_before, source_before = self.state.view, self.state.source
        own = time.monotonic() - self._last_own < OWN_ACTION_WINDOW
        apply_sync(self.state, info, own_action=own, event_driven=event_driven)
        if self.state.source == SOURCE_EXTERNAL and source_before != SOURCE_UNKNOWN:  # not after a failed selection
            self._assume_external(view_before)
        if astuple(self.state) != before:
            self._notify()

    def _radio_report_is_old(self) -> bool:
        """Whether a radio view is probably from before the silent OPTICAL key (F3 in selector.py).

        A new connection gets the last report of the device. When the source was an external input before the
        restart of Home Assistant, that report can't be told from a real change to the radio meanwhile.
        """
        waking = time.monotonic() - self._woke_at < WAKE_WINDOW
        return waking and self._restored_source in EXTERNAL_SOURCES

    def _hold_restored(self) -> None:
        """Keep the restored source, not certain, and ignore the old report until the next event."""
        state = self.state
        before = astuple(state)
        state.view = VIEW_EXTERNAL
        state.source = self._restored_source
        state.source_certain = False
        state.radio = {}
        state.media = {}
        state.playback = None
        self._status_stale = True
        self._silent_at = time.monotonic()
        if astuple(state) != before:
            self._notify()

    def _assume_external(self, view_before: str | None) -> None:
        """Assume the source of an external input; it stays marked as not certain.

        Only after switching on or connecting, and from the home menu. After FUNCTION on the remote control
        the input is another one, so there we don't guess.
        """
        waking = time.monotonic() - self._woke_at < WAKE_WINDOW
        if not waking and view_before not in (None, VIEW_HOME):
            return
        source = self._external_source
        if waking and self._restored_source is not None:
            # FM reported as an external input: the report is wrong (F2), and we can't tell what is on
            source = self._restored_source if self._restored_source in EXTERNAL_SOURCES else None
        if source is not None:
            self.state.source = source
            self.state.source_certain = False

    def _apply_during_hold(self, info: SyncInfo | None) -> None:
        """During hold the source stays; on FM a radio view only adds the details of the radio."""
        state = self.state
        if state.source != SOURCE_FM or info is None or info.view != VIEW_RADIO:
            _LOGGER.debug("LG ROAP %s: response ignored, the reported state is stale", self.host)
            return
        radio = {k: info.values[k] for k in RADIO_KEYS if k in info.values}
        if (state.view, state.radio) != (VIEW_RADIO, radio):
            state.view = VIEW_RADIO
            state.radio = radio
            self._notify()

    def _selection_failed(self) -> None:
        """Selection failed or interrupted: unknown source, no hold, so the next response applies again."""
        self.state.source = SOURCE_UNKNOWN
        self.state.source_certain = False
        self._status_stale = False
        self._notify()

    def _hold_selected(self, source: str) -> None:
        """After a selection (except the home menu) the selected source is the truth (F2), and hold starts.

        SILENT_GUARD starts now, after the last key, so events of our own FUNCTION steps do not end the
        hold. The FM frequency stays empty until a radio view reports it (_apply_during_hold).
        """
        state = self.state
        state.available = True
        state.source = source
        state.source_certain = True
        state.media = {}
        if source == SOURCE_FM:
            state.view = VIEW_RADIO
            state.playback = "playing"
        else:
            state.view = VIEW_EXTERNAL
            state.radio = {}
            state.playback = None
        self._status_stale = True
        self._silent_at = time.monotonic()

    def _set_off(self) -> None:
        self._missed_checks = 0
        self._status_stale = False
        self._restored_source = None
        if not self.state.available:
            return
        self.state.reset()
        _LOGGER.info("LG ROAP %s is off or unavailable", self.host)
        self._notify()

    def _silent_key_sent(self, name: str) -> None:
        """A silent key is not reported; outside of a selection, apply the state we expect."""
        self._status_stale = True
        self._silent_at = time.monotonic()
        if self._selecting:
            return
        state = self.state
        state.source_certain = True
        state.radio = {}
        state.media = {}
        if name == "TUNER":
            state.source = SOURCE_FM
            state.view = VIEW_RADIO
            state.playback = "playing"
        else:
            state.source = SOURCE_OPTICAL
            state.view = VIEW_EXTERNAL
            state.playback = None
        self._notify()

    # --- helpers ------------------------------------------------------------

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # a listener must not break receiving
                _LOGGER.exception("LG ROAP %s: error in a listener", self.host)

    def _send_quiet(self, data: bytes) -> None:
        with contextlib.suppress(ConnectionError):
            self._transport.send(data)

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None] | None:
        if self._closed:
            coro.close()  # nothing gets scheduled after stop()
            return None
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(self._log_task_error)
        return task

    def _log_task_error(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and task.exception() is not None:
            _LOGGER.error("LG ROAP %s: a task failed", self.host, exc_info=task.exception())


async def query_once(
    host: str,
    *,
    device_port: int = 9741,
    local_port: int = 9741,
    bind_host: str = "0.0.0.0",
    timeout: float = 2.0,
) -> bool:
    """Check once that an LG ROAP device answers on this IP address (for the config flow)."""
    loop = asyncio.get_running_loop()
    answered: asyncio.Future[bool] = loop.create_future()

    def on_message(data: bytes) -> None:
        try:
            msg = protocol.decode(data)
        except DecodeError:
            return
        if msg is not None and not answered.done():
            answered.set_result(True)

    transport = RoapTransport(host, device_port, on_message)
    try:
        await transport.open(local_port, bind_host)
    except OSError as err:
        _LOGGER.debug("LG ROAP %s: cannot open the UDP connection (%s)", host, err)
        return False
    try:
        transport.send(protocol.encode_demand(protocol.DEMAND_SYNC_STATUS_INFO))
        try:
            return await asyncio.wait_for(answered, timeout)
        except TimeoutError:
            return False
    except OSError as err:
        _LOGGER.debug("LG ROAP %s: cannot send the request (%s)", host, err)
        return False
    finally:
        await transport.aclose()
