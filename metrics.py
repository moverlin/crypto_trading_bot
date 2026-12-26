"""Continuous metrics log. One CSV file, appended to by every run, so patterns can be studied over weeks.
If the column layout ever changes, the old file is renamed (never overwritten) and a new one is started."""
import csv
import logging
import os
from datetime import datetime

import config as C

log = logging.getLogger("rh.metrics")

COLUMNS = [
    "ts", "run_id", "symbol", "price", "bid", "ask", "spread_pct", "avg_mid", "dip_pct", "change_1m", "change_1h",
    "vol_1m_pct", "momentum_z", "coin_news", "coin_items", "macro_news", "macro_items", "time_label",
    "time_factor", "news_factor", "tilt", "held", "position_net_pct", "target_pct", "buy_ok", "buy_reasons",
    "exposure_usd", "realised_today_usd", "halted",
]


class MetricsLog:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self._roll_if_layout_changed()
        new = not os.path.exists(C.METRICS_FILE) or os.path.getsize(C.METRICS_FILE) == 0
        self.f = open(C.METRICS_FILE, "a", newline="", encoding="utf-8")
        self.w = csv.DictWriter(self.f, fieldnames=COLUMNS, extrasaction="ignore")
        if new:
            self.w.writeheader()
            self.f.flush()

    @staticmethod
    def _roll_if_layout_changed():
        if not os.path.exists(C.METRICS_FILE):
            return
        with open(C.METRICS_FILE, encoding="utf-8") as f:
            header = next(csv.reader(f), [])
        if header and header != COLUMNS:
            old = f"{os.path.splitext(C.METRICS_FILE)[0]}_old_{datetime.now(C.TZ):%Y%m%d_%H%M%S}.csv"
            os.rename(C.METRICS_FILE, old)
            log.info("metrics layout changed: old file kept as %s", old)

    def write(self, row: dict):
        row = dict(row, run_id=self.run_id)
        clean = {k: (round(v, 6) if isinstance(v, float) else v) for k, v in row.items()}
        self.w.writerow(clean)
        self.f.flush()

    def close(self):
        self.f.close()
