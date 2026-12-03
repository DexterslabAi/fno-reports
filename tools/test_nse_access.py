"""Check whether jugaad-data gets through NSE from a GitHub Actions runner."""
from datetime import date, timedelta

results = []

def check(name, fn):
    try:
        results.append((name, "PASS", fn()))
    except Exception as e:
        results.append((name, "FAIL", f"{type(e).__name__}: {str(e)[:150]}"))

def last_weekday(n_back=1):
    d = date.today() - timedelta(days=n_back)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d

from jugaad_data.nse import NSELive, index_df, stock_df, NSEArchives
n = NSELive()
check("Live: NIFTY 50 index", lambda: n.live_index("NIFTY 50")["data"][0]["lastPrice"])
check("Live: NIFTY option chain", lambda: f"{len(n.index_option_chain('NIFTY')['records']['data'])} rows")
to_d = last_weekday(1); from_d = to_d - timedelta(days=30)
check("History: NIFTY 50 index_df", lambda: f"{len(index_df('NIFTY 50', from_d, to_d))} rows")
check("History: SBIN stock_df", lambda: f"{len(stock_df('SBIN', from_d, to_d))} rows")
arch = NSEArchives()
def fo_bhav():
    for back in range(1, 8):
        d = last_weekday(back)
        try:
            raw = arch.bhavcopy_fo_raw(d)
            lines = raw.splitlines()
            return f"{d}: {len(lines)} lines | header: {lines[0][:300]}"
        except Exception:
            continue
    raise RuntimeError("no F&O bhavcopy in last 7 weekdays")
check("Archive: F&O bhavcopy", fo_bhav)
for name, status, out in results:
    print(f"{status:5} | {name:30} | {out}")
print(f"{sum(r[1]=='PASS' for r in results)}/{len(results)} passed")
