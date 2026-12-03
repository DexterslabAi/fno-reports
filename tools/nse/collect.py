"""Collect NSE index F&O end-of-day data (bhavcopy) into data/nse/.

Run daily. Missing days are filled in automatically; first run backfills.
  python tools/nse/collect.py --backfill-days 250
"""
import argparse
import gzip
import json
import os
import io
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from jugaad_data.nse import NSEArchives

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "nse"
BHAV_DIR = DATA / "bhav"
SUMMARY = DATA / "summary.csv"
NO_DATA = DATA / "no_data_dates.txt"
ATTEMPTS = DATA / "failed_attempts.json"
HOLIDAY_AFTER_FAILS = 3   # a past weekday that fails on 3 separate runs is treated as a holiday

SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"]
KEEP_EXPIRIES = 3        # option expiries kept in the daily snapshot
STRIKE_BAND = 0.12       # keep option strikes within +/-12% of spot
IST = timezone(timedelta(hours=5, minutes=30))
PUBLISHED_AFTER_IST = 18  # bhavcopy is usually out by 18:00 IST

COLS = {
    "TradDt": "date", "TckrSymb": "symbol", "FinInstrmTp": "type", "XpryDt": "expiry",
    "StrkPric": "strike", "OptnTp": "opt", "OpnPric": "open", "HghPric": "high",
    "LwPric": "low", "ClsPric": "close", "SttlmPric": "settle", "UndrlygPric": "spot",
    "OpnIntrst": "oi", "ChngInOpnIntrst": "oi_chg", "TtlTradgVol": "volume",
    "NewBrdLotQty": "lot",
}


def parse_bhav(raw: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(raw))
    df.columns = [c.strip() for c in df.columns]
    missing = [c for c in COLS if c not in df.columns]
    if missing:
        raise ValueError(f"Unexpected bhavcopy format, missing {missing}. Header: {list(df.columns)[:12]}")
    df = df[list(COLS)].rename(columns=COLS)
    df = df[df["symbol"].isin(SYMBOLS) & df["type"].isin(["IDO", "IDF"])].copy()
    for c in ["date", "expiry"]:
        df[c] = pd.to_datetime(df[c]).dt.date
    df["opt"] = df["opt"].fillna("FUT").str.strip()
    return df


def max_pain(chain: pd.DataFrame) -> float:
    strikes = chain["strike"].unique()
    calls = chain[chain["opt"] == "CE"]
    puts = chain[chain["opt"] == "PE"]
    best, best_val = None, None
    for k in strikes:
        pay = ((k - calls["strike"]).clip(lower=0) * calls["oi"]).sum() + \
              ((puts["strike"] - k).clip(lower=0) * puts["oi"]).sum()
        if best_val is None or pay < best_val:
            best, best_val = k, pay
    return float(best)


def summarise(df: pd.DataFrame) -> list[dict]:
    rows = []
    for sym, g in df.groupby("symbol"):
        opts = g[g["opt"].isin(["CE", "PE"])]
        futs = g[g["opt"] == "FUT"].sort_values("expiry")
        if opts.empty:
            continue
        d = g["date"].iloc[0]
        # report is for the next session, so an expiry falling today rolls to the next one
        future_exps = [e for e in opts["expiry"].unique() if e > d] or [e for e in opts["expiry"].unique() if e >= d]
        near = min(future_exps)
        chain = opts[opts["expiry"] == near]
        ce, pe = chain[chain["opt"] == "CE"], chain[chain["opt"] == "PE"]
        spot = float(opts["spot"].median())
        fut = futs.iloc[0] if not futs.empty else None
        rows.append({
            "date": d, "symbol": sym, "spot": round(spot, 2), "near_expiry": near,
            "pcr_near": round(pe["oi"].sum() / max(ce["oi"].sum(), 1), 3),
            "pcr_all": round(opts.loc[opts["opt"] == "PE", "oi"].sum()
                             / max(opts.loc[opts["opt"] == "CE", "oi"].sum(), 1), 3),
            "max_pain_near": max_pain(chain),
            "call_oi_near": int(ce["oi"].sum()), "put_oi_near": int(pe["oi"].sum()),
            "top_call_strike": float(ce.loc[ce["oi"].idxmax(), "strike"]) if not ce.empty else None,
            "top_put_strike": float(pe.loc[pe["oi"].idxmax(), "strike"]) if not pe.empty else None,
            "fut_close": float(fut["close"]) if fut is not None else None,
            "fut_oi": int(fut["oi"]) if fut is not None else None,
            "fut_oi_chg": int(fut["oi_chg"]) if fut is not None else None,
            "fut_expiry": fut["expiry"] if fut is not None else None,
        })
    return rows


def snapshot(df: pd.DataFrame) -> pd.DataFrame:
    """Compact daily file: futures + near option expiries, strikes near spot."""
    keep = []
    for sym, g in df.groupby("symbol"):
        d = g["date"].iloc[0]
        opts = g[g["opt"].isin(["CE", "PE"])]
        exps = sorted(e for e in opts["expiry"].unique() if e >= d)[:KEEP_EXPIRIES]
        spot = opts["spot"].median()
        band = opts[opts["expiry"].isin(exps)
                    & opts["strike"].between(spot * (1 - STRIKE_BAND), spot * (1 + STRIKE_BAND))]
        keep += [g[g["opt"] == "FUT"], band]
    return pd.concat(keep).sort_values(["symbol", "expiry", "opt", "strike"])


def done_dates() -> set:
    have = set()
    if SUMMARY.exists():
        have |= set(pd.read_csv(SUMMARY, usecols=["date"])["date"].astype(str))
    if NO_DATA.exists():
        have |= {l.strip() for l in NO_DATA.read_text().splitlines() if l.strip()}
    return have


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill-days", type=int, default=10,
                    help="how many calendar days back to look for missing data")
    ap.add_argument("--first-run-days", type=int, default=365,
                    help="backfill window when no data exists yet")
    ap.add_argument("--pause", type=float, default=0.7, help="seconds between NSE requests")
    args = ap.parse_args()

    BHAV_DIR.mkdir(parents=True, exist_ok=True)
    if not SUMMARY.exists():
        args.backfill_days = max(args.backfill_days, args.first_run_days)
    now_ist = datetime.now(IST)
    last = now_ist.date() if now_ist.hour >= PUBLISHED_AFTER_IST else now_ist.date() - timedelta(days=1)
    have = done_dates()
    todo = [last - timedelta(days=i) for i in range(args.backfill_days, -1, -1)]
    todo = [d for d in todo if d.weekday() < 5 and d.isoformat() not in have]
    print(f"{len(todo)} trading day(s) to fetch, up to {last}")

    arch = NSEArchives()
    attempts = json.loads(ATTEMPTS.read_text()) if ATTEMPTS.exists() else {}
    new_rows, fetched, failed, streak = [], 0, 0, 0
    for d in todo:
        key = d.isoformat()
        try:
            raw = arch.bhavcopy_fo_raw(d)
            df = parse_bhav(raw)
            if df.empty:
                raise ValueError("no index F&O rows")
        except Exception as e:
            failed += 1
            streak += 1
            attempts[key] = attempts.get(key, 0) + 1
            old_enough = (now_ist.date() - d).days >= 3
            if old_enough and attempts[key] >= HOLIDAY_AFTER_FAILS:
                with NO_DATA.open("a") as f:
                    f.write(key + "\n")
                attempts.pop(key)
                print(f"  {d}: no data after {HOLIDAY_AFTER_FAILS} runs, marked as holiday")
            else:
                print(f"  {d}: not available ({type(e).__name__}: {str(e)[:80]})")
            if streak >= 6 and fetched == 0:
                print("  6 failures in a row with no success: NSE is probably blocking. Stopping this run.")
                break
            time.sleep(args.pause)
            continue
        streak = 0
        attempts.pop(key, None)
        snap = snapshot(df)
        with gzip.open(BHAV_DIR / f"{key}.csv.gz", "wt") as f:
            snap.to_csv(f, index=False)
        new_rows += summarise(df)
        fetched += 1
        print(f"  {d}: {len(df)} index F&O rows, kept {len(snap)}")
        time.sleep(args.pause)

    ATTEMPTS.write_text(json.dumps(attempts, indent=1, sort_keys=True))
    if new_rows:
        new = pd.DataFrame(new_rows)
        if SUMMARY.exists():
            new = pd.concat([pd.read_csv(SUMMARY), new])
        new["date"] = new["date"].astype(str)
        new = new.drop_duplicates(["date", "symbol"], keep="last").sort_values(["date", "symbol"])
        new.to_csv(SUMMARY, index=False)
    print(f"Done: {fetched} fetched, {failed} pending")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as f:
            f.write(f"new_days={fetched}\n")
    if fetched == 0 and failed and not SUMMARY.exists():
        sys.exit(1)


if __name__ == "__main__":
    main()
