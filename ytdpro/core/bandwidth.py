"""Fair sharing of bandwidth between downloads that run at the same time.

Left alone, parallel downloads do not share a connection evenly: a fragmented
(HLS/DASH) download opens several connections at once and takes several times
the bandwidth of a single-stream one. And yt-dlp's own ``ratelimit`` cannot
fix that: fragmented downloads copy it once at the start and apply it per
fragment thread, so a limit of 1 MB/s can become 4 MB/s.

The :class:`Governor` instead throttles each download from its progress hook,
which yt-dlp calls on the downloading thread for every block. Once a second it
re-divides the available bandwidth max-min fairly:

* downloads that use less than their share because something else limits
  them (a slow server) keep what they use;
* what is left is split equally between the rest.

With no total limit, "available" is the most the downloads recently achieved
together. Telling a slow-server download from one that is merely crowded out
(by another download's extra connections) is the subtle part: both run below
their share. The difference is that a crowded-out download takes up any
bandwidth that frees up. So a download only counts as limited elsewhere when
it stays below its share while the link has room to spare.

With a total speed limit the same division is applied to that limit, which
also makes the limit exact for fragmented downloads. A single active download
is never throttled except by a total limit.

Downloads run in child processes (see :mod:`ytdpro.core.child`): the parent's
governor accounts for each child's progress with :meth:`Flow.account` and hands
the child its cap through ``Flow.on_cap``; the child enforces it with a
:class:`ChildThrottle`. In-process callers use :meth:`Flow.report`, which does
both.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable

TICK_S = 1.0  # how often shares are recomputed
HEADROOM = 0.10  # unlimited mode: let each share exceed the fair level by this much
SATISFIED = 0.8  # a download below this fraction of its cap is not being held back
SPARE = 0.9  # unlimited mode: below this fraction of the recent peak, the link has room
PEAK_DECAY = 0.98  # per tick: the remembered peak follows a slower link down
LIMITED_FOR_S = 10.0  # how long a download stays marked "limited elsewhere"
SETTLE_TICKS = 2  # ...after running below its share, with room to spare, this many ticks
MIN_RATE = 64 * 1024  # never throttle anything below this (bytes/s)
BURST_S = 0.25  # token-bucket depth, in seconds of the cap
IDLE_S = 2.0  # a download with no bytes for this long does not take a share
SLEEP_SLICE_S = 0.1  # throttling sleeps in slices, so cancel and pause stay responsive


def water_fill(capacity: float, demands: list[float]) -> float:
    """The max-min fair level: ``sum(min(d, level)) == capacity``.

    Returns ``math.inf`` when the demands all fit with room to spare.
    """
    remaining = capacity
    pending = sorted(demands)
    for i, demand in enumerate(pending):
        share = remaining / (len(pending) - i)
        if demand >= share:
            return share
        remaining -= demand
    return math.inf


class _Delta:
    """Turns yt-dlp's running byte total into per-call increments.

    The total is per file, so it drops back when the next file (e.g. the audio
    stream after the video) starts.
    """

    def __init__(self) -> None:
        self._last = 0

    def __call__(self, downloaded_bytes: int) -> int:
        delta = (downloaded_bytes - self._last if downloaded_bytes >= self._last
                 else downloaded_bytes)
        self._last = downloaded_bytes
        return max(0, delta)


class TokenBucket:
    """Sleeps the calling thread to keep a byte stream under a rate. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens = 0.0
        self._refilled_at = time.monotonic()

    def consume(self, nbytes: int, cap: float | None,
                should_stop: Callable[[], bool] | None = None) -> float:
        with self._lock:
            now = time.monotonic()
            if not cap:
                self._tokens, self._refilled_at = 0.0, now
                return 0.0
            self._tokens = min(self._tokens + (now - self._refilled_at) * cap, cap * BURST_S)
            self._refilled_at = now
            self._tokens -= nbytes
            wait = -self._tokens / cap if self._tokens < 0 else 0.0
        slept = 0.0
        while slept < wait:
            if should_stop is not None and should_stop():
                break
            step = min(SLEEP_SLICE_S, wait - slept)
            time.sleep(step)
            slept += step
        return slept


class ChildThrottle:
    """The child-process side of a flow: enforce whatever cap the parent set.

    ``get_cap`` returns bytes/s, or 0 for no cap (e.g. a shared ``Value``).
    """

    def __init__(self, get_cap: Callable[[], float]) -> None:
        self._get_cap = get_cap
        self._delta = _Delta()
        self._bucket = TokenBucket()
        self._lock = threading.Lock()

    def report(self, downloaded_bytes: int,
               should_stop: Callable[[], bool] | None = None) -> float:
        with self._lock:
            delta = self._delta(downloaded_bytes)
        if not delta:
            return 0.0
        return self._bucket.consume(delta, self._get_cap() or None, should_stop)


class Flow:
    """One download's share of the bandwidth. Thread-safe."""

    def __init__(self, governor: Governor, flow_id: int) -> None:
        self._governor = governor
        self.flow_id = flow_id
        self._cap: float | None = None  # bytes/s; None = not throttled
        self.on_cap: Callable[[float | None], None] | None = None
        self.rate = 0.0  # smoothed measured rate, bytes/s
        self._window_bytes = 0
        self._delta = _Delta()
        self._last_bytes_at = 0.0
        self._limited_until = 0.0  # unlimited mode: held back by its server, not us
        self._starved_ticks = 0
        self._bucket = TokenBucket()

    @property
    def cap(self) -> float | None:
        return self._cap

    @cap.setter
    def cap(self, value: float | None) -> None:
        if value != self._cap:
            self._cap = value
            if self.on_cap is not None:
                self.on_cap(value)

    @property
    def active(self) -> bool:
        return time.monotonic() - self._last_bytes_at < IDLE_S

    def account(self, downloaded_bytes: int) -> int:
        """Record progress (yt-dlp's running total for the current file)."""
        gov = self._governor
        with gov.lock:
            delta = self._delta(downloaded_bytes)
            if delta:
                now = time.monotonic()
                self._window_bytes += delta
                self._last_bytes_at = now
                gov.maybe_recompute(now)
            return delta

    def report(self, downloaded_bytes: int,
               should_stop: Callable[[], bool] | None = None) -> float:
        """Account for progress and sleep if this download is over its share.

        Returns how long it slept.
        """
        delta = self.account(downloaded_bytes)
        if not delta:
            return 0.0
        return self._bucket.consume(delta, self.cap, should_stop)


class Governor:
    """Divides bandwidth between every open :class:`Flow`."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._flows: dict[int, Flow] = {}
        self._ids = 0
        self._total_limit = 0.0  # bytes/s; 0 = unlimited
        self._last_tick = time.monotonic()
        self._peak = 0.0  # most the downloads recently achieved together, bytes/s

    # -- configuration --------------------------------------------------
    @property
    def total_limit(self) -> float:
        return self._total_limit

    def set_total_limit(self, bytes_per_second: float) -> None:
        """0 means unlimited. Takes effect on running downloads within a second."""
        with self.lock:
            self._total_limit = max(0.0, float(bytes_per_second))
            self._recompute(time.monotonic(), force=True)

    # -- flows ----------------------------------------------------------
    def open(self) -> Flow:
        with self.lock:
            self._ids += 1
            flow = Flow(self, self._ids)
            # A newcomer starts at the current share, not unthrottled.
            caps = [f.cap for f in self._flows.values() if f.cap is not None]
            flow.cap = min(caps) if caps else self._limit_share(len(self._flows) + 1)
            self._flows[flow.flow_id] = flow
            return flow

    def close(self, flow: Flow) -> None:
        with self.lock:
            self._flows.pop(flow.flow_id, None)
            self._recompute(time.monotonic(), force=True)

    @property
    def flow_count(self) -> int:
        return len(self._flows)

    # -- the division ---------------------------------------------------
    def _limit_share(self, count: int) -> float | None:
        if not self._total_limit:
            return None
        return max(MIN_RATE, self._total_limit / max(1, count))

    def maybe_recompute(self, now: float) -> None:
        if now - self._last_tick >= TICK_S:
            self._recompute(now)

    def _recompute(self, now: float, force: bool = False) -> None:
        elapsed = now - self._last_tick
        if elapsed > 0 and not (force and elapsed < TICK_S / 2):
            for flow in self._flows.values():
                measured = flow._window_bytes / elapsed
                flow.rate = measured if flow.rate == 0 else 0.5 * flow.rate + 0.5 * measured
                flow._window_bytes = 0
            self._last_tick = now

        active = [f for f in self._flows.values() if f.active]
        if not active:
            share = self._limit_share(len(self._flows))
            for flow in self._flows.values():
                flow.cap = share
            return
        if self._total_limit:
            level = self._limited_level(active)
            headroom = 0.0
        elif len(active) == 1:
            level, headroom = None, 0.0  # alone: nothing to share with
        else:
            level = self._unlimited_level(active, now)
            # Probe for more only while every download that could use more
            # uses its whole share; otherwise the headroom would just go to
            # whoever has the most connections.
            headroom = HEADROOM if all(self._at_cap(f) or f._limited_until > now
                                       for f in active) else 0.0
        cap = None if level is None else max(MIN_RATE, level * (1 + headroom))
        for flow in self._flows.values():
            flow.cap = cap

    def _limited_level(self, active: list[Flow]) -> float:
        """Split the total limit: a download well under its cap keeps what it uses."""
        capacity = self._total_limit
        demands = [
            f.rate if f.cap is not None and f.rate < SATISFIED * f.cap else math.inf
            for f in active
        ]
        level = water_fill(capacity, demands)
        if math.isinf(level):  # all under their caps: hand out what is left over
            level = max(capacity / len(active),
                        max(demands) + (capacity - sum(demands)) / len(active))
        return level

    @staticmethod
    def _at_cap(flow: Flow) -> bool:
        return flow.cap is not None and flow.rate >= SATISFIED * flow.cap

    def _unlimited_level(self, active: list[Flow], now: float) -> float | None:
        total = sum(f.rate for f in active)
        if any(self._at_cap(f) for f in active):
            self._peak = max(self._peak * PEAK_DECAY, total)
        else:
            # Nobody is held back by us, so this total is what the link gives.
            self._peak = total
        spare = total < SPARE * self._peak
        for flow in active:
            if flow.cap is None:
                continue
            if flow.rate >= SATISFIED * flow.cap:
                flow._limited_until = 0.0  # it uses its whole share: it wants more
                flow._starved_ticks = 0
            elif spare:
                # Give it a tick to take up bandwidth that just freed up: a
                # crowded-out download does, one with a slow server does not.
                flow._starved_ticks += 1
                if flow._starved_ticks >= SETTLE_TICKS:
                    flow._limited_until = now + LIMITED_FOR_S
            else:
                flow._starved_ticks = 0
        demands = [f.rate if f._limited_until > now else math.inf for f in active]
        level = water_fill(self._peak, demands)
        return None if math.isinf(level) else level


GOVERNOR = Governor()
