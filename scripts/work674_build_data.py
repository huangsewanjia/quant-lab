"""WORK-674 data snapshot builder.

Pulls the frozen A-share panel from quantdb (read-only) and writes a single
parquet snapshot plus a manifest with sha256. No return computation here.

Universe : stock_basic.market == '主板' and list_date < 2011-01-01  (paper §2.1 cutoff)
Window   : 2012-06-01 .. 2026-11-27 (warm-up before 2013-01-04; 2026 block is the confirmatory OOS)
Prices   : v_daily_qfq (forward-adjusted; see data_contracts/field_dictionary.md §2)
Extras   : suspend_d flags, stk_limit true limits, namechange-derived ST flags
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

import duckdb
import pandas as pd

DB = "/srv/share/quantdb/db/quantdb.duckdb"
OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "WORK-674", "data")
WARM_START = "2012-06-01"
END = "2026-11-27"


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    con = duckdb.connect(DB, read_only=True)

    universe = con.execute(
        """
        select ts_code, name, list_date
          from stock_basic
         where market = '主板' and cast(list_date as date) < date '2011-01-01'
         order by ts_code
        """
    ).df()
    codes = universe["ts_code"].tolist()
    print(f"universe stocks (listed pre-2011, main board): {len(codes)}")

    ph = ",".join(["?"] * len(codes))
    panel = con.execute(
        f"""
        select ts_code, trade_date,
               open_qfq as open, high_qfq as high, low_qfq as low, close_qfq as close,
               close as close_raw, vol, amount
          from v_daily_qfq
         where ts_code in ({ph})
           and trade_date between date '{WARM_START}' and date '{END}'
         order by ts_code, trade_date
        """,
        codes,
    ).df()
    print(f"panel rows: {len(panel)}  stocks with data: {panel.ts_code.nunique()}")

    susp = con.execute(
        f"""
        select ts_code, trade_date, suspend_type
          from suspend_d
         where ts_code in ({ph})
           and trade_date between date '{WARM_START}' and date '{END}'
        """,
        codes,
    ).df()
    print(f"suspend_d rows: {len(susp)}  (S={int((susp.suspend_type=='S').sum())}, R={int((susp.suspend_type=='R').sum())})")

    lim = con.execute(
        f"""
        select ts_code, trade_date, up_limit, down_limit
          from stk_limit
         where ts_code in ({ph})
           and trade_date between date '{WARM_START}' and date '{END}'
        """,
        codes,
    ).df()
    print(f"stk_limit rows: {len(lim)}")

    nc = con.execute(
        f"""
        select ts_code, name, start_date, end_date
          from namechange
         where ts_code in ({ph})
           and (name like '%ST%')
           and cast(coalesce(end_date, date '2099-01-01') as date) >= date '{WARM_START}'
        """,
        codes,
    ).df()
    print(f"namechange ST intervals in window: {len(nc)}")

    panel.to_parquet(os.path.join(OUT_DIR, "panel.parquet"), index=False)
    susp.to_parquet(os.path.join(OUT_DIR, "suspend.parquet"), index=False)
    lim.to_parquet(os.path.join(OUT_DIR, "limits.parquet"), index=False)
    nc.to_parquet(os.path.join(OUT_DIR, "st_intervals.parquet"), index=False)
    universe.to_parquet(os.path.join(OUT_DIR, "universe.parquet"), index=False)

    files = ["panel.parquet", "suspend.parquet", "limits.parquet", "st_intervals.parquet", "universe.parquet"]
    sha = {}
    for f in files:
        h = hashlib.sha256()
        with open(os.path.join(OUT_DIR, f), "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        sha[f] = h.hexdigest()

    # Panel-level snapshot hash: order-stable digest over the concatenated file hashes.
    combined = hashlib.sha256("".join(sha[f] for f in files).encode()).hexdigest()

    manifest = {
        "experiment": "WORK-674",
        "source_db": DB,
        "source_view": "v_daily_qfq",
        "universe_rule": "stock_basic.market=='主板' and list_date<2011-01-01",
        "universe_n": int(len(codes)),
        "window": [WARM_START, END],
        "rows": int(len(panel)),
        "trading_days": int(panel.trade_date.nunique()),
        "suspend_rows": int(len(susp)),
        "limit_rows": int(len(lim)),
        "st_intervals": int(len(nc)),
        "file_sha256": sha,
        "snapshot_sha256": combined,
        "built_at": pd.Timestamp.utcnow().isoformat(),
    }
    with open(os.path.join(OUT_DIR, "snapshot_manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in manifest.items() if k != "file_sha256"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(main())
