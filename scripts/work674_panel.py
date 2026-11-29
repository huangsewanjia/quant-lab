"""WORK-674 panel + sample index.

Loads the frozen snapshot, computes the 23 numeric features (prereg §4), applies
the prereg §3 filters and materialises train/valid/test sample indices.

Nothing here computes portfolio statistics; that is work674_backtest.py.
"""
from __future__ import annotations

import json
import os
import pickle

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
EXP = os.path.join(os.path.dirname(HERE), "experiments", "WORK-674")
DATA = os.path.join(EXP, "data")

FEATS = [
    "o", "h", "l", "c", "v",
    "sma5", "sma10", "sma20",
    "adx", "pdi", "mdi",
    "dif", "dea", "hist",
    "rsi5", "rsi10", "rsi20",
    "k", "d",
    "bbmid", "bbhalf", "atrmid", "atrhalf",
]
FEAT_IX = {n: i for i, n in enumerate(FEATS)}
WARMUP = 30
WIN = 20
HORIZON = 5


# ---------------------------------------------------------------- indicators
def _features_one(o, h, l, c, v):
    """Return (T, 23) float32 feature matrix for one stock (prereg §4)."""
    s = lambda a: pd.Series(a)
    co, hi, lo = s(c), s(h), s(l)
    T = len(c)
    out = np.full((T, len(FEATS)), np.nan, dtype=np.float32)
    out[:, FEAT_IX["o"]] = o
    out[:, FEAT_IX["h"]] = h
    out[:, FEAT_IX["l"]] = l
    out[:, FEAT_IX["c"]] = c
    out[:, FEAT_IX["v"]] = v

    for n in (5, 10, 20):
        out[:, FEAT_IX[f"sma{n}"]] = co.rolling(n).mean().to_numpy()

    # Wilder ATR / directional movement
    pc = co.shift(1)
    tr = pd.concat([(hi - lo), (hi - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    up = hi.diff()
    dn = -lo.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn >= up) & (dn > 0), dn, 0.0)
    alpha = 1.0 / 10.0
    atr = s(tr).ewm(alpha=alpha, adjust=False).mean()
    pdms = s(pdm).ewm(alpha=alpha, adjust=False).mean()
    mdms = s(mdm).ewm(alpha=alpha, adjust=False).mean()
    pdi = 100 * pdms / atr
    mdi = 100 * mdms / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi)
    adx = dx.ewm(alpha=alpha, adjust=False).mean()
    out[:, FEAT_IX["pdi"]] = pdi.to_numpy()
    out[:, FEAT_IX["mdi"]] = mdi.to_numpy()
    out[:, FEAT_IX["adx"]] = adx.to_numpy()

    ema8 = co.ewm(span=8, adjust=False).mean()
    ema20 = co.ewm(span=20, adjust=False).mean()
    dif = ema8 - ema20
    dea = dif.ewm(span=6, adjust=False).mean()
    out[:, FEAT_IX["dif"]] = dif.to_numpy()
    out[:, FEAT_IX["dea"]] = dea.to_numpy()
    out[:, FEAT_IX["hist"]] = (dif - dea).to_numpy()

    gain = co.diff().clip(lower=0)
    loss = (-co.diff()).clip(lower=0)
    for n in (5, 10, 20):
        ag = gain.ewm(alpha=1.0 / n, adjust=False).mean()
        al = loss.ewm(alpha=1.0 / n, adjust=False).mean()
        rsi = 100 - 100 / (1 + ag / al.replace(0, np.nan))
        rsi = rsi.where(al != 0, 100.0).where(~((ag == 0) & (al == 0)), 50.0)
        out[:, FEAT_IX[f"rsi{n}"]] = rsi.to_numpy()

    ll = lo.rolling(10).min()
    hh = hi.rolling(10).max()
    k = 100 * (co - ll) / (hh - ll).replace(0, np.nan)
    k = k.fillna(50.0)
    d = k.rolling(3).mean().fillna(k)
    out[:, FEAT_IX["k"]] = k.to_numpy()
    out[:, FEAT_IX["d"]] = d.to_numpy()

    mid10 = co.rolling(10).mean()
    sd10 = co.rolling(10).std(ddof=0)
    out[:, FEAT_IX["bbmid"]] = mid10.to_numpy()
    out[:, FEAT_IX["bbhalf"]] = (2 * sd10).to_numpy()

    out[:, FEAT_IX["atrmid"]] = co.rolling(5).mean().to_numpy()
    out[:, FEAT_IX["atrhalf"]] = atr.to_numpy()

    out[:WARMUP] = np.nan  # warm-up guard (prereg §4)
    return out


# ------------------------------------------------------------------ loading
def build_panel(verbose: bool = True):
    man = json.load(open(os.path.join(DATA, "snapshot_manifest.json"), encoding="utf-8"))
    panel = pd.read_parquet(os.path.join(DATA, "panel.parquet"))
    lim = pd.read_parquet(os.path.join(DATA, "limits.parquet"))
    stv = pd.read_parquet(os.path.join(DATA, "st_intervals.parquet"))

    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    lim["trade_date"] = pd.to_datetime(lim["trade_date"])
    panel = panel.merge(lim, on=["ts_code", "trade_date"], how="left")

    st_map: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = {}
    for r in stv.itertuples(index=False):
        s0 = pd.Timestamp(r.start_date)
        s1 = pd.Timestamp(r.end_date) if pd.notna(r.end_date) else pd.Timestamp("2099-12-31")
        st_map.setdefault(r.ts_code, []).append((s0, s1))

    codes = sorted(panel["ts_code"].unique())
    n = len(codes)
    dates_series = sorted(panel["trade_date"].unique())
    date_pos = {d: i for i, d in enumerate(dates_series)}
    Tmax = int(panel.groupby("ts_code").size().max())

    feat = np.full((n, Tmax, len(FEATS)), np.nan, dtype=np.float32)
    rowdate = np.full((n, Tmax), -1, dtype=np.int32)
    r5 = np.full((n, Tmax), np.nan, dtype=np.float32)
    st_flag = np.zeros((n, Tmax), dtype=bool)
    limit_up = np.zeros((n, Tmax), dtype=bool)
    length = np.zeros(n, dtype=np.int32)

    for i, code in enumerate(codes):
        g = panel[panel["ts_code"] == code]
        T = len(g)
        o = g["open"].to_numpy(np.float64)
        hi = g["high"].to_numpy(np.float64)
        lo = g["low"].to_numpy(np.float64)
        cl = g["close"].to_numpy(np.float64)
        vv = g["vol"].to_numpy(np.float64)
        f = _features_one(o, hi, lo, cl, vv)
        feat[i, :T] = f
        rowdate[i, :T] = [date_pos[d] for d in g["trade_date"]]
        length[i] = T
        c = g["close"].to_numpy(np.float64)
        rr = np.full(T, np.nan)
        if T > HORIZON:
            rr[: T - HORIZON] = c[HORIZON:] / c[: T - HORIZON] - 1.0
        r5[i, :T] = rr
        # limit-up on formation day uses RAW close vs raw up_limit
        cr = g["close_raw"].to_numpy(np.float64)
        ul = g["up_limit"].to_numpy(np.float64)
        limit_up[i, :T] = np.isfinite(ul) & (cr >= ul - 1e-4)
        for s0, s1 in st_map.get(code, []):
            m = (g["trade_date"] >= s0) & (g["trade_date"] <= s1)
            st_flag[i, :T][m.to_numpy()] = True

    if verbose:
        print(f"panel: {n} stocks x {Tmax} rows, {len(dates_series)} calendar days")
    return {
        "codes": codes,
        "dates": dates_series,
        "feat": feat,
        "rowdate": rowdate,
        "r5": r5,
        "st": st_flag,
        "limit_up": limit_up,
        "length": length,
        "manifest": man,
    }


def _valid_window(P, i, e):
    """Prereg §3 / §6 filters for the window ending at row e of stock i."""
    if e < WIN - 1 or e >= P["length"][i]:
        return False
    s = e - WIN + 1
    win = P["feat"][i, s : e + 1]
    if not np.isfinite(win).all():
        return False
    if P["st"][i, s : e + 1].any():
        return False
    if P["limit_up"][i, e]:
        return False
    if not np.isfinite(P["r5"][i, e]):
        return False
    return True


def build_index(P, start, end, stride):
    """Window-end dates on the market calendar, every `stride` trading days."""
    dates = P["dates"]
    idx = [k for k, d in enumerate(dates) if start <= d.strftime("%Y-%m-%d") <= end]
    ends = idx[::stride]

    n = len(P["codes"])
    Tmax = P["feat"].shape[1]
    lut = np.full((n, len(dates)), -1, dtype=np.int32)
    for i in range(n):
        T = int(P["length"][i])
        lut[i, P["rowdate"][i, :T]] = np.arange(T, dtype=np.int32)

    isfin = np.isfinite(P["feat"]).all(axis=2).astype(np.int32)
    fin_cs = np.concatenate([np.zeros((n, 1), np.int32), np.cumsum(isfin, axis=1)], axis=1)
    st_cs = np.concatenate([np.zeros((n, 1), np.int32), np.cumsum(P["st"].astype(np.int32), axis=1)], axis=1)
    ok_end = (fin_cs[:, WIN:] - fin_cs[:, :-WIN] == WIN) & (st_cs[:, WIN:] - st_cs[:, :-WIN] == 0)
    ok = np.concatenate([np.zeros((n, WIN - 1), bool), ok_end], axis=1)
    ok &= ~P["limit_up"]
    ok &= np.isfinite(P["r5"])
    assert ok.shape == (n, Tmax)

    si, ri, di = [], [], []
    for d in ends:
        r = lut[:, d]
        m = (r >= 0)
        if not m.any():
            continue
        ii = np.flatnonzero(m)
        rr = r[ii]
        good = ok[ii, rr]
        si.append(ii[good]); ri.append(rr[good]); di.append(np.full(int(good.sum()), d, np.int32))
    return {
        "stock": np.concatenate(si) if si else np.zeros(0, np.int32),
        "row": np.concatenate(ri) if ri else np.zeros(0, np.int32),
        "date_pos": np.concatenate(di) if di else np.zeros(0, np.int32),
    }


def main():
    P = build_panel()
    splits = {
        "train": build_index(P, "2013-01-01", "2018-12-31", 40),
        "valid": build_index(P, "2019-01-01", "2020-12-31", 40),
        "test": build_index(P, "2021-01-01", "2025-12-31", 5),
        "confirm": build_index(P, "2026-01-01", "2026-11-27", 5),
    }
    for k, v in splits.items():
        nd = len(np.unique(v["date_pos"]))
        print(f"{k}: {len(v['stock']):,} samples, {nd} dates, {len(np.unique(v['stock']))} stocks")
    out = os.path.join(EXP, "panel_cache.pkl")
    with open(out, "wb") as fh:
        pickle.dump({"P": P, "splits": splits}, fh, protocol=4)
    print("wrote", out, f"{os.path.getsize(out)/1e6:.0f} MB")


if __name__ == "__main__":
    main()
