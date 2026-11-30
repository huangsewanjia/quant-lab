#!/usr/bin/env python3
"""WORK-715: 摘要重生成（低并发、可复跑）。

用法：
  python3 scripts/work715_summary_retry.py --kb <kb_id> [--limit 20] [--rounds 3] [--interval 1.2]
每次只触发 1 篇，触发后轮询该篇到终态，再触发下一篇；避免撞上模型的 20 并发上限。
"""
import argparse
import json
import sys
import time

import wk

TERMINAL = ("completed", "failed", "none")


def list_failed(kb_id):
    out, page, total = [], 1, None
    while True:
        st, b = wk.call("GET", f"/knowledge-bases/{kb_id}/knowledge?page={page}&page_size=100")
        if st != 200:
            raise SystemExit(f"list HTTP {st}: {b}")
        total = b.get("total")
        data = b.get("data") or []
        for d in data:
            if d.get("summary_status") == "failed":
                out.append(d)
        if not data or page * 100 >= (total or 0):
            break
        page += 1
        time.sleep(0.5)
    return out


def status(kid):
    st, b = wk.call("GET", f"/knowledge/{kid}")
    if st != 200:
        return None
    return (b.get("data") or {}).get("summary_status")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--interval", type=float, default=1.2)
    ap.add_argument("--out", default="work715_summary_retry.json")
    args = ap.parse_args()

    failed = list_failed(args.kb)
    print("failed before", len(failed), flush=True)
    todo = failed[: args.limit] if args.limit else failed
    result = {d["id"]: {"title": d["title"], "before": "failed", "after": None, "round": None} for d in todo}

    for rnd in range(1, args.rounds + 1):
        ids = [k for k, v in result.items() if v["after"] != "completed"]
        if not ids:
            break
        print(f"round {rnd}: {len(ids)} docs", flush=True)
        for kid in ids:
            st, b = wk.call("POST", f"/knowledge/{kid}/regenerate-summary", {}, timeout=60, retries=3)
            if st != 200:
                print("fire fail", kid, st, str(b)[:120], flush=True)
                continue
            deadline = time.time() + 240
            s = None
            while time.time() < deadline:
                time.sleep(5)
                s = status(kid)
                if s in TERMINAL:
                    break
            if s not in TERMINAL:
                # 超时说明服务端可能仍在跑；停止本轮，避免把并发叠到模型配额上
                result[kid]["after"] = "timeout"
                result[kid]["round"] = rnd
                print(f"timeout {kid}; stop round", flush=True)
                break
            result[kid]["after"] = s
            result[kid]["round"] = rnd
            time.sleep(args.interval)
        done = sum(1 for v in result.values() if v["after"] == "completed")
        print(f"round {rnd} done: completed {done}/{len(result)}", flush=True)

    final = {}
    for kid, v in result.items():
        final[v["after"]] = final.get(v["after"], 0) + 1
    print("FINAL", final)
    out = {"completed": final.get("completed", 0), "failed": final.get("failed", 0),
           "timeout": final.get("timeout", 0), "docs": result}
    json.dump(out, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
