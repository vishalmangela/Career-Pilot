"""Artificial delays of the sandbox services.

A test that sets ``delay_ms`` relies on the delay being *at least* that long. ``asyncio.sleep`` does not promise
it: the event loop compares timers against a clock that ticks every 15.6 ms on Windows and wakes a sleeper up to
one tick early, so a 1300 ms delay was measured as 1298.3 ms by the caller and a latency assertion failed.
"""

from __future__ import annotations

import asyncio
import time


async def hold(seconds: float) -> None:
    """Wait for at least ``seconds``, measured with the high-resolution clock."""
    if seconds <= 0:
        return
    end = time.perf_counter() + seconds
    await asyncio.sleep(seconds)
    # not a poll for something another task does: only the remainder of the same wait, usually no pass at all
    while (left := end - time.perf_counter()) > 0:  # noqa: ASYNC110
        await asyncio.sleep(left)
