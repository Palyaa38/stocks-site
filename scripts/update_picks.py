"""Scan a watchlist for breakout setups and write picks.json.

Rules (all on daily bars, using the latest close):
  - Close above the 50-day average (uptrend)
  - Close within 3% of the 20-day high (near a breakout)
  - Today's volume at least 1.2x the 20-day average
  - RSI(14) between 50 and 78 (momentum, not blown out)
  - Average daily dollar volume of at least $20M (easy to trade)
Sizing: stop = entry - 1.5 x ATR(14), target = entry + 2 x risk per share.
Shares are capped so risk stays under MAX_RISK and cost stays under ACCOUNT.
"""
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

ACCOUNT = 300
MAX_RISK = 100
MAX_PICKS = 5

WATCHLIST = [
    "F", "SOFI", "PLTR", "HOOD", "RIVN", "NIO", "AMD", "INTC", "BAC", "T",
    "PFE", "SNAP", "UBER", "MARA", "RIOT", "AAL", "CCL", "NCLH", "DAL", "UAL",
    "PYPL", "XYZ", "ROKU", "DKNG", "AFRM", "UPST", "LCID", "PLUG", "CSCO", "KO",
    "PEP", "WMT", "DIS", "MU", "AMAT", "ON", "QCOM", "ABNB", "LYFT", "ZM",
    "PINS", "SMCI", "SOUN", "IONQ", "RKLB", "JOBY", "ACHR", "OPEN", "CHWY", "KMI",
    "OXY", "XOM", "SLB", "HAL", "FCX", "VZ", "WFC", "C", "GE", "NVDA",
]

ROOT = Path(__file__).resolve().parent.parent


def rsi(close: pd.Series, n: int = 14) -> float:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, float("nan"))
    return float(100 - 100 / (1 + rs.iloc[-1]))


def atr(df: pd.DataFrame, n: int = 14) -> float:
    prev_close = df["Close"].shift()
    tr = pd.concat(
        [df["High"] - df["Low"], (df["High"] - prev_close).abs(), (df["Low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return float(tr.rolling(n).mean().iloc[-1])


def evaluate(symbol: str, df: pd.DataFrame):
    df = df.dropna()
    if len(df) < 60:
        return None
    close = df["Close"]
    last = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    sma50 = float(close.rolling(50).mean().iloc[-1])
    high20 = float(df["High"].tail(20).max())
    vol_avg = float(df["Volume"].iloc[-21:-1].mean())
    vol_ratio = float(df["Volume"].iloc[-1]) / vol_avg if vol_avg else 0
    dollar_vol = float((df["Close"] * df["Volume"]).tail(20).mean())
    r = rsi(close)
    a = atr(df)

    if last > ACCOUNT or last <= sma50 or last < 0.97 * high20:
        return None
    if vol_ratio < 1.2 or not (50 <= r <= 78) or dollar_vol < 20_000_000 or not a or math.isnan(a):
        return None

    risk_ps = 1.5 * a
    shares = min(math.floor(MAX_RISK / risk_ps), math.floor(ACCOUNT / last))
    if shares < 1:
        return None

    entry = round(last, 2)
    stop = round(last - risk_ps, 2)
    target = round(last + 2 * risk_ps, 2)
    score = min(vol_ratio, 3) + 2 * (last / high20) + min((last / sma50 - 1) * 5, 1)
    return {
        "symbol": symbol,
        "price": entry,
        "change_pct": round((last / prev - 1) * 100, 2),
        "entry": entry,
        "stop": stop,
        "target": target,
        "shares": shares,
        "cost": round(shares * entry, 2),
        "risk": round(shares * (entry - stop), 2),
        "reward": round(shares * (target - entry), 2),
        "volume_ratio": round(vol_ratio, 2),
        "rsi": round(r, 1),
        "note": "",
        "_score": score,
        "_date": df.index[-1].strftime("%Y-%m-%d"),
    }


def add_notes(picks):
    """Optional: one plain sentence per pick, written only from the numbers above."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not picks:
        return
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=key)
        facts = [
            {k: p[k] for k in ("symbol", "change_pct", "volume_ratio", "rsi", "entry", "stop", "target")}
            for p in picks
        ]
        msg = client.messages.create(
            model="claude-sonnet-5-5",
            max_tokens=600,
            messages=[{
                "role": "user",
                "content": (
                    "For each stock setup below, write one plain sentence (max 20 words) on what the "
                    "numbers show. Use only these numbers. Do not mention news, earnings, or company "
                    "facts, and do not tell anyone to buy. Reply with only a JSON object mapping "
                    "symbol to sentence.\n" + json.dumps(facts)
                ),
            }],
        )
        text = msg.content[0].text.strip().strip("`")
        if text.startswith("json"):
            text = text[4:]
        notes = json.loads(text)
        for p in picks:
            p["note"] = str(notes.get(p["symbol"], ""))[:200]
    except Exception as exc:  # notes are optional; never fail the run over them
        print("Skipping notes:", exc)


def main():
    data = yf.download(
        WATCHLIST, period="6mo", interval="1d", group_by="ticker",
        auto_adjust=True, progress=False, threads=True,
    )
    found = []
    for sym in WATCHLIST:
        try:
            result = evaluate(sym, data[sym])
        except Exception as exc:
            print(f"{sym}: skipped ({exc})")
            continue
        if result:
            found.append(result)

    found.sort(key=lambda p: p["_score"], reverse=True)
    picks = found[:MAX_PICKS]
    data_date = max((p["_date"] for p in found), default=None)
    if data_date is None:
        # still record the latest market date even when nothing qualifies
        try:
            data_date = data[WATCHLIST[0]].dropna().index[-1].strftime("%Y-%m-%d")
        except Exception:
            data_date = None

    add_notes(picks)
    for p in picks:
        p.pop("_score", None)
        p.pop("_date", None)

    out = {
        "status": "ok" if picks else "no_setups",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_date": data_date,
        "account": ACCOUNT,
        "max_risk": MAX_RISK,
        "picks": picks,
    }
    (ROOT / "picks.json").write_text(json.dumps(out, indent=2) + "\n")
    print(f"Wrote {len(picks)} picks for {data_date}")


if __name__ == "__main__":
    main()
