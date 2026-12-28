"""Selecting a source by its real position, as shown on the display of an LHB755.

F1 - The transitions are deterministic, with the TV on or off:
- OPTICAL switches to the optical input from FM, Bluetooth, LG TV, AUX, the home menu, and ARC; on the
  optical input it opens the home menu (verified with the TV off), and that can switch on the TV (F4);
- TUNER switches to FM from optical, Bluetooth, LG TV, AUX, and the home menu; on FM it changes nothing
  (from ARC not verified);
- FUNCTION goes from optical to FM, and on: FM, Bluetooth, LG TV (= LG Sound Sync), AUX, home menu.
F2 - The reported state can't confirm a selection. With a signal on the optical input, the reports of the
device stay wrong after a silent key (OPTICAL, or TUNER without an event): FUNCTION then sends one event,
and SYNC_STATUS_INFO returns FAIL (external input), also on FM. Only the home menu or ARC corrects it.
F3 - Every FUNCTION press sends at least one SYNC_STATUS event; OPTICAL and TUNER send none (exceptions:
OPTICAL from the home menu and on the optical input, and TUNER from the home menu and sometimes from
Bluetooth). A key pressed while the device is still switching gets lost, hence the pauses.
F4 - The home menu takes 1.8 to 8.1 s to load. HOME can switch on the TV, so it is only used when the user
selects the home menu.

What we do (without checking the state, except for the home menu):
- Optical: TUNER, pause, OPTICAL, pause. The device can be on the optical input without us knowing, so OPTICAL
  is never the first key (F1). If TUNER does nothing on ARC, OPTICAL still switches to the optical input;
- FM radio: as optical, then TUNER, pause, TUNER, pause (the second TUNER covers a lost first one);
- Bluetooth, LG Sound Sync, AUX: as FM, then 1, 2, or 3 FUNCTION steps; a step without an event is an error;
- Home menu: HOME once, then wait and ask within HOME_TIMEOUT until the view is home.
HOME is never pressed for another source. INPUT (47) is never used.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from .state import (
    SOURCE_AUX,
    SOURCE_BT,
    SOURCE_FM,
    SOURCE_HOME,
    SOURCE_LGSS,
    SOURCE_OPTICAL,
    VIEW_HOME,
)
from .sync_xml import SyncInfo

# Pause after the first TUNER, before OPTICAL; a lost OPTICAL would leave the device on FM.
ANCHOR_SETTLE = 2.5
# Pause after the silent OPTICAL, before the device accepts the next key (F3).
OPTICAL_SETTLE = 2.0
# Pause after the silent TUNER (F3).
TUNER_SETTLE = 1.5
# Pause before every FUNCTION step (F3).
STEP_GAP = 1.0
# How long to wait for an event after FUNCTION (measured: 0.74 s), and one step of waiting for the menu.
STEP_TIMEOUT = 3.0
# Budget for loading the home menu (measured: 1.8 to 8.1 s, F4).
HOME_TIMEOUT = 12.0
# FUNCTION steps from FM to the source (F1).
FUNCTION_AFTER_FM: dict[str, int] = {SOURCE_BT: 1, SOURCE_LGSS: 2, SOURCE_AUX: 3}


class SelectorError(Exception):
    """The source could not be selected (a step without an event, or no answer)."""


class SourceIO(Protocol):
    async def press(self, name: str) -> None: ...

    async def query_view(self) -> tuple[bool, SyncInfo | None]: ...

    async def wait_view_change(self, timeout: float) -> bool: ...


def _is(info: SyncInfo | None, view: str) -> bool:
    return info is not None and info.view == view


async def _press_and_settle(io: SourceIO, name: str, settle: float) -> None:
    """A silent key (F3) and a pause to settle; the response is not read (F2)."""
    await io.press(name)
    await asyncio.sleep(settle)


async def _select_optical(io: SourceIO) -> None:
    """TUNER (leaves the optical input, where OPTICAL would open the home menu), then OPTICAL."""
    await _press_and_settle(io, "TUNER", ANCHOR_SETTLE)
    await _press_and_settle(io, "OPTICAL", OPTICAL_SETTLE)


async def _select_fm(io: SourceIO) -> None:
    """The optical input (from any source), TUNER (to FM), TUNER again (changes nothing on FM)."""
    await _select_optical(io)
    await _press_and_settle(io, "TUNER", TUNER_SETTLE)
    await _press_and_settle(io, "TUNER", TUNER_SETTLE)


async def _function_steps(io: SourceIO, steps: int) -> None:
    """FUNCTION steps from FM; each one has to send an event (F3), the state is not checked (F2)."""
    for step in range(1, steps + 1):
        await asyncio.sleep(STEP_GAP)
        await io.press("FUNCTION")
        changed = await io.wait_view_change(STEP_TIMEOUT)
        if not changed:
            raise SelectorError(f"FUNCTION step {step} of {steps} without an event, the key press may be lost")


async def _select_home(io: SourceIO) -> SyncInfo:
    """Press HOME exactly once, and wait for the menu.

    The budget counts the wait limits, not the clock. No event is required: when the menu is already
    open, none arrives. HOME corrects the reported state (F2), so here we can ask for the view.
    """
    await io.press("HOME")
    budget = HOME_TIMEOUT
    while budget > 0:
        # with STEP_TIMEOUT <= 0 the budget would never run out: then wait once for all of it
        step = min(STEP_TIMEOUT, budget) if STEP_TIMEOUT > 0 else budget
        budget -= step
        await io.wait_view_change(step)
        answered, info = await io.query_view()
        if not answered:
            raise SelectorError("the device did not answer after HOME")
        if _is(info, VIEW_HOME):
            return info
    raise SelectorError("the device does not show the menu after HOME")


async def select_source(io: SourceIO, source: str) -> SyncInfo | None:
    """Select a source; returns the confirmed view for the home menu, else None (not confirmed, F2)."""
    if source == SOURCE_HOME:
        return await _select_home(io)
    if source == SOURCE_OPTICAL:
        await _select_optical(io)
        return None
    steps = 0 if source == SOURCE_FM else FUNCTION_AFTER_FM.get(source)
    if steps is None:
        raise ValueError(f"unknown source: {source}")
    await _select_fm(io)
    await _function_steps(io, steps)
    return None
