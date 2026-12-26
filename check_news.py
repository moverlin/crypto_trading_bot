"""Read-only check of the news feeds. Shows, for each feed: whether it responded, how many items it had, and how
many mention a coin or a macro event. Places no orders. Run:  python check_news.py"""
import config as C
import news as N
import requests

feeds = list(C.SENTIMENT_FEEDS) + list(C.EXTRA_FEEDS)
print(f"Checking {len(feeds)} feed(s)\n")
total_items = 0
for url in feeds:
    try:
        r = requests.get(url, timeout=C.HTTP_TIMEOUT, headers={"User-Agent": "Mozilla/5.0 rh-bot"})
        r.raise_for_status()
        items = N.parse_rss(r.content)
        coin = sum(1 for i in items if N.COIN_RE.search(i["text"]))
        macro = sum(1 for i in items if N.MACRO_RE.search(i["text"]))
        total_items += len(items)
        print(f"OK    {len(items):>4} items  coin {coin:>3}  macro {macro:>3}  {url[:70]}")
    except Exception as e:
        print(f"FAIL  {str(e)[:70]}  {url[:60]}")
print(f"\nTotal items that matched a coin or macro keyword: {total_items}")
print("If every feed says FAIL, the bot's network can't reach them. If OK but 0 items, the keywords or dates are the issue.")
