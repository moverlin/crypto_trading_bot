"""Buy low, sell high. Pure functions: no orders are placed here.

BUY LOW : the price is at least DIP_PCT below its own recent average, the coin has NOT fallen more than
          MAX_1H_DROP_PCT in the last hour, and the spread is under MAX_SPREAD_PCT (a sanity limit).
SELL HIGH: the net gain needed depends on how long the coin has been held (TARGET_BY_HOLD), scaled by the
          time of day and by news (see config.py). Stop at STOP_NET_PCT. At MAX_HOLD_MIN, sell regardless."""
import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import config as C


class PriceHistory:
    """Recent mid-prices per coin, in memory (restarts empty when the bot restarts)."""

    def __init__(self):
        self._h = {}

    def record(self, symbol: str, mid: float, now: float):
        h = self._h.setdefault(symbol, deque(maxlen=5000))
        h.append((now, mid))
        while h and now - h[0][0] > 3 * 3600:
            h.popleft()

    def average(self, symbol: str, now: float, window_min: float = None, min_history_min: float = None) -> Optional[float]:
        """Average mid over the last window_min minutes (default: the dip window). None until enough history exists."""
        window_min = C.DIP_WINDOW_MIN if window_min is None else window_min
        min_history_min = C.MIN_HISTORY_MIN if min_history_min is None else min_history_min
        h = self._h.get(symbol)
        if not h:
            return None
        window = [m for t, m in h if now - t <= window_min * 60]
        oldest = next((t for t, _ in h if now - t <= window_min * 60), None)
        if not window or oldest is None or now - oldest < min_history_min * 60:
            return None
        return sum(window) / len(window)

    def change(self, symbol: str, now: float, minutes: float) -> Optional[float]:
        h = self._h.get(symbol)
        if not h or now - h[0][0] < minutes * 60:
            return None
        past = min(h, key=lambda s: abs((now - s[0]) - minutes * 60))[1]
        last = h[-1][1]
        return (last / past - 1) * 100 if past else None

    def vol_1m_pct(self, symbol: str, now: float) -> Optional[float]:
        """Typical one-minute move in percent, from the last hour of samples. None if there isn't enough data."""
        h = [(t, m) for t, m in self._h.get(symbol, []) if now - t <= 3600]
        if len(h) < 10:
            return None
        rets = [(h[i][1] / h[i - 1][1] - 1) * 100 for i in range(1, len(h)) if h[i - 1][1]]
        span_min = (h[-1][0] - h[0][0]) / 60
        if len(rets) < 5 or span_min <= 0:
            return None
        mean = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
        per_min = (len(h) - 1) / span_min
        return sd * math.sqrt(per_min)

    def momentum_z(self, symbol: str, now: float) -> Optional[float]:
        """1-hour change in units of typical one-minute moves (sqrt-of-time scaled). Positive = trending up."""
        c1h, vol = self.change(symbol, now, 60), self.vol_1m_pct(symbol, now)
        if c1h is None or not vol:
            return None
        return c1h / (vol * math.sqrt(60))


@dataclass
class Buy:
    symbol: str
    ask: float
    bid: float
    mid: float
    avg_mid: Optional[float]
    dip_pct: Optional[float]
    change_1m: Optional[float]
    change_1h: Optional[float]
    spread_pct: float
    reasons: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.reasons


def evaluate_buy(symbol: str, bid: float, ask: float, history: PriceHistory, now: float, record: bool = True) -> Buy:
    mid = (bid + ask) / 2
    if record:
        history.record(symbol, mid, now)
    avg = history.average(symbol, now)
    dip = (avg - mid) / avg * 100 if avg else None
    c1m = history.change(symbol, now, 1)
    c1h = history.change(symbol, now, 60)
    spread_pct = (ask - bid) / ask * 100
    reasons = []
    if avg is None:
        reasons.append(f"less than {C.MIN_HISTORY_MIN} min of price history")
    elif dip < C.DIP_PCT:
        reasons.append(f"dip {dip:+.2f}% short of {C.DIP_PCT:.1f}%")
    if C.TREND_FILTER_ENABLED:
        trend_avg = history.average(symbol, now, C.TREND_WINDOW_MIN, C.TREND_WINDOW_MIN)
        if trend_avg is None:
            reasons.append(f"less than {C.TREND_WINDOW_MIN} min of history for the trend check")
        else:
            gap = (mid / trend_avg - 1) * 100
            if gap < -C.TREND_TOLERANCE_PCT:
                reasons.append(f"downtrend: {gap:+.2f}% below its {C.TREND_WINDOW_MIN}-min average "
                               f"(limit -{C.TREND_TOLERANCE_PCT:.1f}%)")
    if c1h is not None and c1h < -C.MAX_1H_DROP_PCT:
        reasons.append(f"fell {c1h:.1f}% in the last hour (limit {C.MAX_1H_DROP_PCT:.0f}%)")
    if C.REQUIRE_TURNING_UP and c1m is not None and c1m < 0:
        reasons.append("still falling in the last minute")
    if spread_pct > C.MAX_SPREAD_PCT:
        reasons.append(f"spread {spread_pct:.2f}% too wide")
    return Buy(symbol, ask, bid, mid, avg, dip, c1m, c1h, spread_pct, reasons)


# ---------- time of day and news factors -----------------------------------------------------------
def time_factor(epoch: float):
    """(factor, label) for the time of day in Eastern time. Weekends use 1.0."""
    dt = datetime.fromtimestamp(epoch, C.TZ)
    if dt.weekday() >= 5:
        return 1.0, "weekend"
    minute = dt.hour * 60 + dt.minute
    for (sh, sm), (eh, em), factor, label in C.TIME_OF_DAY_FACTORS:
        if sh * 60 + sm <= minute < eh * 60 + em:
            return factor, label
    return 1.0, "normal"


def news_factor(coin_score: float, macro_score: float):
    """(factor, combined score). Positive news raises the target, negative news lowers it, within FACTOR_MIN..MAX."""
    combined = C.COIN_SENT_WEIGHT * coin_score + C.MACRO_SENT_WEIGHT * macro_score
    factor = max(C.FACTOR_MIN, min(C.FACTOR_MAX, 1 + C.SENT_SENS * combined))
    return factor, combined


def tilt(coin_score: float, macro_score: float, momentum_z: Optional[float]) -> float:
    """Single direction score in [-1, 1] for the logs: news plus trend. Used for analysis only (not a trade rule)."""
    m = 0.0 if momentum_z is None else max(-1.0, min(1.0, momentum_z / 3))
    return max(-1.0, min(1.0, 0.5 * coin_score + 0.2 * macro_score + 0.3 * m))


# ---------- sell side ----------------------------------------------------------------------------
def target_for_hold(hold_secs: float) -> float:
    """Base target (percent) from the TARGET_BY_HOLD table: the row whose start time has passed."""
    target = C.TARGET_BY_HOLD[0][1]
    for start, pct in C.TARGET_BY_HOLD:
        if hold_secs >= start:
            target = pct
    return target


@dataclass
class Exit:
    reason: str
    bid: float
    net_pct: float
    hold_min: float
    target_pct: float


def net_pct(cost: float, qty: float, bid: float) -> float:
    """Net gain (percent) if the coins were sold at `bid` now, after fees."""
    proceeds = qty * bid * (1 - C.FEE_PCT / 100)
    return (proceeds - cost) / cost * 100


def stop_for_hold(hold_secs: float) -> float:
    """Loss limit (percent) for a position held this long, from TIME_STOP_TABLE. inf if the stop is turned off."""
    if C.STOP_NET_PCT is None:
        return float("inf")
    limit = C.TIME_STOP_TABLE[0][1]
    for start, pct in C.TIME_STOP_TABLE:
        if hold_secs >= start:
            limit = pct
    return limit


def evaluate_exit(pos: dict, bid: float, now: float, coin_score: float = 0.0, macro_score: float = 0.0) -> Optional[Exit]:
    hold_secs = now - pos["opened_epoch"]
    hold_min = hold_secs / 60
    net = net_pct(pos["cost"], pos["qty"], bid)
    base = target_for_hold(hold_secs)
    tf, tlabel = time_factor(now)
    nf, _ = news_factor(coin_score, macro_score)
    target = base * tf * nf
    if hold_min >= C.MAX_HOLD_MIN:
        reason = "12-hour limit"
    elif net >= target:
        reason = (f"target {target:.2f}% after {hold_min:.1f} min (base {base:g}% x time {tf:g} [{tlabel}] "
                  f"x news {nf:.2f}): net {net:+.2f}%")
    elif net <= -stop_for_hold(hold_secs):
        reason = f"stop (limit -{stop_for_hold(hold_secs):g}% at {hold_min:.0f} min): net {net:+.2f}%"
    else:
        return None
    return Exit(reason, bid, net, hold_min, target)


def breakeven_win_rate() -> float:
    win = C.TARGET_NET_PCT
    loss = C.STOP_NET_PCT if C.STOP_NET_PCT is not None else 10.0
    return loss / (win + loss) * 100
