"""Robinhood Crypto Trading API: signed requests, pairs, quotes, holdings and orders.
Dry run never sends an order: it simulates fills at the current bid/ask with slippage.

Requests are signed with your Ed25519 private key over: api_key + timestamp + path + method + body."""
import base64
import json
import logging
import time
import uuid

import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import config as C

log = logging.getLogger("rh")


class RobinhoodError(RuntimeError):
    pass


def _find_rows(d):
    """Every dict in a response that looks like a quote row."""
    out = []
    if isinstance(d, list):
        for x in d:
            out += _find_rows(x)
    elif isinstance(d, dict):
        if "symbol" in d or any(k in d for k in ("price", "bid", "ask", "bid_inclusive_of_sell_spread")):
            out.append(d)
        for v in d.values():
            if isinstance(v, (list, dict)):
                out += _find_rows(v)
    return out


def _num(row, names):
    for n in names:
        v = row.get(n)
        if v not in (None, "", "0", 0):
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


def parse_quote(d, symbol):
    """(bid, ask) from a best-bid-ask response. Falls back to a single price if that's all that is given."""
    rows = _find_rows(d)
    row = next((r for r in rows if r.get("symbol") == symbol), None) or (rows[0] if rows else None)
    if row is None:
        raise RobinhoodError(f"no quote row in response: {str(d)[:300]}")
    bid = _num(row, ("bid_inclusive_of_sell_spread", "bid_price", "bid"))
    ask = _num(row, ("ask_inclusive_of_buy_spread", "ask_price", "ask"))
    if bid is None or ask is None:
        price = _num(row, ("price", "mid_price", "last_trade_price"))
        if price is None:
            raise RobinhoodError(f"no bid/ask/price fields in: {str(row)[:300]}")
        bid = ask = price
    if bid <= 0 or ask <= 0:
        raise RobinhoodError(f"zero price in: {str(row)[:300]}")
    return bid, ask


class Exchange:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.dry = C.DRY_RUN
        self._pairs = {}            # tradable symbol -> {min, inc}
        self.skipped = {}           # symbol -> reason it is not tradable through the API
        self._quote_cache = {}
        self._key = None
        if C.RH_PRIVATE_KEY:
            self._key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(C.RH_PRIVATE_KEY))

    # ---- signed requests ----------------------------------------------------------------------
    def _headers(self, method: str, path: str, body: str) -> dict:
        ts = str(int(time.time()))
        msg = f"{C.RH_API_KEY}{ts}{path}{method}{body}".encode()
        sig = base64.b64encode(self._key.sign(msg)).decode()
        return {"x-api-key": C.RH_API_KEY, "x-timestamp": ts, "x-signature": sig,
                "Content-Type": "application/json; charset=utf-8"}

    def _request(self, method: str, path: str, params=None, payload=None):
        if not C.RH_API_KEY or self._key is None:
            raise RobinhoodError("Missing RH_CRYPTO_API_KEY or RH_CRYPTO_PRIVATE_KEY in .env")
        body = json.dumps(payload, separators=(",", ":")) if payload is not None else ""
        full_path = path
        if params:
            full_path += "?" + "&".join(f"{k}={v}" for k, v in params.items())
        r = self.session.request(method, C.RH_BASE_URL + full_path, data=body or None,
                                 headers=self._headers(method, full_path, body), timeout=15)
        if r.status_code >= 400:
            raise RobinhoodError(f"{method} {path} failed: {r.status_code} {r.text[:300]}")
        return r.json() if r.text else {}

    # ---- pairs: every page, and only pairs with status 'tradable' ---------------------------
    def load_pairs(self):
        """Reads every page of the trading-pairs list. A coin is tradable only if its status is 'tradable'.
        Everything else (for example 'sell_only') is recorded in self.skipped with its reason."""
        self._pairs, self.skipped = {}, {}
        path = C.RH_PAIRS_PATH
        pages = 0
        while path and pages < 200:
            d = self._request("GET", path)
            pages += 1
            for p in d.get("results", []):
                sym = p.get("symbol")
                if not sym:
                    continue
                status = str(p.get("status", "")).lower()
                if status != "tradable":
                    self.skipped[sym] = f"status={p.get('status')}"
                    continue
                self._pairs[sym] = {"min": float(p.get("min_order_size", 0) or 0),
                                    "inc": float(p.get("asset_increment", 0) or 0)}
            nxt = d.get("next")
            path = nxt.replace(C.RH_BASE_URL, "") if nxt else None
        log.info("pairs loaded: %d tradable across %d page(s), %d not tradable", len(self._pairs), pages, len(self.skipped))
        for sym, why in sorted(self.skipped.items()):
            log.info("%s skipped: %s", sym, why)
        return sorted(self._pairs)

    def tradable(self, symbol: str) -> bool:
        return symbol in self._pairs if self._pairs else True

    def min_usd(self, symbol: str, ask: float) -> float:
        """Smallest dollar order Robinhood accepts for this coin at the current ask (0 if unknown)."""
        return self._pairs.get(symbol, {}).get("min", 0.0) * ask

    # ---- quotes ---------------------------------------------------------------------------------
    def quote(self, symbol: str):
        """(bid, ask, mid) in dollars. Bid = what you get selling now, ask = what you pay buying now."""
        hit = self._quote_cache.get(symbol)
        if hit and time.monotonic() - hit[0] < C.QUOTE_CACHE_SECS:
            return hit[1]
        errors = []
        for params in ({"symbols": symbol}, {"symbol": symbol}):
            try:
                d = self._request("GET", C.RH_QUOTES_PATH, params=params)
                bid, ask = parse_quote(d, symbol)
                result = (bid, ask, (bid + ask) / 2)
                self._quote_cache[symbol] = (time.monotonic(), result)
                return result
            except Exception as e:
                errors.append(f"{list(params)[0]}: {str(e)[:200]}")
        raise RobinhoodError(f"no quote for {symbol} ({'; '.join(errors)})")

    # ---- account ------------------------------------------------------------------------------------
    def usd_balance(self) -> float:
        if self.dry:
            return C.PAPER_START_USD
        d = self._request("GET", C.RH_ACCOUNTS_PATH)
        acct = (d.get("results") or [d])[0]
        return float(acct.get("buying_power", acct.get("cash", 0)) or 0)

    def base_quantity(self, symbol: str) -> float:
        d = self._request("GET", C.RH_HOLDINGS_PATH, params={"asset_code": symbol.split("-")[0]})
        rows = d.get("results", [])
        return sum(float(r.get("quantity_available_for_trading", r.get("total_quantity", 0)) or 0) for r in rows)

    # ---- orders -------------------------------------------------------------------------------------
    def _round_qty(self, symbol: str, qty: float) -> float:
        inc = self._pairs.get(symbol, {}).get("inc", 0)
        if inc > 0:
            qty = int(qty / inc) * inc
        return round(qty, 12)

    def buy(self, symbol: str, usd: float, ask: float) -> dict:
        """Market buy about `usd` dollars. Returns {'qty', 'price', 'fee', 'cost'}; qty is 0 if nothing filled."""
        if self.dry:
            price = ask * (1 + C.PAPER_SLIPPAGE_PCT / 100)
            qty = usd / price
            fee = usd * C.FEE_PCT / 100
            return {"qty": qty, "price": price, "fee": fee, "cost": usd + fee}
        qty = self._round_qty(symbol, usd / ask)
        if qty <= 0 or qty < self._pairs.get(symbol, {}).get("min", 0):
            return {"qty": 0.0, "price": ask, "fee": 0.0, "cost": 0.0}
        order = self._place(symbol, "buy", qty)
        filled, price = self._wait_fill(order["id"], fallback_price=ask)
        cost = filled * price
        return {"qty": filled, "price": price, "fee": cost * C.FEE_PCT / 100, "cost": cost * (1 + C.FEE_PCT / 100)}

    def sell(self, symbol: str, qty: float, bid: float) -> dict:
        """Market sell `qty` coins. Returns {'qty', 'price', 'fee', 'proceeds'}."""
        if self.dry:
            price = bid * (1 - C.PAPER_SLIPPAGE_PCT / 100)
            gross = qty * price
            fee = gross * C.FEE_PCT / 100
            return {"qty": qty, "price": price, "fee": fee, "proceeds": gross - fee}
        qty = self._round_qty(symbol, qty)
        order = self._place(symbol, "sell", qty)
        filled, price = self._wait_fill(order["id"], fallback_price=bid)
        gross = filled * price
        fee = gross * C.FEE_PCT / 100
        return {"qty": filled, "price": price, "fee": fee, "proceeds": gross - fee}

    def _place(self, symbol, side, qty):
        body = {"client_order_id": str(uuid.uuid4()), "side": side, "symbol": symbol, "type": "market",
                "market_order_config": {"asset_quantity": f"{qty:.10f}".rstrip("0").rstrip(".")}}
        return self._request("POST", C.RH_ORDERS_PATH, payload=body)

    def _wait_fill(self, order_id, fallback_price, timeout=20):
        """Poll until filled or cancelled. Returns (filled quantity, average price)."""
        end = time.time() + timeout
        while True:
            o = self._request("GET", f"{C.RH_ORDERS_PATH}{order_id}/")
            state = str(o.get("state", "")).lower()
            if state in ("filled", "canceled", "cancelled", "failed", "rejected"):
                filled = float(o.get("filled_asset_quantity", o.get("asset_quantity", 0)) or 0)
                price = float(o.get("average_price", 0) or 0) or fallback_price
                return filled, price
            if time.time() > end:
                self._request("POST", f"{C.RH_ORDERS_PATH}{order_id}/cancel/")
                log.info("order %s cancelled after %ss", order_id, timeout)
                o = self._request("GET", f"{C.RH_ORDERS_PATH}{order_id}/")
                return float(o.get("filled_asset_quantity", 0) or 0), float(o.get("average_price", 0) or 0) or fallback_price
            time.sleep(1)
