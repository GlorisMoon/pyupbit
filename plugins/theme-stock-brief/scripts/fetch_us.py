#!/usr/bin/env python3
"""Fetch US closing prices without an MCP connector, as input for update.py apply.

  fetch_us.py [--out metrics.json] [--tickers NVDA,MU,...]
        Daily closes for every ticker that update.py would update (companies with a "k"
        block in data/us.json), from Yahoo Finance's chart endpoint.
        Writes {"NVDA": {"px", "ytd", "w4", "w1", "date"}, ...} and prints a summary
        plus the S&P 500 level and its year-to-date change.

  fetch_us.py --macro [--out macro.json]
        Latest value and current-month average for the macro series the tool tracks:
        US 10-year yield (ust), USD/KRW (fx), EUR/USD (usd), WTI front month (wti).
        FX and futures trade around the clock, so their latest value can be a live price.

Returns are measured from the last close: w1 against the last close at least 7 calendar
days earlier, w4 against 28 days earlier, ytd against the last close of the previous year.
Zacks Rank, PER and P/S are not available here; update.py apply leaves them as they were.
Needs network access to query1.finance.yahoo.com. Each request is tried twice.
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
UA = {"User-Agent": "Mozilla/5.0 (theme-stock-brief)"}

INDEX = ("S&P 500", "^GSPC")
MACRO = {  # id: (label, yahoo symbol)
    "ust": ("미 10년물 금리 (%)", "^TNX"),
    "fx": ("원/달러", "KRW=X"),
    "usd": ("유로/달러", "EURUSD=X"),
    "wti": ("WTI 근월물 ($)", "CL=F"),
}


def opt(args, name, default=None):
    if name in args:
        return args[args.index(name) + 1]
    return default


def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8")


def yahoo(symbol, start):
    p1 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
    p2 = int(time.time()) + 86400
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?period1={p1}&period2={p2}&interval=1d")
    res = json.loads(get(url))["chart"]["result"][0]
    offset = res["meta"].get("gmtoffset", 0)
    closes = res["indicators"]["quote"][0]["close"]
    local = lambda ts: datetime.fromtimestamp(ts + offset, timezone.utc).date()
    out = [(local(ts), float(c)) for ts, c in zip(res.get("timestamp") or [], closes) if c is not None]
    # Yahoo leaves the latest daily bar's close empty for a while and reports that close only as
    # regularMarketPrice. Use it once that session is over, never an intraday price.
    meta = res["meta"]
    price, at = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    closed = at and (at < reg.get("start", at + 1) or time.time() >= reg.get("end", float("inf")))
    if price is not None and closed and (not out or out[-1][0] < local(at)):
        out.append((local(at), float(price)))
    return out


def series(symbol, start):
    err = None
    for attempt in range(2):
        try:
            s = yahoo(symbol, start)
            if s:
                return sorted(s)
            err = "no closes"
        except Exception as e:  # network refusal, unknown symbol, changed format
            err = e
        time.sleep(1 + attempt)
    raise RuntimeError(str(err))


def close_on_or_before(s, day):
    prior = [c for d, c in s if d <= day]
    return prior[-1] if prior else None


def pct(a, b):
    return round((a / b - 1) * 100, 2) if a and b else None


def returns(s):
    last_day, px = s[-1]
    base = close_on_or_before(s, date(last_day.year - 1, 12, 31))
    return {
        "px": round(px, 2),
        "ytd": pct(px, base),
        "w4": pct(px, close_on_or_before(s, last_day - timedelta(days=28))),
        "w1": pct(px, close_on_or_before(s, last_day - timedelta(days=7))),
        "date": last_day.isoformat(),
    }


def tickers():
    d = json.loads((DATA / "us.json").read_text(encoding="utf-8"))
    seen = []
    for t in d["themes"]:
        for s in t["stages"]:
            for c in s["co"]:
                if c.get("k") is not None and c.get("c") and c["c"] not in seen:
                    seen.append(c["c"])
    return seen


def cmd_prices(args):
    start = date(date.today().year - 1, 12, 1)
    names = opt(args, "--tickers")
    todo = names.split(",") if names else tickers()
    out, failed = {}, {}
    for t in todo:
        try:
            out[t] = returns(series(t.replace(".", "-"), start))
        except Exception as e:
            failed[t] = str(e)[:160]
    path = Path(opt(args, "--out", "metrics.json"))
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    dates = sorted({v["date"] for v in out.values()})
    print(f"fetched {len(out)}/{len(todo)} tickers -> {path}")
    print(f"last close date(s): {', '.join(dates) or '-'}")
    for t, e in failed.items():
        print(f"  failed {t}: {e}")
    try:
        r = returns(series(INDEX[1], start))
        print(f"{INDEX[0]}: {r['px']:,.2f} on {r['date']} (ytd {r['ytd']}%, 1w {r['w1']}%)")
    except Exception as e:
        print(f"{INDEX[0]}: failed ({str(e)[:120]})")
    return 0 if out else 1


def cmd_macro(args):
    start = date.today() - timedelta(days=70)
    out = {}
    for k, (label, sym) in MACRO.items():
        try:
            s = series(sym, start)
        except Exception as e:
            print(f"{k:4} {label}: failed ({str(e)[:120]})")
            continue
        last_day, last = s[-1]
        month = [c for d, c in s if (d.year, d.month) == (last_day.year, last_day.month)]
        out[k] = {"last": round(last, 4), "date": last_day.isoformat(),
                  "monthAvg": round(sum(month) / len(month), 4), "monthDays": len(month)}
        print(f"{k:4} {label}: {last:,.4f} on {last_day} (month avg {out[k]['monthAvg']:,.4f}, {len(month)}d)")
    path = Path(opt(args, "--out", "macro.json"))
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"-> {path}")
    return 0 if out else 1


def main(a):
    if "-h" in a or "--help" in a:
        print(__doc__)
        return 0
    return cmd_macro(a) if "--macro" in a else cmd_prices(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
