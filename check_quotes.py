"""Diagnostic: shows what Robinhood returns for the quote endpoint, and whether each coin in config.SYMBOLS gets a quote.
Run:  python check_quotes.py       (venv active, .env in this folder)"""
import json

import config as C
import exchange as X

ex = X.Exchange()
print(f"Endpoint: {C.RH_BASE_URL}{C.RH_QUOTES_PATH}\n")
first = C.SYMBOLS[0]
for params in ({"symbols": first}, {"symbol": first}):
    try:
        raw = ex._request("GET", C.RH_QUOTES_PATH, params=params)
        print(f"Raw response for {params}:\n{json.dumps(raw, indent=2)[:800]}\n")
    except Exception as e:
        print(f"Request with {params} failed: {e}\n")
ok, bad = [], []
for sym in C.SYMBOLS:
    try:
        bid, ask, _ = ex.quote(sym)
        ok.append(f"{sym} bid {bid} ask {ask}")
    except Exception as e:
        bad.append(f"{sym}: {str(e)[:160]}")
print(f"Quotes OK: {len(ok)} of {len(C.SYMBOLS)}")
for line in ok:
    print("  ", line)
for line in bad:
    print("  FAILED", line)
