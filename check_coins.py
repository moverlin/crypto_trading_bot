"""Read-only check: for every coin in config.SYMBOLS, shows whether Robinhood allows API trading right now,
its minimum order size, the dollar value of that minimum at the current ask, and whether a $1 buy is possible.
Places NO orders. Run:  python check_coins.py"""
import config as C
import exchange as X

ex = X.Exchange()
ex._request  # uses your .env keys
tradable = ex.load_pairs()
print(f"API-tradable pairs on Robinhood right now: {len(tradable)} (of {len(C.SYMBOLS)} configured)\n")
print(f"{'coin':<11} {'api status':<16} {'min order':>12} {'ask':>12} {'min in $':>10}  $1 buy possible?")
for sym in C.SYMBOLS:
    if sym not in tradable:
        status = ex.skipped.get(sym, "not listed on this page")
        print(f"{sym:<11} {status:<16}")
        continue
    try:
        bid, ask, _ = ex.quote(sym)
    except Exception as e:
        print(f"{sym:<11} tradable       quote failed: {str(e)[:80]}")
        continue
    minq = ex._pairs[sym]["min"]
    min_usd = minq * ask
    ok = "yes" if min_usd <= C.TRADE_USD else f"no (needs ${min_usd:.2f})"
    print(f"{sym:<11} tradable       {minq:>12.8g} {ask:>12.6g} {min_usd:>10.4f}  {ok}")
print("\nCoins marked 'sell_only' or 'untradable' cannot be bought through the API right now.")
