"""Shared helpers of the tests: the path to the roap package, and waiting for a condition."""

from __future__ import annotations

import asyncio
import pathlib
import sys
import time
from typing import Callable

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "lg_roap"

if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))


async def wait_until(condition: Callable[[], bool], timeout: float = 2.0) -> None:
    """Wait until the condition is true, else raise AssertionError."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"condition not met within {timeout:.1f} s")
