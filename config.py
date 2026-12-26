"""All settings for the Robinhood crypto bot (buy low, sell high). Dry run is the default.
Real orders are sent only if SPOT_DRY_RUN is set to false in .env."""
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TZ = ZoneInfo("America/New_York")

# --- Mode: dry run unless you explicitly turn it off ---------------------------------
DRY_RUN = os.getenv("SPOT_DRY_RUN", "true").strip().lower() != "false"

# --- Robinhood Crypto Trading API keys (.env) -----------------------------------------
# Create the key at robinhood.com (crypto account settings), paste your public key, and copy the issued API key.
RH_API_KEY = os.getenv("RH_CRYPTO_API_KEY")
RH_PRIVATE_KEY = os.getenv("RH_CRYPTO_PRIVATE_KEY")          # base64 of the 32-byte Ed25519 private key
RH_BASE_URL = "https://trading.robinhood.com"
RH_ORDERS_PATH = "/api/v1/crypto/trading/orders/"
RH_ACCOUNTS_PATH = "/api/v1/crypto/trading/accounts/"
RH_HOLDINGS_PATH = "/api/v1/crypto/trading/holdings/"
RH_PAIRS_PATH = "/api/v1/crypto/trading/trading_pairs/"
RH_QUOTES_PATH = "/api/v1/crypto/marketdata/best_bid_ask/"   # VERIFY the response format on your first run
RH_CANDLES_PATH = "/api/v1/crypto/marketdata/historicals/"   # used by backtest.py only; VERIFY

# --- Which coins -----------------------------------------------------------------------
# Only coins Robinhood marks as API-tradable are used (checked at startup, see exchange.py).
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "DOGE-USD", "ADA-USD", "AVAX-USD",
           "LINK-USD", "LTC-USD", "BCH-USD", "SHIB-USD", "DOT-USD", "UNI-USD", "AAVE-USD"]
LOOP_SECS = 20                   # how often exits and new dips are checked
QUOTE_CACHE_SECS = 5

# --- Money ------------------------------------------------------------------------------
TRADE_USD = 5.0                  # about this much per trade (dry run). Was 1.
MAX_EXPOSURE_USD = 20.0          # total money in open trades at once
MAX_OPEN_POSITIONS = 8                # with $1 trades and the $20 cap, up to 8 open. Was 4.
MAX_DAILY_LOSS_USD = 3.0         # no new buys for the rest of the ET day after this realised loss
COOLDOWN_MIN = 5                 # wait before buying the same coin again. Was 15.
PAPER_START_USD = 25.0           # dry run only: pretend balance (for the report and the status line)

# --- Costs (Robinhood charges through the spread; FEE_PCT is any extra fee shown on your account) ----
FEE_PCT = 0.0                    # per side, percent. Check your account's fee schedule.
MAX_SPREAD_PCT = 3.00            # sanity limit only. The spread is already a cost inside the net-of-fees target. Was 1.00 and blocked every coin.
PAPER_SLIPPAGE_PCT = 0.05        # dry run only: assumed extra price movement against you per fill

# --- BUY LOW: the coin's price has dipped below its own recent average, and is starting to turn up ----
DIP_PCT = 0.2                    # price must be at least this far below its average (percent). Was 0.5: no coin got this low.
DIP_WINDOW_MIN = 5               # the average is taken over this many minutes. Was 10.
MIN_HISTORY_MIN = 2              # need this much price history before judging a dip. Was 3.
REQUIRE_TURNING_UP = False       # if True, also require the last minute to be flat or rising (blocked most trades)
# Trend filter: only buy a pullback in an uptrend. The price must be no more than TREND_TOLERANCE_PCT below its
# average over the last TREND_WINDOW_MIN minutes. This blocks slow declines, which all 10 recent trades were.
TREND_FILTER_ENABLED = True
TREND_WINDOW_MIN = 60
TREND_TOLERANCE_PCT = 0.5
MAX_1H_DROP_PCT = 5.0            # don't buy a coin that has already fallen more than this in the last hour. Was 4 (more action).

# --- SELL HIGH: net of fees ---------------------------------------------------------------
# Net gain needed to sell, by how long the coin has been held. Each row applies from its time until the next row.
# Shorter holds need less gain. The 6-hour row accepts break-even. Values are percent, net of fees.
TARGET_BY_HOLD = [
    (10,        0.5),    # 10 seconds      (was 1.0)
    (60,        1.0),    # 1 minute        (was 1.5)
    (5 * 60,    1.5),    # 5 minutes       (was 2.0)
    (15 * 60,   2.0),    # 15 minutes      (was 2.5)
    (30 * 60,   2.5),    # 30 minutes      (was 3.0)
    (60 * 60,   3.0),    # 1 hour          (was 3.5)
    (2 * 3600,  3.5),    # 2 hours         (was 4.0)
    (3 * 3600,  4.0),    # 3 hours         (was 4.5)
    (6 * 3600,  0.0),    # 6 hours: any net gain of 0% or more
]
TARGET_NET_PCT = 5.0             # used only for the break-even estimate in reports
PREFERRED_HOLD_MIN = 360         # the 6-hour row above starts here
MAX_HOLD_MIN = 720               # absolute limit: 12 hours
STOP_NET_PCT = 8.0               # stop if the net loss reaches this in the first hour (None turns the stop off)
# Loss limit by how long the coin has been held. The limit tightens as the position ages, so a position that keeps
# falling is sold sooner instead of drifting to the 12-hour limit (12 recent trades did that and lost).
TIME_STOP_TABLE = [
    (0,            8.0),   # first hour: up to -8% net
    (60 * 60,      6.0),   # after 1 hour: -6%
    (3 * 3600,     4.0),   # after 3 hours: -4%
    (6 * 3600,     2.0),   # after 6 hours: -2%
]
SPREAD_RANK_WEIGHT = 0.5        # when several coins qualify, prefer the best (dip - this x spread%)

# --- Files, output, email ------------------------------------------------------------------
# Build tag stored with every trade. Change it whenever the trading rules change, so reports can compare versions.
BUILD_TAG = "build-2026-12-20-news-fix"
NEWS_HEALTH_FILE = "news_health.json"
LOG_DIR = "LOGS"
DB_PATH = "robinhood_bot.sqlite"
STATE_PATH = "robinhood_state.json"
HTTP_TIMEOUT = 10                 # seconds to wait for any web request (news feeds, price checks)
STATUS_EVERY_SECS = 300
EMAIL_ENABLED = os.getenv("EMAIL_ENABLED", "true").strip().lower() != "false"
EMAIL_TO = "moverlin@gmail.com"
EMAIL_FROM = os.getenv("EMAIL_FROM", EMAIL_TO)
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
EMAIL_EVERY_HOURS = 4



# ===================== NEWS, MACRO AND TIME-OF-DAY ADJUSTMENTS =====================
# The sell target for a hold time (TARGET_BY_HOLD) is multiplied by a time-of-day factor and a news factor:
#   target = base_target(hold time) x time_factor x news_factor       (stops and the 12-hour limit are unchanged)
# news_factor = 1 + SENT_SENS x score, where score is -1 (very negative news) to +1 (very positive).
#   Positive news lets targets run higher (hold for more). Negative news lowers them (take gains sooner).
#   Set SENT_SENS negative to reverse that.

# Public news and research feeds (RSS). Institutional research: add only public feeds you have confirmed.
SENTIMENT_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
    "https://decrypt.co/feed",
    # one combined Google News search (separate searches were being rate-limited with HTTP 429)
    "https://news.google.com/rss/search?q=(crypto+OR+bitcoin+OR+%22federal+reserve%22+OR+inflation)+when:1d&hl=en-US&gl=US&ceid=US:en",
]
EXTRA_FEEDS = []                 # e.g. public research or institutional feeds. Only add feeds you have confirmed.
EXTRA_FEED_WEIGHT = 2.0          # research counts twice as much as ordinary news
NEWS_REFRESH_SECS = 1800        # every 30 minutes: fewer requests to the news sites
NEWS_TIMEOUT = 25               # news sites are slow to answer; the general timeout is too short for them
NEWS_QUIET_WARN_SECS = 7200     # warn on the terminal only if no news feed has answered for this long
NEWS_MAX_AGE_HOURS = 6
NEWS_HALF_LIFE_HOURS = 2.0
NEWS_MIN_ITEMS = 5               # with fewer items, the score is shrunk toward 0
SENT_SENS = 0.3                  # how strongly news moves the target (0.3 = up to +/-30%)
COIN_SENT_WEIGHT = 0.6           # coin-specific news vs macro news in the combined score
MACRO_SENT_WEIGHT = 0.4
FACTOR_MIN, FACTOR_MAX = 0.5, 1.5

COIN_KEYWORDS = {
    "BTC-USD": ["bitcoin", "btc"], "ETH-USD": ["ethereum", "eth"], "SOL-USD": ["solana"],
    "XRP-USD": ["xrp", "ripple"], "DOGE-USD": ["dogecoin", "doge"], "ADA-USD": ["cardano"],
    "AVAX-USD": ["avalanche", "avax"], "LINK-USD": ["chainlink"], "LTC-USD": ["litecoin", "ltc"],
    "BCH-USD": ["bitcoin cash", "bch"], "SHIB-USD": ["shiba inu", "shib"], "DOT-USD": ["polkadot"],
    "UNI-USD": ["uniswap"], "AAVE-USD": ["aave"],
}
MACRO_KEYWORDS = ["federal reserve", "fed", "rate cut", "rate hike", "interest rate", "inflation", "cpi",
                  "jobs report", "payrolls", "unemployment", "recession", "gdp", "tariff", "treasury",
                  "sanction", "stimulus", "sec", "etf", "regulation", "war", "bank"]

# Time-of-day factors (Eastern time). Each applies from its start time up to its end time, on weekdays only.
# Below 1.0 = sell sooner (more cautious). Above 1.0 = hold longer.
TIME_OF_DAY_FACTORS = [
    ((9, 0), (10, 30), 0.80, "US open: cautious"),
    ((15, 30), (16, 0), 0.90, "US close: cautious"),
]

# Metrics log: one row per coin every METRICS_EVERY_SECS, appended across every run.
METRICS_FILE = "metrics_log.csv"
METRICS_EVERY_SECS = 60

assert PREFERRED_HOLD_MIN < MAX_HOLD_MIN <= 12 * 60, "holds must be within 12 hours"
