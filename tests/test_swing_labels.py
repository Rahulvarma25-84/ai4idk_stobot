"""Trade-simulation rules. Run: python -m pytest tests -q"""

import numpy as np
import pytest

from swing.labels import _simulate

# Signal at bar 0 (close 100); stop 95, target 110, 3-bar horizon. Entry = bar 1 open.
SL, TP, H = 95.0, 110.0, 3


def run(o, h, l, c):
    n = len(c)
    e, oc, xp, hd = _simulate(*(np.array(x, float) for x in (o, h, l, c)),
                              np.full(n, SL), np.full(n, TP), H)
    return int(oc[0]), (None if np.isnan(xp[0]) else float(xp[0])), int(hd[0]), float(e[0])


PAD = [0, 0]


def test_target_hit():
    assert run([100, 101, 105, 108] + PAD, [100, 103, 111, 109] + PAD,
               [99, 100, 104, 107] + PAD, [100, 102, 108, 108] + PAD) == (2, 110.0, 2, 101.0)


def test_stop_assumed_first_when_both_touch_same_day():
    assert run([100, 101, 105, 108] + PAD, [100, 112, 111, 109] + PAD,
               [99, 94, 104, 107] + PAD, [100, 102, 108, 108] + PAD)[:2] == (0, 95.0)


def test_gap_through_stop_fills_at_open():
    assert run([100, 101, 90, 108] + PAD, [100, 103, 92, 109] + PAD,
               [99, 100, 88, 107] + PAD, [100, 102, 91, 108] + PAD)[:2] == (0, 90.0)


def test_time_exit_at_close():
    assert run([100, 101, 102, 103] + PAD, [100, 103, 104, 105] + PAD,
               [99, 100, 101, 102] + PAD, [100, 102, 103, 104] + PAD)[:3] == (1, 104.0, 3)


@pytest.mark.parametrize("entry_open", [111, 94])
def test_no_trade_when_entry_opens_beyond_a_level(entry_open):
    assert run([100, entry_open, 105, 108] + PAD, [100, 112, 111, 109] + PAD,
               [99, 90, 104, 107] + PAD, [100, 100, 108, 108] + PAD)[0] == -1
