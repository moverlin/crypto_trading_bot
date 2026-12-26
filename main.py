"""Robinhood crypto bot: buy low, sell high, with news and time-of-day adjustments. Run: python main.py
DRY RUN is the default: nothing is ordered. Set SPOT_DRY_RUN=false in .env to trade for real.

The terminal prints only trades, startup, halts and errors. Status goes to LOGS/bot.log.
Metrics for every coin are appended to metrics_log.csv every METRICS_EVERY_SECS, across all runs.
A status email is sent at startup and every EMAIL_EVERY_HOURS."""
import logging
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime
from logging.handlers import RotatingFileHandler

import config as C
import journal_report
import metrics as M
import news as N
import notifier
import strategy as S
from exchange import Exchange, RobinhoodError
from state import State

log = logging.getLogger("rh.bot")
act = logging.getLogger("action")

REJECTIONS = Counter()
CLOSEST = {"symbol": None, "dip": None}
QUOTE_FAILS = {}
QUOTE_DOWN_SINCE = {}     # symbol -> number of loops its quote has been failing
LAST_METRIC = {}


class _ConsoleFilter(logging.Filter):
    def filter(self, record):
        return record.name == "action" or record.levelno >= logging.WARNING


class _ConsoleFormatter(logging.Formatter):
    def format(self, record):
        tag = "" if record.name == "action" else f"{record.levelname}: "
        return f"\n{self.formatTime(record, '%Y-%m-%d %H:%M:%S')} {tag}{record.getMessage()}"


def setup_logging():
    os.makedirs(C.LOG_DIR, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(os.path.join(C.LOG_DIR, "bot.log"), maxBytes=5_000_000, backupCount=5)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    console = logging.StreamHandler()
    console.addFilter(_ConsoleFilter())
    console.setFormatter(_ConsoleFormatter())
    root.addHandler(fh)
    root.addHandler(console)


def _metric_row(sym, now, now_ts, bid, ask, hist, coin_s, coin_n, macro_s, macro_n, held_pos, buy, st):
    tf, tlabel = S.time_factor(now_ts)
    nf, _ = S.news_factor(coin_s, macro_s)
    row = {"ts": now.isoformat(timespec="seconds"), "symbol": sym, "price": (bid + ask) / 2, "bid": bid, "ask": ask,
           "spread_pct": (ask - bid) / ask * 100, "avg_mid": hist.average(sym, now_ts),
           "dip_pct": buy.dip_pct, "change_1m": buy.change_1m, "change_1h": buy.change_1h,
           "vol_1m_pct": hist.vol_1m_pct(sym, now_ts), "momentum_z": hist.momentum_z(sym, now_ts),
           "coin_news": coin_s, "coin_items": coin_n, "macro_news": macro_s, "macro_items": macro_n,
           "time_label": tlabel, "time_factor": tf, "news_factor": nf,
           "tilt": S.tilt(coin_s, macro_s, hist.momentum_z(sym, now_ts)), "held": int(held_pos is not None),
           "buy_ok": int(buy.ok), "buy_reasons": "; ".join(buy.reasons), "exposure_usd": st.exposure(),
           "realised_today_usd": st.realized_today, "halted": int(st.realized_today <= -C.MAX_DAILY_LOSS_USD)}
    if held_pos is not None:
        hold = now_ts - held_pos["opened_epoch"]
        row["position_net_pct"] = S.net_pct(held_pos["cost"], held_pos["qty"], bid)
        row["target_pct"] = S.target_for_hold(hold) * tf * nf
    return row


def run_once(ex: Exchange, st: State, hist: S.PriceHistory, now: datetime, news=None, mlog=None):
    news = news or N.NullNews()
    now_ts = now.timestamp()
    st.roll_day(now)
    halted = st.realized_today <= -C.MAX_DAILY_LOSS_USD
    if halted and not getattr(st, "_halt_logged", False):
        act.error("DAILY LOSS LIMIT: realised -$%.2f today (limit $%.2f). No new buys until tomorrow (ET). "
                  "Open positions are still managed.", -st.realized_today, C.MAX_DAILY_LOSS_USD)
        st._halt_logged = True
    if not halted:
        st._halt_logged = False

    if not C.DRY_RUN:   # live only: a position that left the account was sold outside the bot
        for sym, p in list(st.positions.items()):
            if ex.base_quantity(sym) < p["qty"] * 0.5:
                bid, _, _ = ex.quote(sym)
                st.close(sym, {"price": bid, "proceeds": p["qty"] * bid, "fee": 0.0}, "closed outside bot", now)
                log.info("%s no longer in the account; closed in the journal", sym)

    macro_s, macro_n = news.macro()

    # ---- quotes for every coin ----
    quotes = {}
    for sym in C.SYMBOLS:
        if not ex.tradable(sym):
            continue
        try:
            quotes[sym] = ex.quote(sym)
        except Exception as e:
            QUOTE_FAILS[sym] = QUOTE_FAILS.get(sym, 0) + 1
            QUOTE_DOWN_SINCE[sym] = QUOTE_DOWN_SINCE.get(sym, 0) + 1
            if QUOTE_DOWN_SINCE[sym] == 1:
                log.error("%s quote unavailable: %s", sym, e)     # shows on the terminal when it starts
            else:
                log.info("%s quote still unavailable (loop %d): %s", sym, QUOTE_DOWN_SINCE[sym], e)
            continue
        if sym in QUOTE_DOWN_SINCE:
            log.warning("%s quote available again after %d failed loop(s)", sym, QUOTE_DOWN_SINCE.pop(sym))
    coin_news = {sym: news.coin(sym) for sym in quotes}

    # ---- track every open position: best/worst net gain, stop-level crossing, loops with no price ----
    for sym, pos in st.positions.items():
        if sym not in quotes:
            pos["missed_loops"] = pos.get("missed_loops", 0) + 1
            continue
        bid, _, _ = quotes[sym]
        net = S.net_pct(pos["cost"], pos["qty"], bid)
        pos["last_bid"] = bid
        if net > pos.get("max_net", -1e9):
            pos["max_net"] = net
        if net < pos.get("min_net", 1e9):
            pos["min_net"], pos["min_net_epoch"] = net, now_ts
        if net <= -S.stop_for_hold(now_ts - pos["opened_epoch"]) and "stop_first_epoch" not in pos:
            pos["stop_first_epoch"] = now_ts

    # ---- sell high ----
    for sym, pos in list(st.positions.items()):
        if sym not in quotes:
            continue
        bid, _, _ = quotes[sym]
        ex_decision = S.evaluate_exit(pos, bid, now_ts, coin_news.get(sym, (0, 0))[0], macro_s)
        if ex_decision is None:
            continue
        fill = ex.sell(sym, pos["qty"], bid)
        if fill["qty"] <= 0:
            log.info("%s sell did not fill, will retry", sym)
            continue
        _, pnl, pct, hold = st.close(sym, fill, ex_decision.reason, now)
        act.info("%s SELL %s %.6g @ $%.4g (entry $%.4g) | %s | net %+.2f%% ($%+.2f) | held %.0f min | today $%+.2f",
                 "DRY RUN -" if C.DRY_RUN else "LIVE -", sym, fill["qty"], fill["price"], pos["entry_price"],
                 ex_decision.reason, pct, pnl, hold, st.realized_today)

    # ---- buy low ----
    cands = []
    buys = {}
    for sym, (bid, ask, _) in quotes.items():
        b = S.evaluate_buy(sym, bid, ask, hist, now_ts, record=True)
        buys[sym] = b
        if sym in st.positions or now_ts < st.cooldown_until.get(sym, 0):
            continue
        if b.ok:
            cands.append(b)
        else:
            for r in b.reasons:
                REJECTIONS[re.sub(r"[-+]?\d[\d.,]*%?", "#", r)] += 1
            if b.dip_pct is not None and (CLOSEST["dip"] is None or b.dip_pct > CLOSEST["dip"]):
                CLOSEST.update(symbol=sym, dip=b.dip_pct)

    # ---- metrics log: one row per coin per METRICS_EVERY_SECS ----
    if mlog is not None:
        for sym, (bid, ask, _) in quotes.items():
            if now_ts - LAST_METRIC.get(sym, 0) < C.METRICS_EVERY_SECS:
                continue
            LAST_METRIC[sym] = now_ts
            cs, cn = coin_news.get(sym, (0.0, 0))
            row = _metric_row(sym, now, now_ts, bid, ask, hist, cs, cn, macro_s, macro_n,
                              st.positions.get(sym), buys[sym], st)
            mlog.write(row)

    if not cands or halted:
        return
    if len(st.positions) >= C.MAX_OPEN_POSITIONS or st.exposure() >= C.MAX_EXPOSURE_USD:
        return
    for b in sorted(cands, key=lambda x: (x.dip_pct or 0) - C.SPREAD_RANK_WEIGHT * x.spread_pct, reverse=True)[:5]:
        usd = min(C.TRADE_USD, C.MAX_EXPOSURE_USD - st.exposure())
        if usd <= 0:
            return
        bid, ask, _ = ex.quote(b.symbol)
        if not C.DRY_RUN and ex.min_usd(b.symbol, ask) > usd:
            REJECTIONS["below Robinhood's minimum order size"] += 1
            continue
        again = S.evaluate_buy(b.symbol, bid, ask, hist, now_ts, record=False)
        if not again.ok:
            continue
        fill = ex.buy(b.symbol, usd, ask)
        if fill["qty"] <= 0:
            log.info("%s buy did not fill", b.symbol)
            continue
        cs, cn = coin_news.get(b.symbol, (0.0, 0))
        feats = {"dip_pct": again.dip_pct, "avg_mid": again.avg_mid, "mid": again.mid, "ask": ask, "bid": bid,
                 "spread_pct": again.spread_pct, "change_1m": again.change_1m, "change_1h": again.change_1h,
                 "coin_news": cs, "coin_items": cn, "macro_news": macro_s, "macro_items": macro_n,
                 "momentum_z": hist.momentum_z(b.symbol, now_ts),
                 "vol_1m_pct": hist.vol_1m_pct(b.symbol, now_ts),
                 "time_label": S.time_factor(now_ts)[1], "time_factor": S.time_factor(now_ts)[0],
                 "hour_et": now.hour, "weekday": now.strftime("%a"), "build": C.BUILD_TAG}
        st.open(b.symbol, fill, now, feats)
        act.info("%s BUY %s %.6g @ $%.4g ($%.2f incl. fees) | %.2f%% below its recent average | 1h %+.2f%% | "
                 "news coin %+.2f macro %+.2f",
                 "DRY RUN -" if C.DRY_RUN else "LIVE -", b.symbol, fill["qty"], fill["price"], fill["cost"],
                 again.dip_pct, again.change_1h or 0.0, cs, macro_s)
        return


def _status(st, now, macro_s, macro_n):
    tf, tlabel = S.time_factor(now.timestamp())
    lines = [f"STATUS {now:%Y-%m-%d %H:%M %Z} | {'DRY RUN' if C.DRY_RUN else 'LIVE'} | open ${st.exposure():.2f} "
             f"of ${C.MAX_EXPOSURE_USD:.0f} | positions {len(st.positions)} | realised today ${st.realized_today:+.2f}",
             f"  time: {tlabel} (factor {tf:g}) | macro news {macro_s:+.2f} from {macro_n} items"]
    lines.append(f"  quotes: {len(C.SYMBOLS) - len(QUOTE_FAILS)} of {len(C.SYMBOLS)} coins OK this loop"
                 + (f" | failing: {', '.join(sorted(QUOTE_FAILS))}" if QUOTE_FAILS else ""))
    QUOTE_FAILS.clear()
    if REJECTIONS:
        lines.append("  why no buys since last status: " + ", ".join(f"{k} x{v}" for k, v in REJECTIONS.most_common(4)))
    if CLOSEST["symbol"]:
        lines.append(f"  closest dip: {CLOSEST['symbol']} {CLOSEST['dip']:+.2f}% (need {C.DIP_PCT:.2f}%)")
    REJECTIONS.clear()
    CLOSEST.update(symbol=None, dip=None)
    for sym, p in st.positions.items():
        lines.append(f"  {sym} {p['qty']:.6g} @ ${p['entry_price']:,.4g} opened {p['opened_ts']}")
    return "\n".join(lines)


def main():
    setup_logging()
    run_id = datetime.now(C.TZ).strftime("%Y-%m-%d_%H%M%S")
    ex = Exchange()
    try:
        tradable = ex.load_pairs()
    except Exception as e:
        sys.exit(f"Could not reach the Robinhood crypto API: {e}\n"
                 "Check RH_CRYPTO_API_KEY and RH_CRYPTO_PRIVATE_KEY in .env and that the key has trading permission.")
    if not C.DRY_RUN and not C.RH_API_KEY:
        sys.exit("Live trading needs RH_CRYPTO_API_KEY and RH_CRYPTO_PRIVATE_KEY in .env")
    st = State(run_id)
    if C.DRY_RUN:
        st.positions.clear()
        st.save()
    hist = S.PriceHistory()
    news = N.NewsMonitor()
    mlog = M.MetricsLog(run_id)
    act.info("Run %s started in %s mode on Robinhood. %d of %d coins are API-tradable. Status in %s/bot.log. "
             "Metrics appended to %s.", run_id, "DRY RUN" if C.DRY_RUN else "*** LIVE ***",
             len([s for s in C.SYMBOLS if s in tradable]), len(C.SYMBOLS), C.LOG_DIR, C.METRICS_FILE)
    email_at, retry_at, status_at, errors = None, 0.0, 0.0, 0
    try:
        while True:
            try:
                now = datetime.now(C.TZ)
                run_once(ex, st, hist, now, news, mlog)
                errors = 0
                if time.monotonic() - status_at >= C.STATUS_EVERY_SECS:
                    status_at = time.monotonic()
                    macro_s, macro_n = news.macro()
                    log.info("\n" + _status(st, now, macro_s, macro_n))
                due = email_at is None or time.monotonic() - email_at >= C.EMAIL_EVERY_HOURS * 3600
                if notifier.enabled() and due and time.monotonic() >= retry_at:
                    body = _status(st, now, *news.macro()) + "\n\n" + "=" * 50 + "\n" + \
                        journal_report.build_report(run=run_id) + "\n" + "=" * 50
                    try:
                        notifier.send(f"Robinhood bot {run_id} {'started' if email_at is None else 'status'}: "
                                      f"{'DRY RUN' if C.DRY_RUN else 'LIVE'}", body)
                        email_at = time.monotonic()
                    except Exception as e:
                        retry_at = time.monotonic() + 600
                        log.error("status email failed (retry in 10 min): %r", e)
            except Exception as e:
                errors += 1
                log.error("loop failed (%d in a row): %r", errors, e, exc_info=True)
            time.sleep(C.LOOP_SECS * (1 + min(errors, 10)))
    except KeyboardInterrupt:
        act.info("stopped by user")
    finally:
        mlog.close()


if __name__ == "__main__":
    main()
