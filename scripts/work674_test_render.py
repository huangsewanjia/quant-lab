"""WORK-674 unit checks for the renderer and panel filters (plain asserts, no pytest).

Run: python scripts/work674_test_render.py
"""
from __future__ import annotations

import numpy as np

from work674_panel import FEAT_IX, WIN
from work674_render import H, SPEC_CHANNELS, W, render_batch, render_window


def synthetic_window(up: bool = True) -> np.ndarray:
    win = np.zeros((WIN, 23), dtype=np.float32)
    base = 10.0
    for j in range(WIN):
        drift = 0.10 if up else -0.10
        o = base + drift * j
        c = o + (0.05 if up else -0.05)
        win[j, FEAT_IX["o"]] = o
        win[j, FEAT_IX["c"]] = c
        win[j, FEAT_IX["h"]] = max(o, c) + 0.03
        win[j, FEAT_IX["l"]] = min(o, c) - 0.03
        win[j, FEAT_IX["v"]] = 100 + 5 * j
        win[j, FEAT_IX["sma5"]] = o + 0.1
        win[j, FEAT_IX["sma10"]] = o + 0.2
        win[j, FEAT_IX["sma20"]] = o + 0.3
        win[j, FEAT_IX["adx"]] = 20 + j
        win[j, FEAT_IX["pdi"]] = 25 + j
        win[j, FEAT_IX["mdi"]] = 20 - 0.1 * j
        win[j, FEAT_IX["dif"]] = 0.01 * j
        win[j, FEAT_IX["dea"]] = 0.008 * j
        win[j, FEAT_IX["hist"]] = 0.002 * j
        win[j, FEAT_IX["rsi5"]] = 50 + j
        win[j, FEAT_IX["rsi10"]] = 50 - j
        win[j, FEAT_IX["rsi20"]] = 50.0
        win[j, FEAT_IX["k"]] = 40 + j
        win[j, FEAT_IX["d"]] = 45.0
        win[j, FEAT_IX["bbmid"]] = o
        win[j, FEAT_IX["bbhalf"]] = 0.2
        win[j, FEAT_IX["atrmid"]] = o
        win[j, FEAT_IX["atrhalf"]] = 0.15
    return win


def test_shapes_and_range():
    win = synthetic_window()
    for spec, chans in SPEC_CHANNELS.items():
        img = render_window(win, chans)
        assert img.shape == (len(chans), H, W), (spec, img.shape)
        assert img.dtype == np.uint8
        assert img.min() >= 0 and img.max() <= 255
        assert img.sum() > 0, f"{spec}: blank image"


def test_determinism():
    win = synthetic_window()
    a = render_window(win, SPEC_CHANNELS["ohlc_trend"])
    b = render_window(win, SPEC_CHANNELS["ohlc_trend"])
    assert np.array_equal(a, b)


def test_nan_rejected():
    win = synthetic_window()
    win[3, FEAT_IX["c"]] = np.nan
    try:
        render_window(win, [0])
    except ValueError:
        return
    raise AssertionError("NaN window must raise")


def test_candle_orientation_and_monotonicity():
    up = render_window(synthetic_window(True), [0])[0]
    down = render_window(synthetic_window(False), [0])[0]
    # closing price rises in the up-window -> close markers move towards row 0 over time
    col = 58
    up_rows = np.flatnonzero(up[:, col])
    dn_rows = np.flatnonzero(down[:, col])
    assert up_rows.min() < up[0, :].size and dn_rows.max() > up_rows.max()
    # up candles are drawn brighter than down candles
    assert up.max() > down.max()


def test_volume_bar_height():
    win = synthetic_window()
    img = render_window(win, [1])[0]
    h0 = np.flatnonzero(img[:, 1]).size
    h19 = np.flatnonzero(img[:, 58]).size
    assert h19 > h0 > 0, (h0, h19)


def test_batch_matches_single():
    rng = np.random.RandomState(7)
    P = {"feat": np.zeros((3, WIN + 40, 23), np.float32)}
    for i in range(3):
        base = 10 + 5 * rng.rand()
        px = base * np.cumprod(1 + 0.01 * rng.randn(WIN + 40))
        hi = px * 1.01
        lo = px * 0.99
        P["feat"][i, :, FEAT_IX["o"]] = px
        P["feat"][i, :, FEAT_IX["c"]] = px * (1 + 0.002 * rng.randn(WIN + 40))
        P["feat"][i, :, FEAT_IX["h"]] = hi
        P["feat"][i, :, FEAT_IX["l"]] = lo
        P["feat"][i, :, FEAT_IX["v"]] = 100 * rng.rand(WIN + 40) + 1
        P["feat"][i, :, FEAT_IX["sma5"]] = px * 1.001
        P["feat"][i, :, FEAT_IX["sma10"]] = px * 1.002
        P["feat"][i, :, FEAT_IX["sma20"]] = px * 1.003
        P["feat"][i, :, FEAT_IX["adx"]] = 50 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["pdi"]] = 50 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["mdi"]] = 50 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["dif"]] = 0.05 * rng.randn(WIN + 40)
        P["feat"][i, :, FEAT_IX["dea"]] = 0.04 * rng.randn(WIN + 40)
        P["feat"][i, :, FEAT_IX["hist"]] = 0.01 * rng.randn(WIN + 40)
        P["feat"][i, :, FEAT_IX["rsi5"]] = 100 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["rsi10"]] = 100 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["rsi20"]] = 100 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["k"]] = 100 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["d"]] = 100 * rng.rand(WIN + 40)
        P["feat"][i, :, FEAT_IX["bbmid"]] = px
        P["feat"][i, :, FEAT_IX["bbhalf"]] = 0.2
        P["feat"][i, :, FEAT_IX["atrmid"]] = px
        P["feat"][i, :, FEAT_IX["atrhalf"]] = 0.15
    stock = np.array([0, 1, 2])
    row = np.array([WIN + 5, WIN + 6, WIN + 7])
    for chans in ([0], [0, 1], [0, 2, 3, 4], [0, 5, 6], [0, 7, 8]):
        batch = render_batch(P, stock, row, chans)
        for b in range(3):
            single = render_window(P["feat"][stock[b], row[b] - WIN + 1 : row[b] + 1], chans)
            d = np.abs(batch[b].astype(int) - single.astype(int)).max()
            assert d == 0, f"channels {chans} sample {b}: max diff {d}"


def test_batch_render_consistency():
    win = synthetic_window()
    P = {"feat": np.zeros((2, WIN + 5, 23), np.float32)}
    P["feat"][0, :WIN] = win
    P["feat"][1, :WIN] = win[::-1]
    out = render_batch(P, np.array([0, 1]), np.array([WIN - 1, WIN - 1]), [0, 1])
    assert out.shape == (2, 2, H, W)
    assert np.array_equal(out[0], render_window(win, [0, 1]))


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for f in fns:
        f()
        print("ok", f.__name__)
    print(f"{len(fns)} checks passed")
