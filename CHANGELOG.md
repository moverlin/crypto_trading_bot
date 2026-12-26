# Robinhood bot: build history

Each build has a tag in config.py (BUILD_TAG). Every trade is stored with its build, and analyze.py has a
"BY BUILD" table, so results can be compared between versions.

## build-2026-12-20-news-fix
- Fixed: news feeds failed on every request because a timeout setting was missing from config.py (HTTP_TIMEOUT).
- News: three news sites plus one combined Google News search. 25-second timeout. Refresh every 30 minutes.
- Back-off: a feed returning HTTP 429 is skipped for 1 hour; other errors for 15 minutes.
- Terminal stays quiet about single feed failures. One warning if no news feed answers for 2 hours.
- analyze.py: when the newest run has no trades yet, the report names it and explains why it has not bought.
- Not changed: trading rules. Trend filter, dip rule, stops and targets are the same as build-2026-12-09.

## build-2026-12-09-timestop-trend
- Time-decaying stop: -8% first hour, -6% after 1 hour, -4% after 3 hours, -2% after 6 hours.
- Trend filter: buy only if price is no more than 0.5% below its 60-minute average.
- Buys ranked by dip minus spread, so tighter spreads are preferred.
- Report: spread cost, news health, stops by hold time, calibration, market vs strategy.

## Earlier builds
- $1 then $5 per trade; up to 8 open positions; 20-second loop; hold-time target table; news and time-of-day factors;
  metrics log; dry-run default; live round-trip test script.
