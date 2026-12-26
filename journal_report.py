"""Analysis of the Robinhood trade journal, plus how the market moved during the run (metrics_log.csv).

build_report(run=None, all_runs=False) -> text. Used by analyze.py and by the status email."""
import csv
import json
import math
import os
import re
import sqlite3
import statistics
from collections import defaultdict

import config as C

ORDER_HOLD = ["under 5 min", "5-30 min", "30-120 min", "2-6 hours", "6-12 hours"]


# ---------- loading ----------------------------------------------------------------------------
def _connect():
    con = sqlite3.connect(C.DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def _run_ids(con):
    try:
        return [r[0] for r in con.execute("SELECT DISTINCT run_id FROM trades ORDER BY run_id")]
    except sqlite3.OperationalError:
        return []


def _load(con, run, all_runs):
    if all_runs:
        return con.execute("SELECT * FROM trades ORDER BY opened_ts").fetchall()
    return con.execute("SELECT * FROM trades WHERE run_id = ? ORDER BY opened_ts", (run,)).fetchall()


def _feat(r):
    try:
        return json.loads(r["features"] or "{}")
    except ValueError:
        return {}


def _num(x):
    try:
        v = float(x)
        return None if math.isnan(v) else v
    except (TypeError, ValueError):
        return None


def _closed(rows):
    return [r for r in rows if r["status"] == "closed" and r["pnl_usd"] is not None]


# ---------- statistics --------------------------------------------------------------------------
def _stats(rows):
    closed = _closed(rows)
    if not closed:
        return None
    pnls = [r["pnl_usd"] for r in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    cum = peak = dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    gw, gl = sum(wins), -sum(losses)
    return {"n": len(closed), "wins": len(wins), "win_rate": len(wins) / len(closed), "total": sum(pnls),
            "avg": sum(pnls) / len(pnls), "avg_win": sum(wins) / len(wins) if wins else None,
            "avg_loss": sum(losses) / len(losses) if losses else None, "worst": min(pnls), "best": max(pnls),
            "dd": dd, "pf": gw / gl if gl else None}


def _line(label, rows, width=26):
    s = _stats(rows)
    if s is None:
        return f"  {label:<{width}} n=0"
    return (f"  {label:<{width}} n={s['n']:<4} win {s['win_rate']:>6.1%}  avg ${s['avg']:+.3f}  "
            f"total ${s['total']:+.2f}")


def _table(title, rows, key, order=None):
    groups = defaultdict(list)
    for r in _closed(rows):
        groups[key(r)].append(r)
    if not groups:
        return []
    keys = [k for k in (order or sorted(groups, key=str)) if k in groups]
    keys += [k for k in sorted(groups, key=str) if k not in keys]
    return [title] + [_line(str(k), groups[k]) for k in keys] + [""]


# ---------- buckets -----------------------------------------------------------------------------
def exit_kind(r):
    reason = (r["exit_reason"] or "").lower()
    if reason.startswith("stop"):
        return "stop (time-decay limit)"
    if reason.startswith("target"):
        return "target"
    if "12-hour" in reason:
        return "12-hour limit"
    if reason.startswith("closed outside"):
        return "closed outside bot"
    if reason.startswith("settled"):
        return "settled"
    return reason.split(":")[0] or "other"


def hold_bucket(r):
    m = r["hold_min"] or 0
    return "under 5 min" if m < 5 else "5-30 min" if m < 30 else "30-120 min" if m < 120 else \
        "2-6 hours" if m < 360 else "6-12 hours"


def dip_bucket(r):
    d = _num(_feat(r).get("dip_pct"))
    if d is None:
        return "unknown"
    return "0.2-0.5%" if d < 0.5 else "0.5-1.0%" if d < 1.0 else "over 1.0%"


def change_1h_bucket(r):
    c = _num(_feat(r).get("change_1h"))
    if c is None:
        return "unknown"
    return "down over 2%" if c < -2 else "down 0-2%" if c < 0 else "up 0-2%" if c < 2 else "up over 2%"


def momentum_bucket(r):
    m = _num(_feat(r).get("momentum_z"))
    if m is None:
        return "unknown"
    return "falling (z < -0.5)" if m < -0.5 else "flat" if m <= 0.5 else "rising (z > 0.5)"


def sentiment_bucket(v):
    if v is None:
        return "unknown"
    return "negative (< -0.1)" if v < -0.1 else "neutral" if v <= 0.1 else "positive (> 0.1)"


def spread_bucket(r):
    s = _num(_feat(r).get("spread_pct"))
    if s is None:
        return "unknown"
    return "under 0.3%" if s < 0.3 else "0.3-0.6%" if s < 0.6 else "0.6-1.0%" if s < 1.0 else "over 1.0%"


def hour_bucket(r):
    try:
        h = int(_feat(r).get("hour_et"))
    except (TypeError, ValueError):
        return "unknown"
    return "00-09 ET" if h < 10 else "10-15 ET" if h < 16 else "16-23 ET"


def time_label(r):
    return _feat(r).get("time_label") or "unknown"


def volatility_bucket(r):
    v = _num(_feat(r).get("vol_1m_pct"))
    if v is None:
        return "unknown"
    return "low (under 0.2%/min)" if v < 0.2 else "medium (0.2-0.5%)" if v < 0.5 else "high (over 0.5%)"


def coin_items_bucket(r):
    n = _num(_feat(r).get("coin_items"))
    return "unknown" if n is None else "headlines found" if n > 0 else "no headlines"


def macro_items_bucket(r):
    n = _num(_feat(r).get("macro_items"))
    return "unknown" if n is None else "headlines found" if n > 0 else "no headlines"


# ---------- sections ----------------------------------------------------------------------------
def stop_diagnostics(rows):
    stops = [r for r in _closed(rows) if exit_kind(r).startswith("stop")]
    if not stops:
        return []
    realized = [r["pnl_pct"] for r in stops if r["pnl_pct"] is not None]
    lat = [r["exit_latency_sec"] for r in stops if r["exit_latency_sec"] is not None]
    missed = [r["missed_loops"] or 0 for r in stops]
    worst = [r["min_net_pct"] for r in stops if r["min_net_pct"] is not None]
    in_profit = [r for r in stops if (r["max_net_pct"] or -99) >= 0]
    out = ["STOP-LOSS DIAGNOSIS"]
    out.append(f"  stops: {len(stops)} | realised average {statistics.mean(realized):+.2f}% | "
               f"total ${sum(r['pnl_usd'] for r in stops):+.2f}")
    if worst:
        out.append(f"  worst net gain while held (average): {statistics.mean(worst):+.2f}%")
    if lat:
        out.append(f"  delay from stop level to sale: median {statistics.median(lat):.0f} s, longest {max(lat):.0f} s")
    out.append(f"  loops with no price while held (average): {statistics.mean(missed):.1f}")
    out.append(f"  stops that were in profit at some point first: {len(in_profit)} of {len(stops)}")
    out.append("")
    return out


def stops_by_hold(rows):
    stops = [r for r in _closed(rows) if exit_kind(r).startswith("stop")]
    if not stops:
        return []
    return _table("STOPS BY HOW LONG THE POSITION WAS HELD", stops, hold_bucket, ORDER_HOLD)


def spread_cost_section(rows):
    closed = _closed(rows)
    spreads = [_num(_feat(r).get("spread_pct")) for r in closed]
    spreads = [s for s in spreads if s is not None]
    if not spreads:
        return []
    dollars = []
    for r in closed:
        s = _num(_feat(r).get("spread_pct"))
        if s is not None and r["cost"]:
            dollars.append(s / 100 * r["cost"])
    out = ["SPREAD COST (paid when buying at the ask and selling at the bid)",
           f"  average spread at entry: {statistics.mean(spreads):.2f}%  (median {statistics.median(spreads):.2f}%)"]
    if dollars:
        out.append(f"  average spread cost per trade: ${statistics.mean(dollars):.3f}")
    s = _stats(rows)
    if s and s["avg_win"] and dollars:
        out.append(f"  compared with the average win of ${s['avg_win']:.3f}: spread is "
                   f"{'larger' if statistics.mean(dollars) >= s['avg_win'] else 'smaller'} than the average win")
    out.append("")
    return out


def news_health(rows):
    closed = _closed(rows)
    if not closed:
        return []
    coin_yes = sum(1 for r in closed if (_num(_feat(r).get("coin_items")) or 0) > 0)
    macro_yes = sum(1 for r in closed if (_num(_feat(r).get("macro_items")) or 0) > 0)
    n = len(closed)
    out = ["NEWS DATA HEALTH (how many entries had any headlines scored)",
           f"  coin headlines found for {coin_yes} of {n} entries ({coin_yes / n:.0%})",
           f"  macro headlines found for {macro_yes} of {n} entries ({macro_yes / n:.0%})", ""]
    return out


def activity(rows):
    if not rows:
        return []
    days = defaultdict(int)
    for r in rows:
        days[(r["opened_ts"] or "")[:10]] += 1
    still_open = sum(1 for r in rows if r["status"] != "closed")
    return ["ACTIVITY",
            f"  trades opened: {len(rows)} across {len(days)} day(s); open at the end: {still_open}",
            f"  opened per day: " + ", ".join(f"{d} {n}" for d, n in sorted(days.items())), ""]


def _market_moves(run_ids):
    path = C.METRICS_FILE
    if not os.path.exists(path):
        return None, None
    first, last, first_ts, last_ts, macro = {}, {}, {}, {}, []
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("run_id") not in run_ids:
                continue
            sym, p, ts = row["symbol"], _num(row.get("price")), row["ts"]
            if p is None:
                continue
            if sym not in first_ts or ts < first_ts[sym]:
                first[sym], first_ts[sym] = p, ts
            if sym not in last_ts or ts > last_ts[sym]:
                last[sym], last_ts[sym] = p, ts
            m = _num(row.get("macro_news"))
            if m is not None:
                macro.append(m)
    moves = {s: (last[s] / first[s] - 1) * 100 for s in first if first[s]}
    return moves, (statistics.mean(macro) if macro else None)


def market_vs_strategy(rows, run_ids):
    moves, macro = _market_moves(run_ids)
    if not moves:
        return ["MARKET VS STRATEGY", "  no metrics rows for these runs yet", ""]
    avg = statistics.mean(moves.values())
    down = sum(1 for v in moves.values() if v < 0)
    closed = _closed(rows)
    deployed = sum(r["cost"] or 0 for r in closed)
    pnl = sum(r["pnl_usd"] for r in closed)
    out = ["MARKET VS STRATEGY (same period)",
           f"  equal-weight market move across {len(moves)} coins: {avg:+.2f}% ({down} went down)",
           f"  strategy net P&L: ${pnl:+.2f} on ${deployed:.2f} deployed ({pnl / deployed * 100 if deployed else 0:+.2f}%)"]
    if macro is not None:
        out.append(f"  average macro news score during the run: {macro:+.2f}")
    out += ["  per coin:"] + [f"    {s:<10} {moves[s]:+7.2f}%" for s in sorted(moves, key=lambda k: moves[k])]
    out.append("")
    return out


def hints(rows, s, run_ids):
    out = []
    closed = _closed(rows)
    if not closed or not s:
        return out
    t12 = [r for r in closed if exit_kind(r) == "12-hour limit"]
    if t12 and len(t12) / len(closed) >= 0.2:
        out.append(f"{len(t12)} of {len(closed)} trades were held to the 12-hour limit "
                   f"(total ${sum(r['pnl_usd'] for r in t12):+.2f}). Positions are drifting. The time-decay stop "
                   "is meant to cut these earlier. Check the stop table in config.py if they still happen.")
    if s["avg_win"] and s["avg_loss"]:
        be = -s["avg_loss"] / (s["avg_win"] - s["avg_loss"])          # a fraction, 0..1
        if s["win_rate"] < be:
            out.append(f"Win rate {s['win_rate']:.0%} is below the break-even of {be:.0%} from the average win and loss.")
    dollars = []
    for r in closed:
        sp = _num(_feat(r).get("spread_pct"))
        if sp is not None and r["cost"]:
            dollars.append(sp / 100 * r["cost"])
    if dollars and s["avg_win"] and statistics.mean(dollars) >= s["avg_win"]:
        out.append("The spread paid per trade is at least as large as the average win. Small targets cannot pay for it. "
                   "Prefer coins with tighter spreads, or set targets above the spread.")
    for label, col in (("time of day", hour_bucket), ("time-of-day label", time_label)):
        g = defaultdict(list)
        for r in closed:
            g[col(r)].append(r)
        for k, v in g.items():
            if len(v) >= 8 and sum(x["pnl_usd"] > 0 for x in v) / len(v) < 0.25:
                out.append(f"{label} '{k}' won only {sum(x['pnl_usd'] > 0 for x in v)} of {len(v)} trades. "
                           "Small sample, but consider skipping entries in this window once the next report confirms it.")
    news_none = sum(1 for r in closed if (_num(_feat(r).get("coin_items")) or 0) == 0)
    if news_none / len(closed) > 0.5:
        out.append(f"No coin headlines were found for {news_none} of {len(closed)} entries. The news adjustment did "
                   "nothing for most trades. Check bot.log for 'news feed failed' and 'no news feed responded'.")
    moves, _ = _market_moves(run_ids)
    if moves and statistics.mean(moves.values()) > 0 and s["total"] < 0:
        out.append(f"The market rose {statistics.mean(moves.values()):+.1f}% on average over the run, but the strategy "
                   "lost money. Simply holding would have done better in this period.")
    return out


# ---------- report ----------------------------------------------------------------------------------
def _latest_run_in_metrics():
    """The newest run_id in the metrics log, which is written from the moment the bot starts (even before any trade)."""
    if not os.path.exists(C.METRICS_FILE):
        return None
    latest = None
    with open(C.METRICS_FILE, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rid = row.get("run_id")
            if rid and (latest is None or rid > latest):
                latest = rid
    return latest



def newest_run_status(run_id):
    """Why the bot did not buy during this run, read from the status lines in bot.log (which only exist for runs
    since the status line was added)."""
    path = os.path.join(C.LOG_DIR, "bot.log")
    if not os.path.exists(path):
        return [f"NEWEST RUN {run_id}: no bot.log found in {C.LOG_DIR}", ""]
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    start = next((i for i, l in enumerate(lines) if f"Run {run_id} started" in l), None)
    if start is None:
        return [f"NEWEST RUN {run_id}: its start line is not in bot.log (log may have been rotated)", ""]
    reasons, closest, statuses, quote_lines, buys, sells = {}, None, 0, [], 0, 0
    for l in lines[start:]:
        if "| BUY " in l or " BUY " in l and "DRY RUN" in l or "LIVE - BUY" in l:
            buys += 1
        if " SELL " in l:
            sells += 1
        m = re.search(r"STATUS .*", l)
        if m:
            statuses += 1
        m = re.search(r"why no buys since last status: (.*)", l)
        if m:
            for item in m.group(1).split(", "):
                mm = re.match(r"(.+?) x(\d+)$", item.strip())
                if mm:
                    reasons[mm.group(1)] = reasons.get(mm.group(1), 0) + int(mm.group(2))
        m = re.search(r"closest dip: (\S+) ([+-][\d.]+)%", l)
        if m:
            closest = (m.group(1), m.group(2))
        m = re.search(r"quotes: (\d+) of (\d+) coins OK", l)
        if m:
            quote_lines.append((int(m.group(1)), int(m.group(2))))
    out = [f"NEWEST RUN {run_id} (no closed trades in the journal yet)",
           f"  status lines so far: {statuses} | buys: {buys} | sells: {sells}"]
    if quote_lines:
        ok = [a for a, _ in quote_lines]
        out.append(f"  coins with a price per loop: average {sum(ok) / len(ok):.1f} of {quote_lines[-1][1]}")
    if reasons:
        out.append("  why no buys (counted over the run):")
        for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])[:8]:
            out.append(f"    {v:>6}  {k}")
    else:
        out.append("  no 'why no buys' lines found: either nothing was rejected or the status lines are missing")
    if closest:
        out.append(f"  closest dip seen last: {closest[0]} {closest[1]}% (buy needs {C.DIP_PCT}%)")
    out.append("")
    return out

def build_report(run=None, all_runs=False) -> str:
    try:
        con = _connect()
        ids = _run_ids(con)
    except sqlite3.OperationalError:
        return "No trades recorded yet."
    if not ids:
        return "No trades recorded yet."
    defaulted = run is None
    run = run or ids[-1]
    newest = _latest_run_in_metrics() if defaulted and not all_runs else None
    note = []
    if newest and newest > run:
        note = [f"NOTE: the most recent run is {newest}. It has no closed trades in the journal yet, so this report shows "
                f"the last run that traded ({run}). Use --run {newest} to see the newest run.", ""]
        note += newest_run_status(newest)
    rows = _load(con, run, all_runs)
    label = "all runs" if all_runs else f"run {run}"
    if not rows:
        return f"No trades for {label}. Runs in the database: {', '.join(ids[-10:])}"
    run_ids = set(ids) if all_runs else {run}

    closed = _closed(rows)
    out = note + [f"REPORT FOR {label}",
           f"Trades {len(rows)} | closed {len(closed)} | open {len(rows) - len(closed)}",
           f"Runs in database: {', '.join(ids[-10:])}", ""]
    s = _stats(rows)
    if s is None:
        return "\n".join(out + ["No closed trades yet."])
    out += ["OVERALL",
            f"  win {s['win_rate']:.1%} ({s['wins']} of {s['n']}) | net P&L ${s['total']:+.2f} after fees | "
            f"average ${s['avg']:+.3f} per trade",
            f"  average win ${s['avg_win'] or 0:+.3f} | average loss ${s['avg_loss'] or 0:+.3f} | "
            f"best ${s['best']:+.2f} | worst ${s['worst']:+.2f}",
            f"  profit factor {s['pf']:.2f}" if s["pf"] is not None else "  profit factor n/a (no losses)",
            f"  max drawdown ${s['dd']:.2f}"]
    if s["avg_win"] and s["avg_loss"]:
        be = -s["avg_loss"] / (s["avg_win"] - s["avg_loss"]) * 100
        out.append(f"  break-even win rate at these average win and loss: {be:.0f}%")
    out.append("")
    h = hints(rows, s, run_ids)
    if h:
        out.append("WHAT THIS SUGGESTS")
        out += [f"  - {x}" for x in h]
        out.append("")
    out += activity(rows)
    out += market_vs_strategy(rows, run_ids)
    out += spread_cost_section(rows)
    out += news_health(rows)
    out += stop_diagnostics(rows)
    out += stops_by_hold(rows)
    out += _table("BY EXIT KIND", rows, exit_kind)
    out += _table("BY HOLD TIME", rows, hold_bucket, ORDER_HOLD)
    out += _table("BY COIN", rows, lambda r: r["symbol"])
    out += ["ENTRY CONDITIONS (what was true when we bought)"]
    out += _table("  dip below the 5-minute average", rows, dip_bucket, ["0.2-0.5%", "0.5-1.0%", "over 1.0%", "unknown"])
    out += _table("  1-hour change at entry", rows, change_1h_bucket,
                  ["down over 2%", "down 0-2%", "up 0-2%", "up over 2%", "unknown"])
    out += _table("  momentum at entry", rows, momentum_bucket, ["falling (z < -0.5)", "flat", "rising (z > 0.5)", "unknown"])
    out += _table("  spread at entry", rows, spread_bucket,
                  ["under 0.3%", "0.3-0.6%", "0.6-1.0%", "over 1.0%", "unknown"])
    out += _table("  volatility at entry", rows, volatility_bucket,
                  ["low (under 0.2%/min)", "medium (0.2-0.5%)", "high (over 0.5%)", "unknown"])
    out += _table("  coin headlines at entry", rows, coin_items_bucket, ["headlines found", "no headlines", "unknown"])
    out += _table("  coin news tone at entry", rows, lambda r: sentiment_bucket(_num(_feat(r).get("coin_news"))))
    out += _table("  macro headlines at entry", rows, macro_items_bucket, ["headlines found", "no headlines", "unknown"])
    out += _table("  macro news tone at entry", rows, lambda r: sentiment_bucket(_num(_feat(r).get("macro_news"))))
    out += _table("  time of day at entry (ET)", rows, hour_bucket, ["00-09 ET", "10-15 ET", "16-23 ET", "unknown"])
    out += _table("  time-of-day label at entry", rows, time_label)
    out += _table("BY DAY (ET, date of entry)", rows, lambda r: (r["opened_ts"] or "")[:10])
    out += _table("BY BUILD (which version of the rules made the trade)", rows,
                  lambda r: _feat(r).get("build") or "before build tags")
    out += news_feed_status()
    out += calibration(rows)
    return "\n".join(out)


def news_feed_status():
    try:
        with open(C.NEWS_HEALTH_FILE) as f:
            h = json.load(f)
    except (OSError, ValueError):
        return ["NEWS FEEDS", "  no news_health.json yet: the bot has not refreshed the feeds in this folder", ""]
    return ["NEWS FEEDS (last refresh)",
            f"  {h.get('feeds_ok', 0)} of {h.get('feeds_total', 0)} feeds responded, {h.get('items', 0)} items, at {h.get('at')}",
            "  run check_news.py for a per-feed breakdown", ""]


def calibration(rows):
    """Whether the bigger tilts actually come with better results (only where the tilt was recorded)."""
    closed = _closed(rows)
    out = []
    for key, label in (("momentum_z", "momentum"), ("coin_news", "coin news")):
        pairs = [(_num(_feat(r).get(key)), r["pnl_usd"] > 0) for r in closed]
        pairs = [(v, w) for v, w in pairs if v is not None]
        if len(pairs) < 6:
            continue
        if len({v for v, _ in pairs}) < 3:
            out.append(f"  {label}: no variation in this run (every trade had the same value), so nothing to compare")
            continue
        pairs.sort(key=lambda t: t[0])
        half = len(pairs) // 2
        lo, hi = pairs[:half], pairs[half:]
        out.append(f"  {label}: lower half win {sum(w for _, w in lo) / len(lo):.0%}, "
                   f"upper half win {sum(w for _, w in hi) / len(hi):.0%} (n={len(lo)} each)")
    return (["CALIBRATION (does a higher score come with better results?)"] + out + [""]) if out else []
