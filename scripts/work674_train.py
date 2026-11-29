"""WORK-674: train one 2D-CNN spec for one seed and predict the test set.

Protocol: experiments/WORK-674/preregistration.md §5-§7.
Usage: python scripts/work674_train.py --spec ohlc --seed 42 [--epochs 3] [--stride 40]
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import time

import numpy as np
import pandas as pd
import torch
import torch.nn as nn

from work674_panel import EXP, build_index
from work674_render import SPEC_CHANNELS, render_batch

torch.set_num_threads(8)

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


def iter_batches(idx: np.ndarray, bs: int, rng: np.random.RandomState):
    order = idx.copy()
    rng.shuffle(order)
    for s in range(0, len(order), bs):
        yield order[s : s + bs]


def to_tensor(img: np.ndarray) -> torch.Tensor:
    return torch.from_numpy(img).float().div_(255.0)


def evaluate(model, P, stock, row, y, channels, bs=512):
    model.eval()
    preds = np.empty(len(stock), np.float32)
    with torch.inference_mode():
        for s in range(0, len(stock), bs):
            img = render_batch(P, stock[s : s + bs], row[s : s + bs], channels)
            logit = model(to_tensor(img))
            preds[s : s + bs] = torch.softmax(logit, 1)[:, 1].numpy()
    acc = float(((preds > 0.5) == (y == 1)).mean())
    return preds, acc


def auc_score(score: np.ndarray, y: np.ndarray) -> float:
    """Rank-based AUC (ties handled by average rank)."""
    order = np.argsort(score, kind="mergesort")
    ranks = np.empty(len(score), np.float64)
    ranks[order] = np.arange(1, len(score) + 1)
    # average ties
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


def _subset(split, P, stocks, dates):
    m = np.isin(split["stock"], stocks) & np.isin(split["date_pos"], dates)
    return {k: v[m] for k, v in split.items()}


def run(spec: str, seed: int, epochs: int, smoke: bool = False,
        dates_per_epoch: int = 50, lr: float = 5e-4):
    t0 = time.time()
    with open(os.path.join(EXP, "panel_cache.pkl"), "rb") as fh:
        cache = pickle.load(fh)
    P, splits = cache["P"], cache["splits"]
    channels = SPEC_CHANNELS[spec]
    tr, va, te = splits["train"], splits["valid"], splits["test"]
    if not smoke:
        # v1.1: candidate pool = every 5th trading day of 2013-2018; each epoch samples 50 dates.
        tr = build_index(P, "2013-01-01", "2018-12-31", 5)
    if smoke:
        # 30 stocks x 60 consecutive trading days per split (issue-mandated end-to-end smoke)
        counts = np.bincount(tr["stock"], minlength=len(P["codes"]))
        stocks = np.argsort(-counts)[:30]
        def win(sp, k=60):
            ds = np.unique(sp["date_pos"])
            return ds[:k] if len(ds) > k else ds
        tr = _subset(tr, P, stocks, win(tr))
        va = _subset(va, P, stocks, win(va))
        te = _subset(te, P, stocks, win(te))
        print(f"smoke subsets: train={len(tr['stock'])} valid={len(va['stock'])} test={len(te['stock'])}")
    y_va = (P["r5"][va["stock"], va["row"]] > 0).astype(np.int64)
    y_te = (P["r5"][te["stock"], te["row"]] > 0).astype(np.int64)

    torch.manual_seed(seed)
    np.random.seed(seed)
    model = CNN2D(len(channels)).to(memory_format=torch.channels_last)
    model.apply(_init)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-2)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs, eta_min=1e-6)
    lossf = nn.CrossEntropyLoss()
    rng = np.random.RandomState(seed)

    log = {"spec": spec, "seed": seed, "epochs": epochs, "channels": channels,
           "n_train_pool": int(len(tr["stock"])), "dates_per_epoch": dates_per_epoch,
           "n_valid": int(len(va["stock"])), "n_test": int(len(te["stock"])),
           "arch": list(CH), "lr": lr, "protocol": "v1.1", "history": []}
    best = (-1.0, None)
    rng_init = np.random.RandomState(seed)
    date_pool = np.unique(tr["date_pos"])
    y_tr_all = (P["r5"][tr["stock"], tr["row"]] > 0).astype(np.int64)
    for ep in range(epochs):
        model.train()
        tt = time.time()
        pick = rng_init.choice(date_pool, size=min(dates_per_epoch, len(date_pool)), replace=False)
        mask = np.isin(tr["date_pos"], pick)
        idx = np.flatnonzero(mask)
        y_tr = y_tr_all
        tot, n, correct = 0.0, 0, 0
        for b in iter_batches(idx, 256, rng_init):
            img = render_batch(P, tr["stock"][b], tr["row"][b], channels)
            x = to_tensor(img).contiguous(memory_format=torch.channels_last)
            y = torch.from_numpy(y_tr[b])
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
        pv, acc_va = evaluate(model, P, va["stock"], va["row"], y_va, channels)
        auc_va = auc_score(pv, y_va)
        log["history"].append({"epoch": ep + 1, "n_dates": int(len(pick)),
                               "n_samples": int(n), "train_loss": tot / n,
                               "train_acc": correct / n, "valid_acc": acc_va,
                               "valid_auc": auc_va, "train_sec": round(train_s, 2),
                               "valid_sec": round(time.time() - tev, 2),
                               "lr": float(sched.get_last_lr()[0])})
        print(f"[{spec}/{seed}] ep{ep+1} dates={len(pick)} loss={tot/n:.4f} "
              f"train_acc={correct/n:.4f} valid_acc={acc_va:.4f} auc={auc_va:.4f} "
              f"train={train_s:.0f}s", flush=True)
        if acc_va > best[0]:
            best = (acc_va, {k: v.detach().clone() for k, v in model.state_dict().items()})
    model.load_state_dict(best[1])
    os.makedirs(os.path.join(EXP, "models"), exist_ok=True)
    torch.save(model.state_dict(), os.path.join(EXP, "models", f"{spec}_{seed}{'_smoke' if smoke else ''}.pt"))

    tp = time.time()
    preds, acc_te = evaluate(model, P, te["stock"], te["row"], y_te, channels)
    log["test_sec"] = round(time.time() - tp, 2)
    log["test_acc"] = acc_te
    log["test_auc"] = auc_score(preds, y_te)
    log["best_valid_acc"] = best[0]
    log["total_sec"] = round(time.time() - t0, 2)

    os.makedirs(os.path.join(EXP, "preds"), exist_ok=True)
    df = pd.DataFrame({
        "trade_date": [P["dates"][d] for d in te["date_pos"]],
        "ts_code": [P["codes"][i] for i in te["stock"]],
        "score": preds,
        "label": y_te,
        "r5": P["r5"][te["stock"], te["row"]],
    })
    tag = f"{spec}_{seed}" + ("_smoke" if smoke else "")
    out = os.path.join(EXP, "preds", f"{tag}.parquet")
    df.to_parquet(out, index=False)
    with open(os.path.join(EXP, f"train_log_{tag}.json"), "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=2)
    print(json.dumps(log, ensure_ascii=False, indent=2))
    return log


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True, choices=list(SPEC_CHANNELS))
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--dates-per-epoch", type=int, default=50)
    ap.add_argument("--lr", type=float, default=5e-4)
    a = ap.parse_args()
    run(a.spec, a.seed, a.epochs, smoke=a.smoke,
        dates_per_epoch=a.dates_per_epoch, lr=a.lr)
