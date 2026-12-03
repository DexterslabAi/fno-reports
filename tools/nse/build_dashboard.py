"""Build oi/index.html (OI dashboard) from data/nse and send a Telegram summary.

Telegram is optional: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to enable it.
"""
import gzip
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "nse"
OUT = ROOT / "oi" / "index.html"
PAGE_URL = os.environ.get("DASHBOARD_URL", "https://dexterslabai.github.io/fno-reports/oi/")
IST = timezone(timedelta(hours=5, minutes=30))
NAMES = {"NIFTY": "Nifty 50", "BANKNIFTY": "Bank Nifty", "FINNIFTY": "Fin Nifty", "MIDCPNIFTY": "Midcap Select"}
STRIKES_EACH_SIDE = 15
HISTORY_DAYS = 120


def buildup(price_chg, oi_chg):
    if price_chg is None or oi_chg is None or pd.isna(price_chg) or pd.isna(oi_chg):
        return "n/a"
    if price_chg >= 0 and oi_chg >= 0:
        return "Long build-up"
    if price_chg < 0 and oi_chg >= 0:
        return "Short build-up"
    if price_chg >= 0 and oi_chg < 0:
        return "Short covering"
    return "Long unwinding"


def num(x, nd=0):
    return None if x is None or pd.isna(x) else round(float(x), nd)


def build_symbol(sym, summ, chain_day):
    s = summ[summ["symbol"] == sym].sort_values("date").tail(HISTORY_DAYS)
    if s.empty:
        return None
    cur = s.iloc[-1]
    prev = s.iloc[-2] if len(s) > 1 else None
    near = str(cur["near_expiry"])
    ch = chain_day[(chain_day["symbol"] == sym) & (chain_day["expiry"] == near)
                   & chain_day["opt"].isin(["CE", "PE"])]
    strikes = sorted(ch["strike"].unique())
    if strikes:
        atm = min(strikes, key=lambda k: abs(k - cur["spot"]))
        i = strikes.index(atm)
        strikes = strikes[max(0, i - STRIKES_EACH_SIDE): i + STRIKES_EACH_SIDE + 1]
    ch = ch[ch["strike"].isin(strikes)]
    ce = ch[ch["opt"] == "CE"].set_index("strike")
    pe = ch[ch["opt"] == "PE"].set_index("strike")

    def col(df, c):
        return [num(df[c].get(k), 2) if k in df.index else None for k in strikes]

    spot_chg = cur["spot"] - prev["spot"] if prev is not None else None
    fut_chg = (cur["fut_close"] - prev["fut_close"]) if prev is not None else None
    days_left = (pd.to_datetime(near) - pd.to_datetime(cur["date"])).days

    def top_adds(df, opt):
        t = df.reset_index().sort_values("oi_chg", ascending=False).head(5)
        return [{"opt": opt, "strike": num(r.strike), "oi": int(r.oi), "oi_chg": int(r.oi_chg),
                 "close": num(r.close, 2)} for r in t.itertuples()]

    return {
        "symbol": sym, "name": NAMES.get(sym, sym), "date": str(cur["date"]),
        "cards": {
            "spot": num(cur["spot"], 2),
            "spot_chg": num(spot_chg, 2),
            "spot_chg_pct": num(spot_chg / prev["spot"] * 100, 2) if prev is not None else None,
            "pcr_near": num(cur["pcr_near"], 2),
            "pcr_prev": num(prev["pcr_near"], 2) if prev is not None else None,
            "max_pain": num(cur["max_pain_near"]),
            "call_wall": num(ce["oi"].idxmax()) if not ce.empty else None,
            "put_wall": num(pe["oi"].idxmax()) if not pe.empty else None,
            "expiry": near, "days_left": int(days_left),
            "fut_premium": num(cur["fut_close"] - cur["spot"], 2),
            "fut_oi_chg": num(cur["fut_oi_chg"]),
            "fut_buildup": buildup(fut_chg, cur["fut_oi_chg"]),
        },
        "chain": {"strikes": strikes, "ce_oi": col(ce, "oi"), "pe_oi": col(pe, "oi"),
                  "ce_chg": col(ce, "oi_chg"), "pe_chg": col(pe, "oi_chg")},
        "history": {"date": s["date"].astype(str).tolist(), "spot": s["spot"].round(2).tolist(),
                    "pcr": s["pcr_near"].round(3).tolist(),
                    "max_pain": s["max_pain_near"].tolist()},
        "adds": top_adds(ce, "CE") + top_adds(pe, "PE"),
    }


def telegram(payload):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram not configured, skipping message")
        return
    lines = [f"*NSE OI prep* for next session ({payload[0]['date']})", ""]
    for p in payload:
        c = p["cards"]
        chg = f"{c['spot_chg_pct']:+.2f}%" if c["spot_chg_pct"] is not None else ""
        lines.append(f"*{p['name']}* {c['spot']:,.2f} {chg}")
        lines.append(f"PCR {c['pcr_near']} | Max pain {c['max_pain']:,.0f} | Call wall {c['call_wall']:,.0f} | "
                     f"Put wall {c['put_wall']:,.0f}")
        lines.append(f"Futures: {c['fut_buildup']} | Expiry {c['expiry']} ({c['days_left']}d)")
        lines.append("")
    lines.append(f"[Open dashboard]({PAGE_URL})")
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": "\n".join(lines), "parse_mode": "Markdown",
                            "disable_web_page_preview": True}, timeout=20)
    print("Telegram:", r.status_code, r.text[:200] if r.status_code != 200 else "sent")


def main():
    summ = pd.read_csv(DATA / "summary.csv")
    last = summ["date"].max()
    with gzip.open(DATA / "bhav" / f"{last}.csv.gz", "rt") as f:
        chain_day = pd.read_csv(f)
    chain_day["expiry"] = chain_day["expiry"].astype(str)
    order = [s for s in NAMES if s in set(summ["symbol"])]
    payload = [p for p in (build_symbol(s, summ, chain_day) for s in order) if p]
    generated = datetime.now(IST).strftime("%d %b %Y, %H:%M IST")
    html = (Path(__file__).parent / "template.html").read_text()
    html = html.replace("__DATA__", json.dumps(payload, separators=(",", ":"))) \
               .replace("__GENERATED__", generated).replace("__ASOF__", str(last))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html)
    print(f"Wrote {OUT} for {last} ({len(payload)} indices)")
    if os.environ.get("SEND_TELEGRAM", "1") == "1":
        telegram(payload)


if __name__ == "__main__":
    main()
