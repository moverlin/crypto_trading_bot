"""LIVE round-trip test with REAL MONEY: for each coin, buys $1 and then sells it straight away.

Run from the robinhood_bot folder (venv active, .env filled in):
    python test_live_roundtrip.py                  # every coin in config.SYMBOLS that is API-tradable
    python test_live_roundtrip.py BTC-USD ETH-USD  # only the coins you name

It always trades live, whatever SPOT_DRY_RUN says. Each coin gets one BUY and one SELL, done one after the
other. If any buy or sell fails, the test stops before the next coin, so nothing is left half-traded.
Each coin's balances and holdings are printed before the buy, after the buy and after the sell."""
import json
import sys
import time

import config as C
import exchange as X

USD = 1.0


def raw(ex, path, params=None):
    try:
        return json.dumps(ex._request("GET", path, params=params), indent=2)[:500]
    except Exception as e:
        return f"request failed: {e}"


def roundtrip(ex, symbol):
    """One $1 buy then sell. Returns a dict with the outcome. Raises if the sell can't be confirmed."""
    coin = symbol.split("-")[0]
    print(f"\n{'=' * 70}\n{symbol}\n{'=' * 70}")

    usd_before = ex.usd_balance()
    held_before = ex.base_quantity(symbol)
    print(f"BEFORE buy : USD ${usd_before:,.2f} | {coin} holdings {held_before}")

    bid, ask, _ = ex.quote(symbol)
    print(f"Quote      : bid ${bid:,.6g}  ask ${ask:,.6g}")
    buy = ex.buy(symbol, USD, ask)
    if buy["qty"] <= 0:
        return {"symbol": symbol, "status": "BUY DID NOT FILL", "pnl": 0.0}
    print(f"BUY        : {buy['qty']:.8g} {coin} at ${buy['price']:,.6g} | cost ${buy['cost']:.4f}")

    time.sleep(3)
    usd_mid = ex.usd_balance()
    held_mid = ex.base_quantity(symbol)
    print(f"AFTER buy  : USD ${usd_mid:,.2f} (change ${usd_mid - usd_before:+.4f}) | {coin} holdings {held_mid} (open)")
    if held_mid <= 0:
        print("  warning: no holdings shown after a filled buy; selling the quantity the buy reported")

    qty = min(buy["qty"], held_mid) if held_mid > 0 else buy["qty"]
    bid, ask, _ = ex.quote(symbol)
    sell = ex.sell(symbol, qty, bid)
    if sell["qty"] <= 0:
        return {"symbol": symbol, "status": "SELL DID NOT FILL - SELL IT IN THE APP", "pnl": 0.0,
                "held": ex.base_quantity(symbol)}
    print(f"SELL       : {sell['qty']:.8g} {coin} at ${sell['price']:,.6g} | proceeds ${sell['proceeds']:.4f}")

    time.sleep(3)
    usd_after = ex.usd_balance()
    held_after = ex.base_quantity(symbol)
    pnl = sell["proceeds"] - buy["cost"]
    print(f"AFTER sell : USD ${usd_after:,.2f} (change since before buy ${usd_after - usd_before:+.4f}) | "
          f"{coin} holdings {held_after} (closed)")
    print(f"P&L        : ${pnl:+.4f} after fees")
    return {"symbol": symbol, "status": "OK", "pnl": pnl, "held": held_after, "buy": buy["cost"],
            "sell": sell["proceeds"]}


def main():
    if not C.RH_API_KEY or not C.RH_PRIVATE_KEY:
        sys.exit("Missing RH_CRYPTO_API_KEY or RH_CRYPTO_PRIVATE_KEY in .env")
    ex = X.Exchange()
    ex.dry = False                                   # this test is always live
    tradable = ex.load_pairs()
    wanted = sys.argv[1:] or C.SYMBOLS
    coins = [s for s in wanted if s in tradable]
    skipped = [s for s in wanted if s not in tradable]
    print(f"Round trips for {len(coins)} coin(s): {', '.join(coins)}")
    if skipped:
        print(f"Skipped (not API-tradable right now): {', '.join(skipped)}")
    if not coins:
        sys.exit("No tradable coins to test.")
    start_usd = ex.usd_balance()
    print(f"Starting USD balance: ${start_usd:,.2f}  (about ${USD * len(coins):.2f} will be traded, one coin at a time)")

    results = []
    for sym in coins:
        try:
            results.append(roundtrip(ex, sym))
        except Exception as e:
            results.append({"symbol": sym, "status": f"ERROR: {str(e)[:150]}", "pnl": 0.0})
            print(f"\nERROR on {sym}: {e}\nStopping here so nothing else is traded. Check the orders in the app.")
            break
        if results[-1]["status"] != "OK":
            print(f"\n{sym}: {results[-1]['status']}. Stopping here so nothing else is traded.")
            break
        time.sleep(2)

    print(f"\n{'=' * 70}\nSUMMARY\n{'=' * 70}")
    for r in results:
        print(f"  {r['symbol']:<10} {r['status']:<30} P&L ${r['pnl']:+.4f}")
    end_usd = ex.usd_balance()
    print(f"\nTotal P&L across round trips: ${sum(r['pnl'] for r in results):+.4f}")
    print(f"USD balance: started ${start_usd:,.2f}, now ${end_usd:,.2f} (change ${end_usd - start_usd:+.4f})")
    leftover = [r for r in results if r.get("held")]
    if leftover:
        print("Coins still held (check the app):", ", ".join(f"{r['symbol']} {r['held']}" for r in leftover))
    print("\nRecent orders:")
    try:
        d = ex._request("GET", C.RH_ORDERS_PATH)
        for o in (d.get("results") or [])[:len(results) * 2 + 2]:
            print(f"  {o.get('side', '?'):<5} {o.get('symbol', '?'):<10} state={o.get('state')} "
                  f"filled={o.get('filled_asset_quantity')} avg_price={o.get('average_price')}")
    except Exception as e:
        print(f"  could not list orders: {e}")


if __name__ == "__main__":
    main()
