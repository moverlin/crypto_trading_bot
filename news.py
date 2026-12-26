"""News and macro sentiment from RSS feeds, scored with a word list. Two scores:
  coin  : headlines that mention a specific coin (COIN_KEYWORDS)
  macro : headlines about US/world events (MACRO_KEYWORDS): Fed, inflation, jobs, tariffs, regulation, etc.
Research feeds (EXTRA_FEEDS) count more. Honest limit: a word list reads headlines roughly, and many report
moves that have already happened. The score is a modest adjustment, not a forecast."""
import logging
import math
import re
import time
import xml.etree.ElementTree as ET
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

import config as C

log = logging.getLogger("rh.news")

POSITIVE = {
    "surge": 1, "surges": 1, "surged": 1, "soar": 1, "soars": 1, "soared": 1, "rally": 1, "rallies": 1, "rallied": 1,
    "jump": 0.7, "jumps": 0.7, "jumped": 0.7, "gain": 0.6, "gains": 0.6, "gained": 0.6, "rise": 0.6, "rises": 0.6,
    "rose": 0.6, "climb": 0.6, "climbs": 0.6, "record": 0.7, "bullish": 1, "breakout": 0.8, "inflow": 0.7,
    "inflows": 0.7, "approval": 0.6, "approves": 0.6, "approved": 0.6, "adoption": 0.6, "accumulate": 0.6,
    "recover": 0.6, "recovers": 0.6, "recovery": 0.6, "rebound": 0.7, "rebounds": 0.7, "boost": 0.5,
    "optimism": 0.6, "optimistic": 0.6, "upgrade": 0.5, "buy": 0.3, "bulls": 0.6, "cut": 0.4, "cools": 0.5,
    "strong": 0.4, "growth": 0.4, "stimulus": 0.4, "dovish": 0.6,
}
NEGATIVE = {
    "plunge": 1, "plunges": 1, "plunged": 1, "crash": 1, "crashes": 1, "crashed": 1, "drop": 0.7, "drops": 0.7,
    "dropped": 0.7, "fall": 0.6, "falls": 0.6, "fell": 0.6, "slump": 0.8, "slumps": 0.8, "tumble": 0.8,
    "tumbles": 0.8, "selloff": 0.9, "sell-off": 0.9, "liquidation": 0.7, "liquidations": 0.7, "bearish": 1,
    "hack": 0.9, "hacked": 0.9, "ban": 0.7, "bans": 0.7, "crackdown": 0.8, "lawsuit": 0.6, "fraud": 0.9,
    "outflow": 0.7, "outflows": 0.7, "fear": 0.6, "warns": 0.5, "warning": 0.5, "collapse": 1, "dump": 0.8,
    "decline": 0.6, "declines": 0.6, "slide": 0.6, "slides": 0.6, "losses": 0.5, "bankruptcy": 0.9,
    "probe": 0.5, "rejects": 0.6, "rejected": 0.6, "delay": 0.4, "bears": 0.6, "weak": 0.4, "panic": 0.8,
    "hike": 0.6, "hikes": 0.6, "hawkish": 0.6, "recession": 0.9, "tariff": 0.6, "tariffs": 0.6, "sanction": 0.6,
    "sanctions": 0.6, "war": 0.7, "inflation": 0.5, "unemployment": 0.6, "default": 0.8,
}
NEGATORS = {"not", "no", "never", "fails", "fail", "denies", "without", "unlikely", "avoids"}
_COIN_TERMS = sorted({k for ks in C.COIN_KEYWORDS.values() for k in ks} | {"crypto", "altcoin", "altcoins"},
                     key=len, reverse=True)
COIN_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in _COIN_TERMS) + r")\b", re.I)
MACRO_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in C.MACRO_KEYWORDS) + r")\b", re.I)


def score_text(text: str) -> float:
    t = text.lower()
    tokens = re.findall(r"[a-z][a-z\-']*", t)
    total = 0.0
    for i, tok in enumerate(tokens):
        w = POSITIVE.get(tok, 0.0) - NEGATIVE.get(tok, 0.0)
        if w and any(p in NEGATORS for p in tokens[max(0, i - 2):i]):
            w = -w * 0.8
        total += w
    return math.tanh(0.7 * total)


def _clean(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()[:600]


def parse_rss(xml_bytes: bytes, weight: float = 1.0):
    out = []
    for item in ET.fromstring(xml_bytes).iter("item"):
        title = (item.findtext("title") or "").strip()
        summary = _clean(item.findtext("description"))
        pub = item.findtext("pubDate")
        if not title or not pub:
            continue
        text = f"{title} {summary}"
        if not (COIN_RE.search(text) or MACRO_RE.search(text)):
            continue
        try:
            ts = parsedate_to_datetime(pub)
        except (TypeError, ValueError):
            continue
        out.append({"text": text, "title": title, "weight": weight,
                    "ts": ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)})
    return out


def _weighted(items, now: datetime):
    """Recency-weighted average of item scores, shrunk toward 0 when there are few items."""
    num = den = 0.0
    n = 0
    for it in items:
        age_h = (now - it["ts"]).total_seconds() / 3600
        if age_h > C.NEWS_MAX_AGE_HOURS or age_h < -0.5:
            continue
        w = it["weight"] * 0.5 ** (max(age_h, 0) / C.NEWS_HALF_LIFE_HOURS)
        num += w * score_text(it["text"])
        den += w
        n += 1
    if n == 0 or den == 0:
        return 0.0, 0
    return max(-1.0, min(1.0, (num / den) * min(1.0, n / C.NEWS_MIN_ITEMS))), n


def _feed_weight(url):
    return C.EXTRA_FEED_WEIGHT if url in C.EXTRA_FEEDS else 1.0


class NewsMonitor:
    """Refreshes the feeds every NEWS_REFRESH_SECS and keeps the last good items when a refresh fails."""

    def __init__(self):
        self._at = -1e9
        self._items = []
        self._failing = set()            # feeds that failed last time (warned once, then quiet)
        self._resume_at = {}             # feed url -> monotonic time before which we don't ask it again
        self._last_ok = time.monotonic()
        self._warned_down = False
        self.health = {"feeds_ok": 0, "feeds_total": 0, "items": 0, "at": None}

    def _refresh_if_due(self):
        if time.monotonic() - self._at < C.NEWS_REFRESH_SECS:
            return
        self._at = time.monotonic()
        fresh, seen, ok = [], set(), 0
        feeds = list(C.SENTIMENT_FEEDS) + list(C.EXTRA_FEEDS)
        for url in feeds:
            if time.monotonic() < self._resume_at.get(url, 0):
                continue                 # backing off from an earlier error (see below)
            try:
                r = requests.get(url, timeout=C.NEWS_TIMEOUT, headers={"User-Agent": "Mozilla/5.0 rh-bot"})
                r.raise_for_status()
                items = parse_rss(r.content, _feed_weight(url))
                ok += 1
                if url in self._failing:
                    self._failing.discard(url)
                    log.info("news feed back: %s", url)
                for it in items:
                    if it["title"].lower() not in seen:
                        seen.add(it["title"].lower())
                        fresh.append(it)
            except Exception as e:
                # Too many requests: stay away for an hour. Any other error: wait 15 minutes before asking again.
                status = getattr(getattr(e, "response", None), "status_code", None)
                wait = 3600 if status == 429 else 900
                self._resume_at[url] = time.monotonic() + wait
                self._failing.add(url)
                log.info("news feed failed: %s (%s). Retry in %d min.", url, str(e)[:120], wait // 60)
        if fresh:
            self._items = fresh
        self.health = {"feeds_ok": ok, "feeds_total": len(feeds), "items": len(fresh),
                       "at": datetime.now(C.TZ).isoformat(timespec="seconds")}
        log.info("news refreshed: %d of %d feeds ok, %d items", ok, len(feeds), len(fresh))
        if ok:
            self._last_ok, self._warned_down = time.monotonic(), False
        elif not self._warned_down and time.monotonic() - self._last_ok > C.NEWS_QUIET_WARN_SECS:
            self._warned_down = True
            log.warning("no news feed has answered for 2 hours. Trading continues on prices alone; "
                        "run check_news.py to see why.")
        try:
            import json
            with open(C.NEWS_HEALTH_FILE, "w") as f:
                json.dump(self.health, f)
        except OSError:
            pass
        if ok == 0:
            log.info("no news feed responded this time: news adjustments are neutral until one does")

    def coin(self, symbol: str):
        """(score, items) for headlines that mention this coin."""
        self._refresh_if_due()
        pat = re.compile(r"\b(" + "|".join(re.escape(k) for k in C.COIN_KEYWORDS.get(symbol, [])) + r")\b", re.I)
        return _weighted([i for i in self._items if pat.search(i["text"])], datetime.now(timezone.utc))

    def macro(self):
        """(score, items) for headlines about US and world events."""
        self._refresh_if_due()
        return _weighted([i for i in self._items if MACRO_RE.search(i["text"])], datetime.now(timezone.utc))


class NullNews:
    """Used when news is turned off or in tests: every score is neutral."""

    def coin(self, symbol):
        return 0.0, 0

    def macro(self):
        return 0.0, 0
