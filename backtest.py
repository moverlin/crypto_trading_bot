"""Test the buy-low, sell-high rules on past candles, with fees. Run:  python backtest.py [SYMBOL] [DAYS]
Needs Robinhood's historical-candles endpoint (RH_CANDLES_PATH). VERIFY the path and fields on your first run;
if it isn't available, the bot's own journal is the test. Read the results before going live."""
import sys
import time

import numpy as np

import config as C
import strategy as S
from exchange import Exchange

BAR_MIN = 5


def fetch_history(ex: Exchange, symbol: str, days: int):
    """[ts, open, high, low, close] bars, oldest first. Field names are a best guess: check the response on first run."""
    d = ex._request("GET", C.RH_CANDLES_PATH, params={"symbols": symbol, "interval": "5minute", "span": "week"})
    rows = []
    for c in d.get("results", [d]):
        for b in c.get("historicals", []):
            rows.append([b["begins_at"], float(b["open_price"]), float(b["high_price"]), float(b["low_price"]),
                         float(b["close_price"])])
    return sorted(rows)


def simulate(bars):
    """Signals use closed bars only and entries fill at the next bar's open, so the test can't see the future."""
    ts, o, h, l, c = (np.array(x) for x in zip(*[b[0:1] + b[1:5] for b in bars]))
    win = max(1, C.DIP_WINDOW_MIN // BAR_MIN)
    trades, pos = [], None
    for i in range(win + 1, len(bars) - 1):
        if pos is None:
            avg = c[i - win:i + 1].mean()
            dip = (avg - c[i]) / avg * 100
            drop_1h = (c[i] / c[max(0, i - 12)] - 1) * 100
            turning = c[i] >= c[i - 1]
            if dip >= C.DIP_PCT and drop_1h >= -C.MAX_1H_DROP_PCT and turning:
                entry = o[i + 1] * (1 + C.PAPER_SLIPPAGE_PCT / 100)
                pos = {"entry": entry, "idx": i + 1}
            continue
        j = pos["idx"]
        held = (j - pos["idx"]) * BAR_MIN
        # exits checked on this bar, using the bar's low/high for stop and target levels
        hold_min = (j - pos["idx"]) * BAR_MIN
        cost = pos["entry"]
        target = cost * (1 + (C.TARGET_NET_PCT + 2 * C.FEE_PCT) / 100)
        stop = cost * (1 - ((C.STOP_NET_PCT or 0) + 2 * C.FEE_PCT) / 100)
        reason = price = None
        if C.STOP_NET_PCT is not None and l[j] <= stop:
            reason, price = "stop", stop
        elif h[j] >= target:
            reason, price = "target", target
        elif hold_min >= C.MAX_HOLD_MIN:
            reason, price = "12-hour limit", c[j]
        elif hold_min >= C.PREFERRED_HOLD_MIN and c[j] >= cost * (1 + 2 * C.FEE_PCT / 100):
            reason, price = "6 hours", c[j]
        if reason:
            exit_p = price * (1 - C.PAPER_SLIPPAGE_PCT / 100)
            trades.append({"net": S.net_pct(cost, 1.0, exit_p), "reason": reason, "hold_min": hold_min})
            pos = None
    return trades


def summarize(symbol, trades, bars):
    if not trades:
        return f"{symbol}: no trades"
    net = np.array([t["net"] for t in trades])
    reasons = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    bh = (bars[-1][4] / bars[0][4] - 1) * 100
    return (f"{symbol}: {len(trades)} trades | win {(net > 0).mean():.1%} (need {S.breakeven_win_rate():.0f}%) | "
            f"avg net {net.mean():+.2f}% | sum of trades {net.sum():+.1f}% | avg hold "
            f"{np.mean([t['hold_min'] for t in trades]):.0f} min | exits: "
            + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items())) + f" | buy-and-hold {bh:+.1f}%")


def main():
    symbols = [sys.argv[1]] if len(sys.argv) > 1 else C.SYMBOLS
    ex = Exchange()
    ex.load_pairs()
    print(f"Backtest: {BAR_MIN}-minute bars, fees {C.FEE_PCT}% per side, target +{C.TARGET_NET_PCT}% net, "
          f"stop -{C.STOP_NET_PCT}%, max hold {C.MAX_HOLD_MIN} min\n")
    for s in symbols:
        try:
            bars = fetch_history(ex, s, 7)
        except Exception as e:
            print(f"{s}: could not fetch history ({e})\n")
            continue
        print(summarize(s, simulate(bars), bars) + "\n")


if __name__ == "__main__":
    main()
