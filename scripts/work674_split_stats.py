"""WORK-674 split statistics (base rates, counts, date ranges) for the report."""
from __future__ import annotations

import json
import os
import pickle

import numpy as np

from work674_panel import EXP

with open(os.path.join(EXP, "panel_cache.pkl"), "rb") as fh:
    cache = pickle.load(fh)
P, splits = cache["P"], cache["splits"]

out = {}
for k, sp in splits.items():
    y = P["r5"][sp["stock"], sp["row"]] > 0
    dates = sorted({P["dates"][d].strftime("%Y-%m-%d") for d in sp["date_pos"]})
    out[k] = {"samples": int(len(sp["stock"])), "dates": len(dates),
              "stocks": int(len(np.unique(sp["stock"]))),
              "positive_rate": float(y.mean()),
              "first_date": dates[0], "last_date": dates[-1]}
    print(k, out[k])
with open(os.path.join(EXP, "split_stats.json"), "w", encoding="utf-8") as fh:
    json.dump(out, fh, ensure_ascii=False, indent=2)
