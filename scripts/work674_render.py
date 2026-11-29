"""WORK-674 renderer: 20-day window -> 61x60xN uint8 multi-channel image.

Channel spec and normalisation are frozen in experiments/WORK-674/preregistration.md §5.
One implementation serves both single windows (unit tests, inspection) and batches
(training); `render_window` is exactly `render_windows` with B=1, so the two paths
cannot drift apart.
"""
from __future__ import annotations

import numpy as np

from work674_panel import FEAT_IX, WIN

H, W = 61, 60
TOP, BOT = 1, 59
ZERO_ROW = 30

SPEC_CHANNELS = {
    "ohlc": [0],
    "ohlc_vol": [0, 1],
    "ohlc_trend": [0, 2, 3, 4],
    "ohlc_mom": [0, 5, 6],
    "ohlc_vole": [0, 7, 8],
}


def _rows(vals, vmin, vmax):
    """vals (B,N); vmin/vmax (B,1) -> int32 rows (B,N), top=1, bottom=59."""
    vmin = np.asarray(vmin, np.float64)
    vmax = np.asarray(vmax, np.float64)
    span = np.where(vmax > vmin, vmax - vmin, np.nan)
    r = BOT - (vals - vmin) / span * (BOT - TOP)
    r = np.where(np.isfinite(r), r, (TOP + BOT) // 2)
    return np.clip(np.rint(r), TOP, BOT).astype(np.int32)


def _fill_rows(img, ch, mask_rows, cols, val):
    """img (B,C,H,W) uint8; mask_rows (B,H) bool; cols slice; val (B,)."""
    sub = img[:, ch, :, cols]
    v = np.asarray(val, np.uint8)
    if v.ndim == 0:
        v = np.full(img.shape[0], v, np.uint8)
    paint = np.where(mask_rows[:, :, None], v[:, None, None], np.uint8(0))
    img[:, ch, :, cols] = np.maximum(sub, paint)


def _segment(img, ch, r0, r1, j, val):
    """Rasterise one 3-column segment: per column, fill rows between the two ends."""
    a = r0.astype(np.int64)
    b = r1.astype(np.int64)
    for t in range(4):
        col = min(3 * j + 1 + t, W - 1)
        ya = np.clip(np.rint(r0 + (r1 - r0) * (t / 3.0)), 0, H - 1).astype(np.int64)
        yb = np.clip(np.rint(r0 + (r1 - r0) * ((t + 1) / 3.0)), 0, H - 1).astype(np.int64)
        lo = np.minimum(ya, yb)
        hi = np.maximum(ya, yb)
        mask = (np.arange(H)[None, :] >= lo[:, None]) & (np.arange(H)[None, :] <= hi[:, None])
        _fill_rows(img, ch, mask, slice(col, col + 1), val)
    _ = (a, b)


def _curve(img, ch, rows, val):
    for j in range(WIN - 1):
        _segment(img, ch, rows[:, j], rows[:, j + 1], j, val)


def _curve_fixed(img, ch, win, keys, intensities):
    B = win.shape[0]
    zero = np.zeros((B, 1))
    hundred = np.full((B, 1), 100.0)
    for k, val in zip(keys, intensities):
        _curve(img, ch, _rows(win[:, :, FEAT_IX[k]].astype(np.float64), zero, hundred), val)


def render_windows(win: np.ndarray, channels) -> np.ndarray:
    """win: (B, 20, 23) -> (B, C, 61, 60) uint8."""
    win = np.asarray(win, dtype=np.float64)
    if win.ndim != 3 or win.shape[1] != WIN:
        raise ValueError(f"expected (B,{WIN},F), got {win.shape}")
    if not np.isfinite(win).all():
        raise ValueError("window contains NaN/inf")
    B = win.shape[0]
    img = np.zeros((B, len(channels), H, W), np.uint8)
    arh = np.arange(H)[None, :]
    for ci, ch in enumerate(channels):
        if ch == 0:
            o, h, l, c = (win[:, :, FEAT_IX[k]] for k in ("o", "h", "l", "c"))
            vmin, vmax = l.min(1, keepdims=True), h.max(1, keepdims=True)
            ro, rh, rl, rc = _rows(o, vmin, vmax), _rows(h, vmin, vmax), \
                _rows(l, vmin, vmax), _rows(c, vmin, vmax)
            up = c >= o
            for j in range(WIN):
                wick_v = np.where(up[:, j], np.uint8(255), np.uint8(160))
                body_v = np.where(up[:, j], np.uint8(210), np.uint8(120))
                _fill_rows(img, ci, (arh >= rh[:, j][:, None]) & (arh <= rl[:, j][:, None]),
                           slice(3 * j + 1, 3 * j + 2), wick_v)
                lo = np.minimum(ro[:, j], rc[:, j])
                hi = np.maximum(ro[:, j], rc[:, j])
                _fill_rows(img, ci, (arh >= lo[:, None]) & (arh <= hi[:, None]),
                           slice(3 * j, 3 * j + 3), body_v)
        elif ch == 1:
            v = win[:, :, FEAT_IX["v"]]
            vmax = v.max(1, keepdims=True)
            hh = np.where(vmax > 0, np.rint(v / np.where(vmax > 0, vmax, 1) * (H - 1)), 0)
            hh = np.clip(hh, 0, H - 1)
            for j in range(WIN):
                mask = (arh >= (H - 1 - hh[:, j])[:, None]) & (hh[:, j][:, None] > 0)
                _fill_rows(img, ci, mask, slice(3 * j, 3 * j + 3), np.full(B, 180, np.uint8))
        elif ch == 2:
            smas = [win[:, :, FEAT_IX[k]] for k in ("sma5", "sma10", "sma20")]
            vmin = np.min([s.min(1) for s in smas], axis=0)[:, None]
            vmax = np.max([s.max(1) for s in smas], axis=0)[:, None]
            for s, val in zip(smas, (255, 190, 130)):
                _curve(img, ci, _rows(s, vmin, vmax), val)
        elif ch == 3:
            _curve_fixed(img, ci, win, ("adx", "pdi", "mdi"), (255, 190, 130))
        elif ch == 4:
            parts = [win[:, :, FEAT_IX[k]] for k in ("dif", "dea", "hist")]
            m = np.max([np.abs(p).max(1) for p in parts], axis=0)[:, None]
            m = np.where(m > 0, m, 1e-12)
            rr = [np.clip(np.rint(ZERO_ROW - p / m * (ZERO_ROW - 1)), 1, BOT).astype(np.int32)
                  for p in parts]
            for j in range(WIN):
                r = rr[2][:, j]
                lo, hi = np.minimum(ZERO_ROW, r), np.maximum(ZERO_ROW, r)
                _fill_rows(img, ci, (arh >= lo[:, None]) & (arh <= hi[:, None]),
                           slice(3 * j, 3 * j + 3), np.full(B, 120, np.uint8))
            _curve(img, ci, rr[0], 255)
            _curve(img, ci, rr[1], 190)
        elif ch == 5:
            _curve_fixed(img, ci, win, ("rsi5", "rsi10", "rsi20"), (255, 190, 130))
        elif ch == 6:
            _curve_fixed(img, ci, win, ("k", "d"), (255, 140))
        elif ch in (7, 8):
            mid, half = ((win[:, :, FEAT_IX["bbmid"]], win[:, :, FEAT_IX["bbhalf"]]) if ch == 7
                         else (win[:, :, FEAT_IX["atrmid"]], win[:, :, FEAT_IX["atrhalf"]]))
            lower, upper = mid - half, mid + half
            vmin, vmax = lower.min(1, keepdims=True), upper.max(1, keepdims=True)
            for series, val in ((mid, 200), (upper, 120), (lower, 120)):
                _curve(img, ci, _rows(series, vmin, vmax), val)
        else:
            raise ValueError(f"unknown channel {ch}")
    return img


def render_window(win: np.ndarray, channels) -> np.ndarray:
    """win: (20, 23) -> (C, 61, 60) uint8."""
    return render_windows(np.asarray(win)[None, ...], channels)[0]


def render_batch(P, stock_idx, row_idx, channels) -> np.ndarray:
    """Render samples (stock_idx, row_idx) -> (B, C, 61, 60) uint8."""
    stock_idx = np.asarray(stock_idx)
    row_idx = np.asarray(row_idx)
    offs = np.arange(WIN)[None, :]
    win = P["feat"][stock_idx[:, None], row_idx[:, None] - (WIN - 1) + offs]
    return render_windows(win, channels)
