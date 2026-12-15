"""Max-min fair bandwidth sharing, simulated on a fake clock and a fake link."""

from __future__ import annotations

import math

import pytest

from ytdpro.core import bandwidth
from ytdpro.core.bandwidth import Governor, water_fill


def test_water_fill():
    assert water_fill(10, [math.inf, math.inf]) == 5
    assert water_fill(10, [1, math.inf, math.inf]) == 4.5
    assert math.isinf(water_fill(10, [1, 2]))


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(bandwidth.time, "monotonic", c)
    return c


def simulate(clock, gov, flows, link, seconds=40, dt=0.05, handles=None):
    """flows: list of (weight, server_limit). TCP-like: the link is split by
    weight (connections), each flow clamped to min(its cap, its server).
    ``link`` may be a function of the elapsed time."""
    handles = handles or [gov.open() for _ in flows]
    link_at = link if callable(link) else (lambda _t: link)
    totals = [float(h._delta._last) for h in handles]
    history = []
    for step in range(int(seconds / dt)):
        link = link_at(step * dt)
        limits = [min(h.cap or math.inf, server)
                  for h, (_, server) in zip(handles, flows, strict=True)]
        rates = [0.0] * len(flows)
        free, open_ = link, set(range(len(flows)))
        while open_ and free > 1e-9:
            weight = sum(flows[i][0] for i in open_)
            share = {i: free * flows[i][0] / weight for i in open_}
            capped = {i for i in open_ if rates[i] + share[i] >= limits[i]}
            if not capped:
                for i in open_:
                    rates[i] += share[i]
                break
            for i in capped:
                free -= limits[i] - rates[i]
                rates[i] = limits[i]
            open_ -= capped
        clock.now += dt
        for i, h in enumerate(handles):
            totals[i] += rates[i] * dt
            h.account(int(totals[i]))
        history.append(rates)
    # Average over the last 10 s.
    tail = history[-int(10 / dt):]
    return [sum(r[i] for r in tail) / len(tail) for i in range(len(flows))], handles


MB = 1024 * 1024


def test_unequal_connections_end_up_with_equal_shares(clock):
    # One HLS download with 4 connections and two single-connection ones.
    rates, _ = simulate(clock, Governor(), [(4, math.inf), (1, math.inf), (1, math.inf)],
                     link=12 * MB)
    assert sum(rates) > 0.9 * 12 * MB  # the link stays (nearly) full
    assert max(rates) / min(rates) < 1.35  # unthrottled, it would be 4:1:1


def test_a_slow_server_does_not_drag_the_others_down(clock):
    rates, _ = simulate(clock, Governor(), [(1, 0.5 * MB), (4, math.inf), (1, math.inf)],
                     link=10 * MB)
    assert rates[0] == pytest.approx(0.5 * MB, rel=0.05)
    assert rates[1] == pytest.approx(rates[2], rel=0.3)
    assert sum(rates) > 0.9 * 10 * MB


def test_total_limit_is_shared_equally_and_exactly(clock):
    gov = Governor()
    gov.set_total_limit(3 * MB)
    rates, _ = simulate(clock, gov, [(4, math.inf), (1, math.inf), (1, math.inf)], link=50 * MB)
    assert sum(rates) == pytest.approx(3 * MB, rel=0.1)
    for r in rates:
        assert r == pytest.approx(1 * MB, rel=0.15)


def test_one_download_alone_is_never_throttled(clock):
    gov = Governor()
    rates, _ = simulate(clock, gov, [(1, math.inf)], link=20 * MB, seconds=5)
    assert rates[0] == pytest.approx(20 * MB, rel=0.01)


def test_two_fragmented_against_one_single_stream(clock):
    # 4:4:1 connections: the single stream starts with ~11% of the link.
    rates, _ = simulate(clock, Governor(), [(4, math.inf), (4, math.inf), (1, math.inf)],
                        link=12 * MB)
    assert sum(rates) > 0.9 * 12 * MB
    assert max(rates) / min(rates) < 1.35


def test_follows_a_link_that_slows_down_and_recovers(clock):
    gov = Governor()
    flows = [(4, math.inf), (1, math.inf), (1, math.inf)]
    rates, handles = simulate(clock, gov, flows, link=12 * MB, seconds=20)
    rates, handles = simulate(clock, gov, flows, link=4 * MB, seconds=40, handles=handles)
    assert sum(rates) > 0.9 * 4 * MB
    assert max(rates) / min(rates) < 1.35
    rates, _ = simulate(clock, gov, flows, link=12 * MB, seconds=40, handles=handles)
    assert sum(rates) > 0.9 * 12 * MB
    assert max(rates) / min(rates) < 1.35


def test_a_server_that_speeds_up_gets_its_share_back(clock):
    gov = Governor()
    rates, handles = simulate(clock, gov, [(1, 0.5 * MB), (4, math.inf), (1, math.inf)],
                              link=9 * MB, seconds=30)
    rates, _ = simulate(clock, gov, [(1, math.inf), (4, math.inf), (1, math.inf)],
                        link=9 * MB, seconds=40, handles=handles)
    assert sum(rates) > 0.9 * 9 * MB
    assert max(rates) / min(rates) < 1.35
