"""WORK-674: train one 2D-CNN spec for one seed and predict the OOS blocks.

Protocol: preregistration.md (v1.0) + preregistration_v1.1.md + preregistration_v1.2.md.
Usage: python scripts/work674_train.py --spec ohlc --seed 42 [--epochs 3]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pickle
import subprocess
import time

import numpy as np
import pandas as pd
import torch
import torch.nn as nn

from work674_panel import EXP, build_index
from work674_render import SPEC_CHANNELS, render_batch

torch.set_num_threads(int(os.environ.get("TORCH_THREADS", "8")))
CH = (16, 32, 64, 64)


class CNN2D(nn.Module):
    def __init__(self, cin: int):
        super().__init__()

        def blk(i, o, pool, k=3, pad=1):
            return nn.Sequential(
                nn.Conv2d(i, o, k, padding=pad), nn.BatchNorm2d(o),
                nn.LeakyReLU(0.1), nn.MaxPool2d(pool, ceil_mode=True),
            )

        self.body = nn.Sequential(
            blk(cin, CH[0], (2, 1)),
            blk(CH[0], CH[1], (2, 1)),
            blk(CH[1], CH[2], (2, 2)),
            blk(CH[2], CH[3], (2, 2), k=(1, 3), pad=(0, 1)),
        )
        self.head = nn.Sequential(
            nn.Flatten(), nn.Linear(CH[3] * 4 * 15, 256), nn.LeakyReLU(0.1),
            nn.Dropout(0.5), nn.Linear(256, 2),
        )

    def forward(self, x):
        return self.head(self.body(x))


def _init(m):
    if isinstance(m, (nn.Conv2d, nn.Linear)):
        nn.init.xavier_uniform_(m.weight)
        if m.bias is not None:
            nn.init.zeros_(m.bias)


def _subset(split, stocks, dates):
    m = np.isin(split["stock"], stocks) & np.isin(split["date_pos"], dates)
    return {k: v[m] for k, v in split.items()}


def to_tensor(img: np.ndarray) -> torch.Tensor:
    return torch.from_numpy(img).float().div_(255.0).contiguous(memory_format=torch.channels_last)


def predict(model, P, split, channels, bs=512):
    model.eval()
    stock, row = split["stock"], split["row"]
    preds = np.empty(len(stock), np.float32)
    with torch.inference_mode():
        for s in range(0, len(stock), bs):
            img = render_batch(P, stock[s : s + bs], row[s : s + bs], channels)
            preds[s : s + bs] = torch.softmax(model(to_tensor(img)), 1)[:, 1].numpy()
    y = (P["r5"][stock, row] > 0).astype(np.int64)
    return preds, y


def auc_score(score: np.ndarray, y: np.ndarray) -> float:
    order = np.argsort(score, kind="mergesort")
    ranks = np.empty(len(score), np.float64)
    ranks[order] = np.arange(1, len(score) + 1)
    s_sorted = score[order]
    i = 0
    while i < len(s_sorted):
        j = i
        while j + 1 < len(s_sorted) and s_sorted[j + 1] == s_sorted[i]:
            j += 1
        if j > i:
            ranks[order[i : j + 1]] = (i + j) / 2.0 + 1
        i = j + 1
    pos = y == 1
    n1, n0 = pos.sum(), (~pos).sum()
    if n1 == 0 or n0 == 0:
        return 0.5
    return float((ranks[pos].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def run(spec: str, seed: int, epochs: int, dates_per_epoch: int, lr: float,
        stride_train: int, smoke: bool = False):
    t0 = time.time()
    with open(os.path.join(EXP, "panel_cache.pkl"), "rb") as fh:
        cache = pickle.load(fh)
    P, splits = cache["P"], cache["splits"]
    channels = SPEC_CHANNELS[spec]

    pool = build_index(P, "2013-01-01", "2018-12-31", stride_train)
    va = splits["valid"]
    oos = {k: splits[k] for k in ("test", "confirm") if k in splits and len(splits[k]["stock"])}

    if smoke:
        counts = np.bincount(pool["stock"], minlength=len(P["codes"]))
        stocks = np.argsort(-counts)[:30]
        pool = _subset(pool, stocks, np.unique(pool["date_pos"])[:60])
        va = _subset(va, stocks, np.unique(va["date_pos"])[:60])
        oos = {k: _subset(v, stocks, np.unique(v["date_pos"])[:60]) for k, v in oos.items()}
        print(f"smoke: pool={len(pool['stock'])} valid={len(va['stock'])} "
              f"oos={{k: len(v['stock']) for k, v in oos.items()}}", flush=True)

    y_pool = (P["r5"][pool["stock"], pool["row"]] > 0).astype(np.int64)
    y_va = (P["r5"][va["stock"], va["row"]] > 0).astype(np.int64)

    torch.manual_seed(seed)
    model = CNN2D(len(channels)).to(memory_format=torch.channels_last)
    model.apply(_init)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-2)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs, eta_min=1e-6)
    lossf = nn.CrossEntropyLoss()

    date_pool = np.unique(pool["date_pos"])
    date_str = {int(d): P["dates"][int(d)].strftime("%Y-%m-%d") for d in date_pool}
    snap = json.load(open(os.path.join(EXP, "data", "snapshot_manifest.json"), encoding="utf-8"))
    commit = subprocess.run(["git", "-C", os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()

    tag = f"{spec}_{seed}_v12" + ("_smoke" if smoke else "")
    log = {"protocol": "v1.2", "spec": spec, "seed": seed, "epochs": epochs,
           "dates_per_epoch": dates_per_epoch, "stride_train": stride_train,
           "date_pool_size": int(len(date_pool)), "pool_samples": int(len(pool["stock"])),
           "valid_samples": int(len(va["stock"])), "channels": channels, "arch": list(CH),
           "lr": lr, "batch": 256, "weight_decay": 1e-2, "optimizer": "AdamW",
           "torch_threads": torch.get_num_threads(),
           "snapshot_sha256": snap["snapshot_sha256"], "git_commit": commit,
           "degraded": {"triggered": False, "reason": None, "epochs_used": epochs},
           "history": []}

    best = (-1.0, None)
    shuffle_rng = np.random.RandomState(seed)          # batch order only
    for ep in range(epochs):
        model.train()
        tt = time.time()
        rng_ep = np.random.RandomState((seed + 7919 * ep) % (2**32 - 1))  # date draw only (v1.1 §2)
        pick = rng_ep.choice(date_pool, size=min(dates_per_epoch, len(date_pool)), replace=False)
        idx = np.flatnonzero(np.isin(pool["date_pos"], pick))
        order = idx.copy()
        shuffle_rng.shuffle(order)
        tot, n, correct = 0.0, 0, 0
        for s in range(0, len(order), 256):
            b = order[s : s + 256]
            img = render_batch(P, pool["stock"][b], pool["row"][b], channels)
            x = to_tensor(img)
            y = torch.from_numpy(y_pool[b])
            opt.zero_grad(set_to_none=True)
            out = model(x)
            loss = lossf(out, y)
            loss.backward()
            opt.step()
            tot += float(loss.detach()) * len(b)
            correct += int((out.detach().argmax(1) == y).sum())
            n += len(b)
        sched.step()
        train_s = time.time() - tt
        tev = time.time()
        pv, _ = predict(model, P, va, channels)
        acc_va = float(((pv > 0.5) == (y_va == 1)).mean())
        auc_va = auc_score(pv, y_va)
        dates_sorted = sorted(date_str[int(d)] for d in pick)
        log["history"].append({
            "epoch": ep + 1, "n_dates": int(len(pick)), "n_samples": int(n),
            "dates_sha256": hashlib.sha256(",".join(dates_sorted).encode()).hexdigest(),
            "first_dates": dates_sorted[:3], "train_loss": tot / n,
            "train_acc": correct / n, "valid_acc": acc_va, "valid_auc": auc_va,
            "train_sec": round(train_s, 2), "valid_sec": round(time.time() - tev, 2),
            "lr": float(sched.get_last_lr()[0]),
        })
        print(f"[{tag}] ep{ep+1} dates={len(pick)} loss={tot/n:.4f} tr_acc={correct/n:.4f} "
              f"va_acc={acc_va:.4f} va_auc={auc_va:.4f} {train_s:.0f}s", flush=True)
        if acc_va > best[0]:
            best = (acc_va, {k: v.detach().clone() for k, v in model.state_dict().items()})
    model.load_state_dict(best[1])
    os.makedirs(os.path.join(EXP, "models"), exist_ok=True)
    torch.save(model.state_dict(), os.path.join(EXP, "models", f"{tag}.pt"))

    frames = []
    for split_name, sp in oos.items():
        tp = time.time()
        preds, y = predict(model, P, sp, channels)
        log[f"{split_name}_sec"] = round(time.time() - tp, 2)
        log[f"{split_name}_acc"] = float(((preds > 0.5) == (y == 1)).mean())
        log[f"{split_name}_auc"] = auc_score(preds, y)
        log[f"{split_name}_samples"] = int(len(preds))
        frames.append(pd.DataFrame({
            "split": split_name,
            "trade_date": [P["dates"][d].strftime("%Y-%m-%d") for d in sp["date_pos"]],
            "ts_code": [P["codes"][i] for i in sp["stock"]],
            "score": preds, "label": y, "r5": P["r5"][sp["stock"], sp["row"]],
        }))
    log["best_valid_acc"] = best[0]
    log["total_sec"] = round(time.time() - t0, 2)

    os.makedirs(os.path.join(EXP, "preds"), exist_ok=True)
    pd.concat(frames, ignore_index=True).to_parquet(
        os.path.join(EXP, "preds", f"{tag}.parquet"), index=False)
    with open(os.path.join(EXP, f"train_log_{tag}.json"), "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in log.items() if k != "history"}, ensure_ascii=False), flush=True)
    return log


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True, choices=list(SPEC_CHANNELS))
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--dates-per-epoch", type=int, default=50)
    ap.add_argument("--stride-train", type=int, default=5)
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    run(a.spec, a.seed, a.epochs, a.dates_per_epoch, a.lr, a.stride_train, smoke=a.smoke)
