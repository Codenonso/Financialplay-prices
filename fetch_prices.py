"""Fetch real market prices for FinancialPlay and write data/prices.json.

Stocks, ETFs and forex: Yahoo Finance (via yfinance), current price + previous close.
Stocks trade 23/5 (Sun 9 PM to Fri 8 PM ET, break 8-9 PM), so stock prices use the latest
extended-hours bar (pre-market, after-hours, overnight where Yahoo has it), and the previous
close is the last regular close before the current trading day.
Crypto: Coinbase spot rates, with Kraken's daily open (00:00 UTC) for the day's change.
"""
import io, json, os, sys, time, datetime as dt
import requests, pandas as pd, yfinance as yf

UA = {"User-Agent": "Mozilla/5.0 (FinancialPlay price job)"}
OUT = "data/prices.json"

CRYPTO = "BTC ETH SOL XRP DOGE ADA LINK AVAX LTC DOT BCH XLM TRX SHIB PEPE SUI TON UNI ATOM NEAR APT USDC USDT PAXG XMR ETC AAVE BNB HBAR FIL ARB OP POL ALGO WIF BONK TRUMP".split()
KRAKEN_ALIAS = {"BTC": "XBT", "DOGE": "XDG"}
FX = "EUR GBP JPY CAD CHF AUD NZD NGN ZAR KES GHS INR CNY MXN BRL SEK NOK DKK HKD SGD TRY AED SAR EGP XOF XAF PLN KRW ILS THB PHP IDR MYR UGX TZS RWF MAD PKR BDT VND CZK HUF COP CLP ARS PEN".split()


def wiki_table(url, sym_cols, name_cols):
    html = requests.get(url, headers=UA, timeout=30).text
    out = {}
    for t in pd.read_html(io.StringIO(html)):
        sc = next((c for c in t.columns if str(c) in sym_cols), None)
        nc = next((c for c in t.columns if str(c) in name_cols), None)
        if sc is None or nc is None or len(t) < 50:
            continue
        for s, n in zip(t[sc], t[nc]):
            s = str(s).strip().upper()
            if s and s != "NAN":
                out[s] = str(n).strip()
        break
    return out


def universe():
    names = {}
    for url, sc, nc in [
        ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", {"Symbol"}, {"Security"}),
        ("https://en.wikipedia.org/wiki/Nasdaq-100", {"Ticker", "Symbol"}, {"Company", "Security"}),
    ]:
        try:
            names.update(wiki_table(url, sc, nc))
        except Exception as e:
            print("index list failed", url, e, file=sys.stderr)
    syms = set(names)
    for f in ("tickers.txt",):
        if os.path.exists(f):
            for line in open(f):
                for s in line.split("#")[0].upper().split():
                    syms.add(s)
    for s in os.environ.get("EXTRA_TICKERS", "").replace(",", " ").split():
        s = s.strip().upper()
        if s and len(s) <= 12 and all(ch.isalnum() or ch in ".-" for ch in s):
            syms.add(s)
    return sorted(syms), names


def ref_dates(now):
    """Start-of-period dates for the treemap: 1 week, 1 month, YTD (last close of last year), 1 year."""
    d = now.date()
    return [d - dt.timedelta(days=7), d - dt.timedelta(days=30), dt.date(d.year - 1, 12, 31), d - dt.timedelta(days=365)]


def close_on_or_before(c, day):
    """Last close on or before `day` from a date-indexed series, or None."""
    idx = [i for i, ts in enumerate(c.index) if pd.Timestamp(ts).date() <= day]
    return float(c.iloc[idx[-1]]) if idx else None


HIST = {}  # ysym -> [w, m, ytd, y] reference closes


def yahoo_quotes(ysyms, refs=None):
    """Return {ysym: (last, prev_close)} from daily bars; fills HIST when refs given."""
    out = {}
    for k in range(0, len(ysyms), 200):
        chunk = ysyms[k:k + 200]
        for attempt in range(3):
            try:
                df = yf.download(chunk, period="2y" if refs else "7d", interval="1d", group_by="ticker",
                                 auto_adjust=False, threads=True, progress=False)
                break
            except Exception as e:
                print("yahoo retry", e, file=sys.stderr)
                time.sleep(5)
        else:
            continue
        for y in chunk:
            try:
                c = (df[y]["Close"] if len(chunk) > 1 else df["Close"]).dropna()
                if isinstance(c, pd.DataFrame):
                    c = c.iloc[:, 0]
                if len(c) >= 1:
                    last = float(c.iloc[-1])
                    prev = float(c.iloc[-2]) if len(c) >= 2 else None
                    if last > 0:
                        out[y] = (last, prev, pd.Timestamp(c.index[-1]).date())
                        if refs:
                            HIST[y] = [rnd(close_on_or_before(c, r)) for r in refs]
            except Exception:
                pass
    return out


ET = "America/New_York"


def trade_day(now):
    """Trading day the market is in at `now` (UTC): sessions run 9 PM ET the evening before to 8 PM ET
    (8-9 PM belongs to the day that just ended). Weekends map back to Friday; holidays aren't special-cased."""
    et = pd.Timestamp(now).tz_convert(ET)
    d = et.date() + dt.timedelta(days=1) if et.hour >= 21 else et.date()
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    if et.hour >= 21 and et.weekday() == 6:  # Sunday evening opens Monday
        d = et.date() + dt.timedelta(days=1)
    return d


def yahoo_ext(ysyms):
    """Latest extended-hours price per symbol from 5-minute bars incl. pre/post market: {ysym: (price, ts_utc)}."""
    out = {}
    for k in range(0, len(ysyms), 200):
        chunk = ysyms[k:k + 200]
        for attempt in range(3):
            try:
                df = yf.download(chunk, period="5d", interval="5m", prepost=True, group_by="ticker",
                                 auto_adjust=False, threads=True, progress=False)
                break
            except Exception as e:
                print("yahoo ext retry", e, file=sys.stderr)
                time.sleep(5)
        else:
            continue
        for y in chunk:
            try:
                c = (df[y]["Close"] if len(chunk) > 1 else df["Close"]).dropna()
                if isinstance(c, pd.DataFrame):
                    c = c.iloc[:, 0]
                if len(c) and float(c.iloc[-1]) > 0:
                    out[y] = (float(c.iloc[-1]), pd.Timestamp(c.index[-1]))
            except Exception:
                pass
    return out


def rnd(x):
    if x is None:
        return None
    a = abs(x)
    return round(x, 2 if a >= 100 else 4 if a >= 1 else 8 if a >= 0.0001 else 12)


def main():
    now = dt.datetime.now(dt.timezone.utc)
    syms, names = universe()
    ymap = {s: s.replace(".", "-") for s in syms}
    refs = ref_dates(now)
    q = yahoo_quotes(list(ymap.values()), refs)
    try:
        ext = yahoo_ext(list(q))
    except Exception as e:
        print("extended-hours prices failed", e, file=sys.stderr)
        ext = {}
    day = trade_day(now)
    s_px, pc, missing, hist = {}, {}, [], {}
    n_ext = 0
    for s, y in ymap.items():
        if y in q:
            last, prev, ldate = q[y]
            # previous close = last regular close before the current trading day
            prevc = prev if ldate >= day else last
            price = last
            e = ext.get(y)
            if e:
                ts = e[1].tz_localize("UTC") if e[1].tzinfo is None else e[1]
                if ts.tz_convert(ET).date() >= ldate:
                    price = e[0]
                    n_ext += 1
            s_px[s] = rnd(price)
            if prevc:
                pc[s] = rnd(prevc)
            if y in HIST:
                hist[s] = HIST[y]
        else:
            missing.append(s)

    # forex: units of each currency per 1 USD
    fx, fxp = {}, {}
    fq = yahoo_quotes([f"USD{c}=X" for c in FX], refs)
    fxh = {c: HIST[f"USD{c}=X"] for c in FX if f"USD{c}=X" in HIST}
    try:
        cb = requests.get("https://api.coinbase.com/v2/exchange-rates?currency=USD", headers=UA, timeout=30).json()["data"]["rates"]
    except Exception as e:
        print("coinbase failed", e, file=sys.stderr)
        cb = {}
    for c in FX:
        y = fq.get(f"USD{c}=X")
        if y:
            fx[c] = rnd(y[0])
            if y[1]:
                fxp[c] = rnd(y[1])
        elif c in cb:
            fx[c] = rnd(float(cb[c]))

    # crypto: Coinbase spot, Kraken daily open for the change
    cpx, cpc, ch = {}, {}, {}
    for c in CRYPTO:
        k = KRAKEN_ALIAS.get(c, c)
        try:
            r = requests.get(f"https://api.kraken.com/0/public/Ticker?pair={k}USD", headers=UA, timeout=20).json()
            if not r.get("error") and r.get("result"):
                v = next(iter(r["result"].values()))
                cpx[c] = rnd(float(v["c"][0]))
                cpc[c] = rnd(float(v["o"]))
        except Exception:
            pass
        try:  # daily candles (up to 720 days) for the treemap's period changes
            r = requests.get(f"https://api.kraken.com/0/public/OHLC?pair={k}USD&interval=1440", headers=UA, timeout=20).json()
            if not r.get("error") and r.get("result"):
                rows = next(v for kk, v in r["result"].items() if kk != "last")
                days = [(dt.datetime.fromtimestamp(int(x[0]), dt.timezone.utc).date(), float(x[4])) for x in rows]
                ch[c] = [rnd(next((p for d, p in reversed(days) if d <= rf), None)) for rf in refs]
        except Exception:
            pass
        if c in cb and float(cb[c]) > 0:
            cpx[c] = rnd(1 / float(cb[c]))  # Coinbase spot wins when available
        time.sleep(0.2)

    data = {"t": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "s": s_px, "pc": pc, "c": cpx, "cpc": cpc,
            "fx": fx, "fxp": fxp, "hd": [r.isoformat() for r in refs], "h": hist, "ch": ch, "fxh": fxh, "n": {s: names[s] for s in s_px if s in names}, "x": sorted(missing)}
    os.makedirs("data", exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"trading day {day}; extended-hours prices for {n_ext} stocks")
    print(f"history: stocks {len(hist)} crypto {len(ch)} fx {len(fxh)}")
    print(f"stocks {len(s_px)} (missing {len(missing)}: {' '.join(missing[:40])}) crypto {len(cpx)} fx {len(fx)}")
    if len(s_px) < 50:
        sys.exit("too few stock prices, not publishing")


if __name__ == "__main__":
    main()
