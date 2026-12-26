"""Open positions, daily loss, cooldowns and the trade journal (SQLite). Survives restarts."""
import json
import os
import sqlite3
import uuid
from datetime import datetime

import config as C

TABLE_COLS = ["trade_id", "run_id", "symbol", "status", "opened_ts", "closed_ts", "qty", "entry_price", "cost",
              "exit_price", "proceeds", "exit_reason", "hold_min", "pnl_usd", "pnl_pct", "features", "mode",
              "max_net_pct", "min_net_pct", "min_net_ts", "stop_first_ts", "exit_latency_sec", "missed_loops",
              "exit_bid"]


class State:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.positions = {}
        self.cooldown_until = {}
        self.day, self.realized_today = None, 0.0
        self._load()
        self.db = sqlite3.connect(C.DB_PATH)
        self.db.row_factory = sqlite3.Row
        self.db.execute(f"CREATE TABLE IF NOT EXISTS trades ({', '.join(TABLE_COLS)})")
        have = {row[1] for row in self.db.execute("PRAGMA table_info(trades)")}
        for c in TABLE_COLS:                 # add columns that older databases don't have yet
            if c not in have:
                self.db.execute(f"ALTER TABLE trades ADD COLUMN {c}")
        self.db.commit()

    def _load(self):
        try:
            with open(C.STATE_PATH) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        self.positions, self.cooldown_until = d.get("positions", {}), d.get("cooldown_until", {})
        self.day, self.realized_today = d.get("day"), d.get("realized_today", 0.0)

    def save(self):
        tmp = C.STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"positions": self.positions, "cooldown_until": self.cooldown_until, "day": self.day,
                       "realized_today": self.realized_today}, f)
        os.replace(tmp, C.STATE_PATH)

    def roll_day(self, now: datetime):
        today = now.date().isoformat()
        if self.day != today:
            self.day, self.realized_today = today, 0.0
            self.save()

    def exposure(self) -> float:
        return sum(p["cost"] for p in self.positions.values())

    def open(self, symbol, fill, now: datetime, features) -> str:
        tid = uuid.uuid4().hex[:12]
        self.positions[symbol] = {"trade_id": tid, "qty": fill["qty"], "entry_price": fill["price"],
                                  "cost": fill["cost"], "opened_epoch": now.timestamp(),
                                  "opened_ts": now.isoformat(timespec="seconds")}
        self.db.execute("INSERT INTO trades (trade_id, run_id, symbol, status, opened_ts, qty, entry_price, cost, "
                        "features, mode) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (tid, self.run_id, symbol, "open", now.isoformat(timespec="seconds"), fill["qty"],
                         fill["price"], fill["cost"], json.dumps(features), "dry_run" if C.DRY_RUN else "live"))
        self.db.commit()
        self.save()
        return tid

    def close(self, symbol, fill, reason: str, now: datetime):
        p = self.positions.pop(symbol)
        pnl = fill["proceeds"] - p["cost"]
        pct = pnl / p["cost"] * 100 if p["cost"] else 0.0
        hold = (now.timestamp() - p["opened_epoch"]) / 60
        latency = (now.timestamp() - p["stop_first_epoch"]) if p.get("stop_first_epoch") else None
        self.realized_today += pnl
        self.cooldown_until[symbol] = now.timestamp() + C.COOLDOWN_MIN * 60
        self.db.execute("UPDATE trades SET status='closed', closed_ts=?, exit_price=?, proceeds=?, exit_reason=?, "
                        "hold_min=?, pnl_usd=?, pnl_pct=?, max_net_pct=?, min_net_pct=?, min_net_ts=?, "
                        "stop_first_ts=?, exit_latency_sec=?, missed_loops=?, exit_bid=? WHERE trade_id=?",
                        (now.isoformat(timespec="seconds"), fill["price"], fill["proceeds"], reason, hold, pnl, pct,
                         p.get("max_net"), p.get("min_net"),
                         datetime.fromtimestamp(p["min_net_epoch"], C.TZ).isoformat(timespec="seconds") if p.get("min_net_epoch") else None,
                         datetime.fromtimestamp(p["stop_first_epoch"], C.TZ).isoformat(timespec="seconds") if p.get("stop_first_epoch") else None,
                         latency, p.get("missed_loops", 0), p.get("last_bid"), p["trade_id"]))
        self.db.commit()
        self.save()
        return p, pnl, pct, hold
