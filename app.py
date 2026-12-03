"""
app.py — 44 MA Touch & Near Scanner Web Application
===================================================
A responsive stock screener website for Indian traders (NSE / Nifty 500, 100, 50).

Features:
  - Universe: Nifty 500, Nifty 100, Nifty 50, Midcap, Smallcap
  - 5-year Daily & Weekly OHLCV from Yahoo Finance (.NS tickers) with EOD caching
  - 44 MA Touch & Near Scanner with fixed distance band (-1.0% to +3.0% ONLY):
      * Status: "Touching", "Above (0–3%)", "Near Below (−1–0%)"
      * Rising 44 MA & Green Candle filters
      * Daily, Weekly, and Both Daily+Weekly view
  - Breakout Pattern Engines:
      * Ascending Triangle (Flat Ceiling + Rising Higher Lows)
      * Symmetrical Triangle (Converging Coil Breakout)
      * Falling Wedge (StockEdge Green Converging Bullish Wedge)
      * Downward Channel (StockEdge Purple Parallel Channel Breakout)
      * Bull Pole & Flag (Daily & Weekly Strong-Body Channel)
      * Cup & Handle (Textbook U-Bowl + Shallow Handle)
      * Bullish Fib 50%–61.8% (Daily Uptrend + Bullish Daily Candle -> 1H Green Close)
  - Interactive Lightweight Charts with touch pivots and trendlines
  - Why Rejected debug endpoint: /api/debug/<symbol>
  - CSV Export & Searchable UI
"""

import os
import io
import csv
import time
import gzip
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
from typing import Dict, List, Optional, Tuple, Any
import requests
from flask import Flask, jsonify, request, render_template, Response, session, redirect, url_for

import strategies
from patterns.geometry import resample_to_weekly, resample_to_4h
from patterns.config import (
    FIB_MIN_PRICE,
    FIB_MIN_AVG_VOL,
    MIN_SCAN_PRICE,
    MIN_AVG_DAILY_TURNOVER_INR,
)

# ═══════════════════════════════════════════════════════════════════════════
# Flask Application Setup & Security Configuration
# ═══════════════════════════════════════════════════════════════════════════
DATA_DIR = os.path.dirname(os.path.abspath(__file__))
NIFTY500_FILE = os.path.join(DATA_DIR, "nifty500.txt")

_env_path = os.path.join(DATA_DIR, ".env")
try:
    from dotenv import load_dotenv
    load_dotenv(_env_path)
except ImportError:
    if os.path.exists(_env_path):
        with open(_env_path, "r", encoding="utf-8") as _ef:
            for _line in _ef:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip())

app = Flask(__name__, template_folder="templates")
app.json.sort_keys = False
_default_secret = os.urandom(32).hex()
app.secret_key = os.environ.get("APP_SECRET_KEY") or _default_secret
if not os.environ.get("APP_SECRET_KEY"):
    print("WARNING: APP_SECRET_KEY not set — using random key (sessions won't survive restarts).")
app.config["PERMANENT_SESSION_LIFETIME"] = dt.timedelta(days=30)

_raw_password = os.environ.get("SITE_PASSWORD") or os.environ.get("APP_PASSWORD")
if not _raw_password:
    raise RuntimeError("SITE_PASSWORD (or APP_PASSWORD) environment variable is required. Set it in .env or environment before starting.")
SITE_PASSWORD = _raw_password.strip()

COMPANY_NAMES = {
    "RELIANCE": "Reliance Industries Ltd.",
    "TCS": "Tata Consultancy Services Ltd.",
    "HDFCBANK": "HDFC Bank Ltd.",
    "ICICIBANK": "ICICI Bank Ltd.",
    "BHARTIARTL": "Bharti Airtel Ltd.",
    "SBIN": "State Bank of India",
    "INFY": "Infosys Ltd.",
    "ITC": "ITC Ltd.",
    "HINDUNILVR": "Hindustan Unilever Ltd.",
    "LT": "Larsen & Toubro Ltd.",
    "BAJFINANCE": "Bajaj Finance Ltd.",
    "HCLTECH": "HCL Technologies Ltd.",
    "MARUTI": "Maruti Suzuki India Ltd.",
    "SUNPHARMA": "Sun Pharmaceutical Ind. Ltd.",
    "ADANIENT": "Adani Enterprises Ltd.",
    "TATAMOTORS": "Tata Motors Ltd.",
    "KOTAKBANK": "Kotak Mahindra Bank Ltd.",
    "TITAN": "Titan Company Ltd.",
    "ONGC": "Oil & Natural Gas Corp Ltd.",
    "NTPC": "NTPC Ltd.",
    "AXISBANK": "Axis Bank Ltd.",
    "ADANIGREEN": "Adani Green Energy Ltd.",
    "POWERGRID": "Power Grid Corporation of India",
    "COALINDIA": "Coal India Ltd.",
    "TATASTEEL": "Tata Steel Ltd.",
    "BAJAJFINSV": "Bajaj Finserv Ltd.",
    "M&M": "Mahindra & Mahindra Ltd.",
    "ADANIPORTS": "Adani Ports & SEZ Ltd.",
    "ASIANPAINT": "Asian Paints Ltd.",
    "WIPRO": "Wipro Ltd.",
    "ULTRACEMCO": "UltraTech Cement Ltd.",
    "IOC": "Indian Oil Corporation Ltd.",
    "NESTLEIND": "Nestle India Ltd.",
    "GRASIM": "Grasim Industries Ltd.",
    "JSWSTEEL": "JSW Steel Ltd.",
    "BEL": "Bharat Electronics Ltd.",
    "VEDL": "Vedanta Ltd.",
    "ZOMATO": "Zomato Ltd.",
    "VBL": "Varun Beverages Ltd.",
    "TRENT": "Trent Ltd.",
    "HAL": "Hindustan Aeronautics Ltd.",
    "DLF": "DLF Ltd.",
    "SIEMENS": "Siemens Ltd.",
    "PFC": "Power Finance Corporation Ltd.",
    "RECLTD": "REC Ltd.",
    "INDUSINDBK": "IndusInd Bank Ltd.",
    "TATACONSUM": "Tata Consumer Products Ltd.",
    "DRREDDY": "Dr. Reddy's Laboratories Ltd.",
    "DIVISLAB": "Divi's Laboratories Ltd.",
    "CIPLA": "Cipla Ltd.",
    "SBILIFE": "SBI Life Insurance Co Ltd.",
    "EICHERMOT": "Eicher Motors Ltd.",
    "BRITANNIA": "Britannia Industries Ltd.",
    "APOLLOHOSP": "Apollo Hospitals Enterprise Ltd.",
    "HINDALCO": "Hindalco Industries Ltd.",
    "PIDILITIND": "Pidilite Industries Ltd.",
    "HDFCLIFE": "HDFC Life Insurance Co Ltd.",
    "BAJAJ-AUTO": "Bajaj Auto Ltd.",
    "LTIM": "LTIMindtree Ltd.",
    "TECHM": "Tech Mahindra Ltd.",
    "PERSISTENT": "Persistent Systems Ltd.",
    "COFORGE": "Coforge Ltd.",
    "POLYCAB": "Polycab India Ltd.",
    "DIXON": "Dixon Technologies Ltd.",
    "CHOLAFIN": "Cholamandalam Inv & Fin Co",
    "TORNTPHARM": "Torrent Pharmaceuticals Ltd.",
    "MAXHEALTH": "Max Healthcare Institute Ltd.",
    "INDIANB": "Indian Bank",
    "INDHOTEL": "The Indian Hotels Co Ltd.",
    "SHREECEM": "Shree Cement Ltd.",
    "BALKRISIND": "Balkrishna Industries Ltd.",
    "GLAND": "Gland Pharma Ltd.",
    "HONASA": "Honasa Consumer Ltd.",
    "SANSERA": "Sansera Engineering Ltd.",
    "ASTRAZEN": "AstraZeneca Pharma India",
    "GICRE": "General Insurance Corp of India",
}


def load_symbol_file(filename: str) -> List[str]:
    """Loads stock symbols from a text file in DATA_DIR."""
    filepath = os.path.join(DATA_DIR, filename)
    if not os.path.exists(filepath):
        return []
    symbols = []
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                symbols.append(line.upper())
    return symbols


UNIVERSE_NIFTY500 = load_symbol_file("nifty500.txt") or list(COMPANY_NAMES.keys())
UNIVERSE_NIFTY100 = UNIVERSE_NIFTY500[:100] if len(UNIVERSE_NIFTY500) >= 100 else UNIVERSE_NIFTY500
UNIVERSE_NIFTY50  = UNIVERSE_NIFTY500[:50]  if len(UNIVERSE_NIFTY500) >= 50  else UNIVERSE_NIFTY500
UNIVERSE_MIDCAP   = load_symbol_file("niftymidcap.txt")
UNIVERSE_SMALLCAP = load_symbol_file("niftysmallcap.txt")


def get_universe(index_param: str) -> List[str]:
    """Returns the universe list for a given index parameter."""
    if index_param == "nifty50":
        return UNIVERSE_NIFTY50
    elif index_param == "nifty100":
        return UNIVERSE_NIFTY100
    elif index_param == "midcap":
        return UNIVERSE_MIDCAP
    elif index_param == "smallcap":
        return UNIVERSE_SMALLCAP
    return UNIVERSE_NIFTY500


def get_company_name(symbol: str) -> str:
    sym = symbol.upper()
    return COMPANY_NAMES.get(sym, f"{sym} Ltd.")


# ═══════════════════════════════════════════════════════════════════════════
# Candle Cache & Data Fetching (3 to 5 years of daily data for weekly patterns)
# ═══════════════════════════════════════════════════════════════════════════
PERSISTENT_DIR = "/data" if os.path.isdir("/data") else DATA_DIR
CACHE_GZ_FILE = os.path.join(PERSISTENT_DIR, "candle_cache.json.gz")
FALLBACK_GZ_FILE = os.path.join(DATA_DIR, "candle_cache.json.gz")
CACHE_JSON_FILE = os.path.join(PERSISTENT_DIR, "eod_cache.json")

SYMBOL_MAP = {
    "TATAMOTORS": "TMPV",
    "ZOMATO": "ETERNAL",
    "MCDOWELL-N": "UNITDSPR",
    "LTI": "LTIM",
    "CADILAHC": "ZYDUSLIFE",
    "MINDTREE": "LTIM",
    "TATAMTRDVR": "TMCV",
    "KALPATPOWR": "KPIL",
    "GMRINFRA": "GMRAIRPORT",
    "MAHINDCIE": "CIEINDIA",
    "TBOEK": "TBOTEK",
    "NIPPON": "NAM-INDIA",
    "ARCHIAN": "ACI",
    "VENKYS": "VENKEYS",
    "AEGISCHEM": "AEGISLOG",
    "CAPL": "CAPLIPOI",
    "ISEC": "PVRINOX",
}

DAILY_CACHE_MAX_BARS = 320   # ~15.5 months daily (bounds RAM for Render 512MB while covering 52W High + warmup)
WEEKLY_CACHE_MAX_BARS = 260  # ~5 years weekly (covers 210W multi-year trendlines + warmup)
H1_CACHE_MAX_BARS = 480
_FAILED_RETRY_COOLDOWN = 21600.0  # 6 hours backoff before retrying failed/delisted tickers

_daily_cache: Dict[str, list] = {}
_weekly_cache: Dict[str, list] = {}
_h1_cache: Dict[str, list] = {}
_h4_cache: Dict[str, list] = {}
_daily_fetched_at: Dict[str, float] = {}
_intraday_fetched_at: Dict[str, float] = {}
_last_cache_update_time: Optional[dt.datetime] = None
_cache_lock = threading.Lock()
_batch_lock = threading.Lock()
_intraday_batch_lock = threading.Lock()
_bg_fetch_lock = threading.Lock()
_bg_intraday_lock = threading.Lock()
_bg_fetch_active = False
_bg_intraday_active = False
_failed_symbols: set = set()
_intraday_failed_symbols: set = set()
_failed_at: Dict[str, float] = {}
_intraday_failed_at: Dict[str, float] = {}

_http_session = requests.Session()
_adapter = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=1)
_http_session.mount("https://", _adapter)
_http_session.mount("http://", _adapter)
_http_session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json",
})


def get_current_ist_time() -> dt.datetime:
    utc = dt.datetime.now(dt.timezone.utc)
    return utc + dt.timedelta(hours=5, minutes=30)


def is_after_4pm_ist() -> bool:
    ist = get_current_ist_time()
    return ist.hour >= 16


def _is_symbol_cache_stale(last_fetch_ts: float, now_ts: float, now_ist: dt.datetime) -> bool:
    """
    Returns True when a cached symbol should be refreshed in the background:
      - Unstamped / legacy cache (last_fetch_ts <= 0)
      - During live NSE hours (Mon–Fri 09:15–15:40 IST): refresh after 15 minutes
      - After NSE close (Mon–Fri > 15:40 IST): refresh once if fetched before 15:35 IST today
      - Before open or on weekends: refresh if fetched before latest completed weekday 15:35 IST close.
    """
    if last_fetch_ts <= 0:
        return True

    last_ist = (dt.datetime.fromtimestamp(last_fetch_ts, tz=dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).replace(tzinfo=None)
    now_naive = now_ist.replace(tzinfo=None)
    wd = now_naive.weekday()
    mins_now = now_naive.hour * 60 + now_naive.minute

    if wd < 5:
        if (9 * 60 + 15) <= mins_now <= (15 * 60 + 40):
            return (now_ts - last_fetch_ts) >= 900.0
        if mins_now > (15 * 60 + 40):
            eod_cutoff = now_naive.replace(hour=15, minute=35, second=0, microsecond=0)
            return last_ist < eod_cutoff
        days_back = 3 if wd == 0 else 1
        prev_wd = now_naive.date() - dt.timedelta(days=days_back)
    else:
        prev_wd = now_naive.date() - dt.timedelta(days=(wd - 4))

    prev_eod_cutoff = dt.datetime.combine(prev_wd, dt.time(15, 35))
    return last_ist < prev_eod_cutoff


def load_disk_cache():
    target_file = None
    if os.path.exists(CACHE_GZ_FILE):
        target_file = CACHE_GZ_FILE
    elif os.path.exists(FALLBACK_GZ_FILE):
        target_file = FALLBACK_GZ_FILE

    if target_file:
        try:
            with gzip.open(target_file, "rt", encoding="utf-8") as f:
                data = json.load(f)
            daily_data = data.get("daily", {})
            weekly_data = data.get("weekly", {})
            h1_data = data.get("h1", {})
            h4_data = data.get("h4", {})
            schema_v = int(data.get("schema_v") or 1)
            saved_epoch = float(data.get("saved_at_epoch") or 0.0)
            with _cache_lock:
                for sym, c in daily_data.items():
                    if c:
                        _daily_cache[sym] = c[-DAILY_CACHE_MAX_BARS:]
                for sym, c in weekly_data.items():
                    if c:
                        _weekly_cache[sym] = c[-WEEKLY_CACHE_MAX_BARS:]
                for sym, c in h1_data.items():
                    if c:
                        _h1_cache[sym] = c[-H1_CACHE_MAX_BARS:]
                for sym, c in h4_data.items():
                    if c:
                        _h4_cache[sym] = c[-WEEKLY_CACHE_MAX_BARS:]
                if schema_v >= 2 and saved_epoch > 0:
                    for sym in _daily_cache:
                        w_len = len(_weekly_cache.get(sym, ()))
                        d_len = len(_daily_cache.get(sym, ()))
                        # Upgrade legacy short caches (e.g. <150W) to 5Y weekly history in background
                        _daily_fetched_at[sym] = saved_epoch if not (w_len < 150 and d_len >= 240) else 0.0
                    for sym in _h1_cache:
                        _intraday_fetched_at[sym] = saved_epoch
            print(f"Loaded {len(_daily_cache)} symbols instantly from {target_file}.")
            return
        except Exception as e:
            print(f"Warning: Could not load gzip cache ({e})")

    if os.path.exists(CACHE_JSON_FILE):
        try:
            with open(CACHE_JSON_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            with _cache_lock:
                for sym, val in data.items():
                    dc = val.get("daily", [])
                    wc = val.get("weekly", [])
                    if dc:
                        _daily_cache[sym] = dc[-DAILY_CACHE_MAX_BARS:]
                    if wc:
                        _weekly_cache[sym] = wc[-WEEKLY_CACHE_MAX_BARS:]
                    if val.get("h1"):
                        _h1_cache[sym] = val.get("h1", [])[-H1_CACHE_MAX_BARS:]
                    if val.get("h4"):
                        _h4_cache[sym] = val.get("h4", [])[-WEEKLY_CACHE_MAX_BARS:]
            print(f"Loaded {len(_daily_cache)} symbols from JSON cache.")
        except Exception as e:
            print(f"Warning: Could not load disk cache: {e}")


def _do_save_disk_cache():
    try:
        ist_now = get_current_ist_time()
        with _cache_lock:
            data = {
                "schema_v": 2,
                "date": ist_now.date().isoformat(),
                "saved_at_epoch": time.time(),
                "daily": dict(_daily_cache),
                "weekly": dict(_weekly_cache),
                "h1": dict(_h1_cache),
                "h4": dict(_h4_cache),
            }

        target_path = CACHE_GZ_FILE if os.path.isdir(PERSISTENT_DIR) else FALLBACK_GZ_FILE
        tmp_path = target_path + ".tmp"
        try:
            with gzip.open(tmp_path, "wt", compresslevel=1, encoding="utf-8") as f:
                json.dump(data, f)
            if os.path.exists(target_path):
                os.replace(tmp_path, target_path)
            else:
                os.rename(tmp_path, target_path)
            print(f"Candle cache saved to disk ({len(data['daily'])} symbols).")
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
    except Exception as e:
        print(f"Warning: Could not save disk cache: {e}")


def save_disk_cache():
    threading.Thread(target=_do_save_disk_cache, daemon=True).start()


load_disk_cache()


def fetch_stock_candles_yf(symbol: str) -> tuple:
    """
    Fetches 5-year daily candles from Yahoo Finance v8 API, resamples full 5Y weekly
    history (for 210W Trendline & Weekly scanners), and retains recent daily window in RAM
    to keep Render memory low.
    """
    sym_upper = symbol.upper()
    mapped_sym = SYMBOL_MAP.get(sym_upper, sym_upper)
    ticker_sym = f"{mapped_sym}.NS"
    host = "query2.finance.yahoo.com" if (hash(sym_upper) % 2 == 0) else "query1.finance.yahoo.com"
    url = f"https://{host}/v8/finance/chart/{ticker_sym}?range=5y&interval=1d"

    try:
        resp = _http_session.get(url, timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            res_list = data.get("chart", {}).get("result")
            if res_list:
                item = res_list[0]
                timestamps = item.get("timestamp", [])
                quotes = item.get("indicators", {}).get("quote", [{}])[0]
                opens = quotes.get("open", [])
                highs = quotes.get("high", [])
                lows = quotes.get("low", [])
                closes = quotes.get("close", [])
                volumes = quotes.get("volume", [])

                daily = []
                seen_dates: Dict[str, int] = {}
                for ts, o, h, l, c, v in zip(timestamps, opens, highs, lows, closes, volumes):
                    if o is None or h is None or l is None or c is None:
                        continue
                    ist_d = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)
                    d_str = ist_d.strftime("%Y-%m-%d")
                    bar = [
                        d_str,
                        round(float(o), 2),
                        round(float(h), 2),
                        round(float(l), 2),
                        round(float(c), 2),
                        int(v or 0),
                    ]
                    if d_str in seen_dates:
                        daily[seen_dates[d_str]] = bar
                    else:
                        seen_dates[d_str] = len(daily)
                        daily.append(bar)
                if len(daily) >= 45:
                    weekly = resample_to_weekly(daily)[-WEEKLY_CACHE_MAX_BARS:]
                    daily_trimmed = daily[-DAILY_CACHE_MAX_BARS:]
                    return daily_trimmed, weekly
        elif resp.status_code == 404:
            return None, None
    except Exception:
        pass

    return None, None


def get_cached_candles(symbol: str, force_refresh: bool = False, fetch_if_missing: bool = True) -> tuple:
    sym = symbol.upper()
    if not force_refresh:
        d = _daily_cache.get(sym)
        w = _weekly_cache.get(sym)
        if d is not None and w is not None:
            return d, w

    if not fetch_if_missing:
        return None, None

    if sym in _failed_symbols and not force_refresh:
        if (time.time() - _failed_at.get(sym, 0.0)) < _FAILED_RETRY_COOLDOWN:
            return None, None

    d_candles, w_candles = fetch_stock_candles_yf(sym)
    now_ts = time.time()
    if d_candles and w_candles:
        with _cache_lock:
            _daily_cache[sym] = d_candles
            _weekly_cache[sym] = w_candles
            _daily_fetched_at[sym] = now_ts
            _failed_symbols.discard(sym)
            _failed_at.pop(sym, None)
    else:
        _failed_symbols.add(sym)
        _failed_at[sym] = now_ts
    return d_candles, w_candles


def fetch_stock_intraday_yf(symbol: str) -> tuple:
    """
    Fetches 1H (60m) intraday candles for an NSE stock via Yahoo Finance v8 API
    (range=90d, timestamps stored in IST 'YYYY-MM-DD HH:MM') and resamples 4H session bars.
    """
    sym_upper = symbol.upper()
    mapped_sym = SYMBOL_MAP.get(sym_upper, sym_upper)
    ticker_sym = f"{mapped_sym}.NS"
    host = "query2.finance.yahoo.com" if (hash(sym_upper) % 2 == 0) else "query1.finance.yahoo.com"
    url = f"https://{host}/v8/finance/chart/{ticker_sym}?range=90d&interval=1h"

    try:
        resp = _http_session.get(url, timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            res_list = data.get("chart", {}).get("result")
            if res_list:
                item = res_list[0]
                timestamps = item.get("timestamp", [])
                quotes = item.get("indicators", {}).get("quote", [{}])[0]
                opens = quotes.get("open", [])
                highs = quotes.get("high", [])
                lows = quotes.get("low", [])
                closes = quotes.get("close", [])
                volumes = quotes.get("volume", [])

                h1 = []
                seen_ts = set()
                for ts, o, h, l, c, v in zip(timestamps, opens, highs, lows, closes, volumes):
                    if o is None or h is None or l is None or c is None:
                        continue
                    ist_dt = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)
                    t_str = ist_dt.strftime("%Y-%m-%d %H:%M")
                    if t_str in seen_ts:
                        continue
                    seen_ts.add(t_str)
                    h1.append([
                        t_str,
                        round(float(o), 2),
                        round(float(h), 2),
                        round(float(l), 2),
                        round(float(c), 2),
                        int(v or 0),
                    ])
                if len(h1) >= 25:
                    h1_trimmed = h1[-H1_CACHE_MAX_BARS:]
                    h4 = resample_to_4h(h1_trimmed)
                    return h1_trimmed, h4
        elif resp.status_code == 404:
            return None, None
    except Exception:
        pass

    return None, None


def get_cached_intraday_candles(symbol: str, force_refresh: bool = False, fetch_if_missing: bool = True) -> tuple:
    sym = symbol.upper()
    if not force_refresh:
        h1 = _h1_cache.get(sym)
        h4 = _h4_cache.get(sym)
        if h1 is not None and h4 is not None:
            return h1, h4

    if not fetch_if_missing:
        return None, None

    if sym in _intraday_failed_symbols and not force_refresh:
        if (time.time() - _intraday_failed_at.get(sym, 0.0)) < _FAILED_RETRY_COOLDOWN:
            return None, None

    h1_candles, h4_candles = fetch_stock_intraday_yf(sym)
    now_ts = time.time()
    if h1_candles and h4_candles:
        with _cache_lock:
            _h1_cache[sym] = h1_candles[-H1_CACHE_MAX_BARS:]
            _h4_cache[sym] = h4_candles
            _intraday_fetched_at[sym] = now_ts
            _intraday_failed_symbols.discard(sym)
            _intraday_failed_at.pop(sym, None)
    else:
        _intraday_failed_symbols.add(sym)
        _intraday_failed_at[sym] = now_ts
    return h1_candles, h4_candles


def _fetch_intraday_batch(symbols: List[str], max_workers: int = 16) -> int:
    if not symbols:
        return 0

    def _fetch_one(s: str):
        h1, h4 = fetch_stock_intraday_yf(s)
        return s, h1, h4

    new_count = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for fut in as_completed({executor.submit(_fetch_one, s): s for s in symbols}):
            try:
                s, h1_candles, h4_candles = fut.result()
                now_ts = time.time()
                if h1_candles and h4_candles:
                    with _cache_lock:
                        _h1_cache[s] = h1_candles[-H1_CACHE_MAX_BARS:]
                        _h4_cache[s] = h4_candles
                        _intraday_fetched_at[s] = now_ts
                        _intraday_failed_symbols.discard(s)
                        _intraday_failed_at.pop(s, None)
                    new_count += 1
                else:
                    _intraday_failed_symbols.add(s)
                    _intraday_failed_at[s] = now_ts
            except Exception:
                pass
    return new_count


def ensure_intraday_universe_cached(
    universe: List[str],
    force_refresh: bool = False,
    max_workers: int = 16,
    on_complete: Optional[Any] = None,
) -> None:
    """Non-blocking background fetcher populating and refreshing 1H and 4H intraday caches."""
    global _bg_intraday_active

    if force_refresh:
        with _intraday_batch_lock:
            _intraday_failed_symbols.clear()
            _intraday_failed_at.clear()
            symbols_to_fetch = list(universe)
    else:
        now_ts = time.time()
        now_ist = get_current_ist_time()
        with _cache_lock:
            symbols_to_fetch = []
            for s in universe:
                if s in _intraday_failed_symbols and (now_ts - _intraday_failed_at.get(s, 0.0)) < _FAILED_RETRY_COOLDOWN:
                    continue
                if s not in _h1_cache or s not in _h4_cache or _is_symbol_cache_stale(_intraday_fetched_at.get(s, 0.0), now_ts, now_ist):
                    symbols_to_fetch.append(s)

    if not symbols_to_fetch:
        if on_complete and not force_refresh:
            on_complete()
        return

    if not force_refresh:
        with _bg_intraday_lock:
            if _bg_intraday_active:
                return
            _bg_intraday_active = True

        def _bg_intraday_worker(to_fetch):
            global _bg_intraday_active
            total_new = 0
            try:
                with _intraday_batch_lock:
                    priority = to_fetch[:50]
                    rest = to_fetch[50:]

                    new_p = _fetch_intraday_batch(priority, max_workers=max_workers)
                    total_new += new_p
                    if new_p > 0:
                        clear_intraday_scan_caches()

                    for i in range(0, len(rest), 100):
                        chunk = rest[i:i + 100]
                        new_chunk = _fetch_intraday_batch(chunk, max_workers=max_workers)
                        total_new += new_chunk
                        if new_chunk > 0:
                            clear_intraday_scan_caches()

                    if total_new > 0:
                        clear_intraday_scan_caches()
                        save_disk_cache()
            finally:
                with _bg_intraday_lock:
                    _bg_intraday_active = False
            if on_complete:
                on_complete()

        threading.Thread(target=_bg_intraday_worker, args=(symbols_to_fetch,), daemon=True).start()
        return

    with _intraday_batch_lock:
        new_count = _fetch_intraday_batch(symbols_to_fetch, max_workers=max_workers)
        if new_count > 0:
            clear_intraday_scan_caches()
            save_disk_cache()


def _fetch_symbols_batch(symbols: List[str], max_workers: int = 16) -> int:
    """Fetches daily and weekly candles for a batch of symbols concurrently."""
    if not symbols:
        return 0

    def _fetch_one(s: str):
        d, w = fetch_stock_candles_yf(s)
        return s, d, w

    new_count = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for fut in as_completed({executor.submit(_fetch_one, s): s for s in symbols}):
            try:
                s, d_candles, w_candles = fut.result()
                now_ts = time.time()
                if d_candles and w_candles:
                    with _cache_lock:
                        _daily_cache[s] = d_candles
                        _weekly_cache[s] = w_candles
                        _daily_fetched_at[s] = now_ts
                        _failed_symbols.discard(s)
                        _failed_at.pop(s, None)
                    new_count += 1
                else:
                    _failed_symbols.add(s)
                    _failed_at[s] = now_ts
            except Exception:
                pass
    return new_count


def ensure_universe_cached(
    universe: List[str],
    force_refresh: bool = False,
    max_workers: int = 16,
    on_complete: Optional[Any] = None,
) -> None:
    """
    Ensures the given universe is cached and up to date.
    Non-blocking for normal scans: prioritizes the top 50 liquid stocks first
    and refreshes missing or stale symbols in background chunks.
    """
    global _bg_fetch_active

    if force_refresh:
        with _batch_lock:
            _failed_symbols.clear()
            _failed_at.clear()
            symbols_to_fetch = list(universe)
    else:
        now_ts = time.time()
        now_ist = get_current_ist_time()
        with _cache_lock:
            symbols_to_fetch = []
            for s in universe:
                if s in _failed_symbols and (now_ts - _failed_at.get(s, 0.0)) < _FAILED_RETRY_COOLDOWN:
                    continue
                if s not in _daily_cache or s not in _weekly_cache or _is_symbol_cache_stale(_daily_fetched_at.get(s, 0.0), now_ts, now_ist):
                    symbols_to_fetch.append(s)

    if not symbols_to_fetch:
        if on_complete and not force_refresh:
            on_complete()
        return

    # Non-blocking background fetch: at most one background batch at a time
    if not force_refresh:
        with _bg_fetch_lock:
            if _bg_fetch_active:
                return
            _bg_fetch_active = True

        def _bg_fetch_worker(to_fetch):
            global _bg_fetch_active
            total_new = 0
            try:
                with _batch_lock:
                    # Fetch first 50 liquid symbols first so UI paints quickly
                    priority = to_fetch[:50]
                    rest = to_fetch[50:]

                    new_p = _fetch_symbols_batch(priority, max_workers=max_workers)
                    total_new += new_p
                    if new_p > 0:
                        clear_scan_caches()

                    for i in range(0, len(rest), 100):
                        chunk = rest[i:i + 100]
                        new_chunk = _fetch_symbols_batch(chunk, max_workers=max_workers)
                        total_new += new_chunk

                    if total_new > 0:
                        clear_scan_caches()
                        save_disk_cache()
            finally:
                with _bg_fetch_lock:
                    _bg_fetch_active = False
            if on_complete:
                on_complete()

        threading.Thread(target=_bg_fetch_worker, args=(symbols_to_fetch,), daemon=True).start()
        return

    # Synchronous path only if force_refresh explicitly requested
    with _batch_lock:
        t0 = time.time()
        new_count = _fetch_symbols_batch(symbols_to_fetch, max_workers=max_workers)
        t1 = time.time()
        print(f"Parallel fetch: {new_count}/{len(symbols_to_fetch)} cached in {t1 - t0:.2f}s")
        if new_count > 0:
            clear_scan_caches()
            save_disk_cache()


def background_cache_warmup():
    print("Background candle warmup starting...")
    with _cache_lock:
        cached_count = len(_daily_cache)
    if cached_count >= len(UNIVERSE_NIFTY500) * 0.9:
        print(f"Candle cache ready ({cached_count} symbols in memory).")
        warm_all_scanners()
        ensure_universe_cached(UNIVERSE_NIFTY500, force_refresh=False, on_complete=warm_all_scanners)
        ensure_intraday_universe_cached(
            UNIVERSE_NIFTY500,
            force_refresh=False,
            on_complete=lambda: run_scan_fib_pullback("nifty500"),
        )
        return
    ensure_universe_cached(
        UNIVERSE_NIFTY500,
        force_refresh=False,
        on_complete=lambda: (
            warm_all_scanners(),
            ensure_intraday_universe_cached(
                UNIVERSE_NIFTY500,
                force_refresh=False,
                on_complete=lambda: run_scan_fib_pullback("nifty500"),
            ),
        ),
    )


def _background_scan_loop():
    while True:
        time.sleep(600)  # Check staleness & refresh scan cache every 10 minutes
        try:
            ensure_universe_cached(UNIVERSE_NIFTY500, force_refresh=False, on_complete=warm_all_scanners)
            ensure_intraday_universe_cached(
                UNIVERSE_NIFTY500,
                force_refresh=False,
                on_complete=lambda: run_scan_fib_pullback("nifty500"),
            )
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════
# Authentication
# ═══════════════════════════════════════════════════════════════════════════
@app.before_request
def require_login():
    exempt_endpoints = {"login", "static", "health"}
    if request.endpoint in exempt_endpoints:
        return None

    if not session.get("authenticated"):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Authentication required. Please log in at /login"}), 401
        return redirect(url_for("login"))


@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("authenticated"):
        return redirect(url_for("index_page"))

    error = None
    if request.method == "POST":
        entered_password = request.form.get("password", "").strip()
        remember = request.form.get("remember") == "on"

        if entered_password == SITE_PASSWORD or entered_password == SITE_PASSWORD.strip():
            session.permanent = remember
            session["authenticated"] = True
            return redirect(url_for("index_page"))
        else:
            error = "Incorrect security password. Please try again."

    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ═══════════════════════════════════════════════════════════════════════════
# Dashboard & Scanner API Endpoints
# ═══════════════════════════════════════════════════════════════════════════
@app.route("/")
def index_page():
    return render_template("dashboard.html")


@app.route("/api/universe")
def api_universe():
    return jsonify({
        "nifty50_count": len(UNIVERSE_NIFTY50),
        "nifty100_count": len(UNIVERSE_NIFTY100),
        "nifty500_count": len(UNIVERSE_NIFTY500),
        "midcap_count": len(UNIVERSE_MIDCAP),
        "smallcap_count": len(UNIVERSE_SMALLCAP),
    })


@app.route("/api/cache-status")
def api_cache_status():
    """Returns current cache population progress for the selected universe."""
    index_param = request.args.get("index", "nifty500").lower()
    universe = get_universe(index_param)
    total = len(universe)
    with _cache_lock:
        cached = sum(1 for sym in universe if sym in _daily_cache)
        intraday_cached = sum(1 for sym in universe if sym in _h1_cache)
    return jsonify({
        "index": index_param,
        "total": total,
        "cached": cached,
        "intraday_cached": intraday_cached,
        "pct": round((cached / total) * 100, 1) if total > 0 else 100,
        "intraday_pct": round((intraday_cached / total) * 100, 1) if total > 0 else 100,
        "ready": cached >= total * 0.9 if total > 0 else True,
        "bg_active": _bg_fetch_active or _bg_intraday_active,
    })


# In-memory scanner results cache + per-key compute locks (prevents duplicate concurrent scans)
_SCAN_44MA_CACHE: Dict[str, dict] = {}
_SCAN_ASCENDING_CACHE: Dict[str, dict] = {}
_SCAN_TRIANGLES_CACHE: Dict[str, dict] = {}
_SCAN_FALLING_WEDGE_CACHE: Dict[str, dict] = {}
_SCAN_DOWNWARD_CHANNEL_CACHE: Dict[str, dict] = {}
_SCAN_POLEFLAG_CACHE: Dict[str, dict] = {}
_SCAN_FIB_CACHE: Dict[str, dict] = {}
_SCAN_CUP_CACHE: Dict[str, dict] = {}
_LAST_SCAN_TIME: Dict[str, float] = {}
_CHART_CACHE: Dict[str, dict] = {}
_compute_locks: Dict[str, threading.Lock] = {}
_compute_locks_mutex = threading.Lock()


def _get_cached_scan(cache_dict: dict, cache_key: str, time_key: str) -> Optional[dict]:
    """Returns cached scan result if still valid (3s TTL during warmup, 15m when steady)."""
    if cache_key not in cache_dict:
        return None
    ttl = 3 if _bg_fetch_active else 900
    if time.time() - _LAST_SCAN_TIME.get(time_key, 0) < ttl:
        return cache_dict[cache_key]
    return None


def _get_compute_lock(key: str) -> threading.Lock:
    with _compute_locks_mutex:
        lk = _compute_locks.get(key)
        if lk is None:
            lk = threading.Lock()
            _compute_locks[key] = lk
        return lk


def clear_intraday_scan_caches():
    _SCAN_FIB_CACHE.clear()
    for k in [k for k in _LAST_SCAN_TIME if k.startswith("fib_")]:
        _LAST_SCAN_TIME.pop(k, None)
    _CHART_CACHE.clear()


def clear_scan_caches():
    _SCAN_44MA_CACHE.clear()
    _SCAN_ASCENDING_CACHE.clear()
    _SCAN_TRIANGLES_CACHE.clear()
    _SCAN_FALLING_WEDGE_CACHE.clear()
    _SCAN_DOWNWARD_CHANNEL_CACHE.clear()
    _SCAN_POLEFLAG_CACHE.clear()
    _SCAN_FIB_CACHE.clear()
    _SCAN_CUP_CACHE.clear()
    _LAST_SCAN_TIME.clear()
    _CHART_CACHE.clear()


@app.after_request
def compress_response(response: Response) -> Response:
    if (
        response.status_code < 200
        or response.status_code >= 300
        or response.direct_passthrough
        or "Content-Encoding" in response.headers
    ):
        return response

    accept_enc = request.headers.get("Accept-Encoding", "")
    if "gzip" not in accept_enc.lower():
        return response

    ctype = response.content_type or ""
    if "application/json" not in ctype and "text/html" not in ctype:
        return response

    data = response.get_data()
    if len(data) < 1024:
        return response

    compressed = gzip.compress(data, compresslevel=4)
    response.set_data(compressed)
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(compressed))
    vary = response.headers.get("Vary")
    if vary:
        if "Accept-Encoding" not in vary:
            response.headers["Vary"] = f"{vary}, Accept-Encoding"
    else:
        response.headers["Vary"] = "Accept-Encoding"
    return response


def run_scan_44ma(
    index_param: str = "nifty500",
    min_price: float = MIN_SCAN_PRICE,
    min_weekly_vol: int = 0,
    min_daily_turnover: float = MIN_AVG_DAILY_TURNOVER_INR,
    rising_only: bool = True,
    green_only: bool = True,
    strict_chartink: bool = False,
    status_filter: str = "",
    force_refresh: bool = False,
) -> dict:
    allowed_statuses = [s.strip().lower() for s in status_filter.split(",") if s.strip()] if status_filter else []
    cache_key = f"{index_param}_{min_price}_{min_weekly_vol}_{min_daily_turnover}_{rising_only}_{green_only}_{strict_chartink}_{status_filter}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_44MA_CACHE, cache_key, f"44ma_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"44ma_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_44MA_CACHE, cache_key, f"44ma_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        both_results = []
        daily_results = []
        weekly_results = []

        # Pure in-memory tight loop (zero ThreadPool/GIL overhead, zero blocking network I/O)
        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            if not d_candles:
                continue
            stock_eval = strategies.evaluate_44ma_stock(
                symbol=sym,
                company_name=get_company_name(sym),
                daily_candles=d_candles,
                weekly_candles=w_candles,
                min_price=min_price,
                min_weekly_vol=min_weekly_vol,
                min_daily_turnover=min_daily_turnover,
                rising_only=rising_only,
                green_only=green_only,
                strict_chartink=strict_chartink,
            )
            if not stock_eval:
                continue

            if allowed_statuses:
                stat = stock_eval["status"].lower()
                if not any(a in stat for a in allowed_statuses):
                    continue

            tf = stock_eval["timeframe"]
            if tf == "Both":
                both_results.append(stock_eval)
            elif tf == "Daily":
                daily_results.append(stock_eval)
            elif tf == "Weekly":
                weekly_results.append(stock_eval)

        both_results.sort(key=lambda s: s["abs_distance"])
        daily_results.sort(key=lambda s: s["abs_distance"])
        weekly_results.sort(key=lambda s: s["abs_distance"])

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "universe": index_param.upper(),
            "strategy": "44 MA Rising Stocks (-1.0% to +3.0%)",
            "dist_min": -1.0,
            "dist_max": 3.0,
            "total_scanned": len(universe),
            "counts": {
                "both": len(both_results),
                "daily": len(daily_results),
                "weekly": len(weekly_results),
                "total_qualifying": len(both_results) + len(daily_results) + len(weekly_results),
            },
            "results": {
                "both": both_results,
                "daily": daily_results,
                "weekly": weekly_results,
            }
        }

        _SCAN_44MA_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"44ma_{cache_key}"] = time.time()
        return payload


def run_scan_triangles(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    cache_key = f"{index_param}_{tf}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_TRIANGLES_CACHE, cache_key, f"triangles_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"triangles_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_TRIANGLES_CACHE, cache_key, f"triangles_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        symmetrical_triangles = []
        symm_confirmed = []
        symm_pre = []
        confirmed_breakouts = []
        pre_breakouts = []

        is_weekly = (tf == "weekly")
        # Pure in-memory tight loop (zero ThreadPool/GIL overhead, zero blocking network I/O)
        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            candles = w_candles if is_weekly else d_candles
            if not candles or len(candles) < 25:
                continue
            comp_name = get_company_name(sym)
            symm = strategies.detect_symmetrical_triangle(sym, comp_name, candles, timeframe=tf)

            if symm:
                symmetrical_triangles.append(symm)
                if symm["status"] in ("Confirmed Breakout", "Retest Entry"):
                    symm_confirmed.append(symm)
                    confirmed_breakouts.append(symm)
                elif symm["status"] == "Forming":
                    symm_pre.append(symm)
                    pre_breakouts.append(symm)

        symmetrical_triangles.sort(key=lambda x: (0 if "Breakout" in x["status"] or "Retest" in x["status"] else 1, x["abs_distance"]))
        confirmed_breakouts.sort(key=lambda x: x["abs_distance"])
        pre_breakouts.sort(key=lambda x: x["abs_distance"])

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": tf.capitalize(),
            "total_scanned": len(universe),
            "symmetrical": symmetrical_triangles,
            "symmetrical_confirmed": symm_confirmed,
            "symmetrical_pre": symm_pre,
            "confirmed_breakouts": confirmed_breakouts,
            "pre_breakouts": pre_breakouts,
            "counts": {
                "symmetrical": len(symmetrical_triangles),
                "symmetrical_confirmed": len(symm_confirmed),
                "symmetrical_pre": len(symm_pre),
                "confirmed_breakouts": len(confirmed_breakouts),
                "pre_breakouts": len(pre_breakouts),
                "total_patterns": len(symmetrical_triangles),
            }
        }

        _SCAN_TRIANGLES_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"triangles_{cache_key}"] = time.time()
        return payload


def _run_boundary_pattern_scan(
    cache_dict: Dict[str, dict],
    scan_prefix: str,
    detector_fn: Any,
    index_param: str = "nifty500",
    tf: str = "daily",
    min_bars_req: int = 22,
    force_refresh: bool = False,
) -> dict:
    """Shared cache-backed scanner runner for Ascending Triangle, Falling Wedge, and Downward Channel."""
    tf_norm = "weekly" if tf == "weekly" else "daily"
    cache_key = f"{index_param}_{tf_norm}"
    time_key = f"{scan_prefix}_{cache_key}"
    if not force_refresh:
        cached = _get_cached_scan(cache_dict, cache_key, time_key)
        if cached is not None:
            return cached

    with _get_compute_lock(time_key):
        if not force_refresh:
            cached = _get_cached_scan(cache_dict, cache_key, time_key)
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        all_patterns = []
        confirmed = []
        forming = []

        is_weekly = (tf_norm == "weekly")
        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            candles = w_candles if is_weekly else d_candles
            if not candles or len(candles) < min_bars_req:
                continue
            res = detector_fn(sym, get_company_name(sym), candles, timeframe=tf_norm)
            if res:
                all_patterns.append(res)
                if res["status"] in ("Confirmed Breakout", "Retest Entry"):
                    confirmed.append(res)
                elif res["status"] == "Forming":
                    forming.append(res)

        all_patterns.sort(key=lambda x: (0 if "Breakout" in x["status"] or "Retest" in x["status"] else 1, -x["confidence"], x["abs_distance"]))
        confirmed.sort(key=lambda x: (-x["confidence"], x["abs_distance"]))
        forming.sort(key=lambda x: (-x["confidence"], x["abs_distance"]))

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": tf_norm.capitalize(),
            "total_scanned": len(universe),
            "results": all_patterns,
            "confirmed": confirmed,
            "forming": forming,
            "counts": {
                "total": len(all_patterns),
                "confirmed": len(confirmed),
                "forming": len(forming),
            },
        }
        cache_dict[cache_key] = payload
        _LAST_SCAN_TIME[time_key] = time.time()
        return payload


def run_scan_ascending(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    """Scans for high-conviction Ascending Triangles (flat ceiling + rising higher lows)."""
    return _run_boundary_pattern_scan(
        _SCAN_ASCENDING_CACHE, "ascending", strategies.detect_ascending_triangle,
        index_param=index_param, tf=tf, min_bars_req=22, force_refresh=force_refresh,
    )


def run_scan_falling_wedge(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    """Scans for high-conviction Falling Wedges (StockEdge green converging wedge)."""
    return _run_boundary_pattern_scan(
        _SCAN_FALLING_WEDGE_CACHE, "falling_wedge", strategies.detect_falling_wedge,
        index_param=index_param, tf=tf, min_bars_req=24, force_refresh=force_refresh,
    )


def run_scan_downward_channel(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    """Scans for high-conviction Downward Channels (StockEdge purple parallel falling channel)."""
    return _run_boundary_pattern_scan(
        _SCAN_DOWNWARD_CHANNEL_CACHE, "downward_channel", strategies.detect_downward_channel,
        index_param=index_param, tf=tf, min_bars_req=26, force_refresh=force_refresh,
    )


def run_scan_pole_and_flag(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    cache_key = f"{index_param}_{tf}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_POLEFLAG_CACHE, cache_key, f"poleflag_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"poleflag_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_POLEFLAG_CACHE, cache_key, f"poleflag_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        all_flags = []
        confirmed = []
        pre_breakouts = []

        is_weekly = (tf == "weekly")
        # Pure in-memory tight loop (zero ThreadPool/GIL overhead, zero blocking network I/O)
        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            candles = w_candles if is_weekly else d_candles
            if not candles or len(candles) < 30:
                continue
            comp_name = get_company_name(sym)
            flag = strategies.detect_pole_and_flag(sym, comp_name, candles, timeframe=tf)
            if flag:
                all_flags.append(flag)
                if flag["status"] in ("Pole & Flag Breakout", "Pole & Flag Retest"):
                    confirmed.append(flag)
                elif flag["status"] == "Pole & Flag Forming":
                    pre_breakouts.append(flag)

        all_flags.sort(key=lambda x: (0 if "Breakout" in x["status"] or "Retest" in x["status"] else 1, x["abs_distance"]))
        confirmed.sort(key=lambda x: x["abs_distance"])
        pre_breakouts.sort(key=lambda x: x["abs_distance"])

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": tf.capitalize(),
            "total_scanned": len(universe),
            "results": all_flags,
            "confirmed_breakouts": confirmed,
            "pre_breakouts": pre_breakouts,
            "counts": {
                "total": len(all_flags),
                "confirmed": len(confirmed),
                "pre_breakout": len(pre_breakouts),
            }
        }

        _SCAN_POLEFLAG_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"poleflag_{cache_key}"] = time.time()
        return payload


def run_scan_fib_pullback(
    index_param: str = "nifty500",
    min_price: float = FIB_MIN_PRICE,
    min_avg_vol: int = FIB_MIN_AVG_VOL,
    force_refresh: bool = False,
) -> dict:
    """
    Scans for Daily Uptrend + Bullish Daily Candle (Engulfing / Harami / Strong Green)
    whose next-day price retraces to the previous day green candle's Fib 50%–61.8% zone
    and forms a closed 1H green candle in that area. Returns qualifying stocks only.
    """
    cache_key = f"{index_param}_1h_{min_price}_{min_avg_vol}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_FIB_CACHE, cache_key, f"fib_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"fib_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_FIB_CACHE, cache_key, f"fib_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=False)
        ensure_intraday_universe_cached(universe, force_refresh=force_refresh)

        results = []
        for sym in universe:
            d_candles, _ = get_cached_candles(sym, fetch_if_missing=False)
            h1_candles, _ = get_cached_intraday_candles(sym, fetch_if_missing=False)
            if not d_candles or not h1_candles:
                continue
            setup = strategies.detect_fib_pullback(
                symbol=sym,
                company=get_company_name(sym),
                daily_candles=d_candles,
                hourly_candles=h1_candles,
                min_price=min_price,
                min_avg_vol=min_avg_vol,
            )
            if setup:
                results.append(setup)

        results.sort(key=lambda x: (-x["confidence"], -x["trend_gain_pct"], x["abs_distance"]))

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": "1H",
            "total_scanned": len(universe),
            "results": results,
            "confirmed": results,
            "forming": [],
            "counts": {
                "confirmed": len(results),
                "forming": 0,
                "total": len(results),
            },
        }

        _SCAN_FIB_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"fib_{cache_key}"] = time.time()
        return payload


def run_scan_cup_and_handle(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    tf_norm = "weekly" if tf == "weekly" else "daily"
    cache_key = f"{index_param}_{tf_norm}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_CUP_CACHE, cache_key, f"cup_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"cup_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_CUP_CACHE, cache_key, f"cup_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        confirmed = []
        forming = []
        is_weekly = (tf_norm == "weekly")

        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            candles = w_candles if is_weekly else d_candles
            if not candles:
                continue
            res = strategies.detect_cup_and_handle(sym, get_company_name(sym), candles, timeframe=tf_norm)
            if not res:
                continue
            if res.get("is_confirmed"):
                confirmed.append(res)
            else:
                forming.append(res)

        confirmed.sort(key=lambda x: (-x["confidence"], -x["vol_ratio"], x["abs_distance"]))
        forming.sort(key=lambda x: (-x["confidence"], x["abs_distance"], x["handle_depth_pct"]))

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": tf_norm.capitalize(),
            "total_scanned": len(universe),
            "confirmed": confirmed,
            "forming": forming,
            "counts": {
                "confirmed": len(confirmed),
                "forming": len(forming),
                "total": len(confirmed) + len(forming),
            },
        }
        _SCAN_CUP_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"cup_{cache_key}"] = time.time()
        return payload


def warm_all_scanners():
    """
    Pre-computes and caches all strategy scans in the background.
    Starts with default landing view ('symmetrical' daily) so first paint is instant.
    """
    try:
        run_scan_triangles("nifty500", "daily")
        time.sleep(0.03)
        run_scan_ascending("nifty500", "daily")
        time.sleep(0.03)
        run_scan_falling_wedge("nifty500", "daily")
        time.sleep(0.03)
        run_scan_downward_channel("nifty500", "daily")
        time.sleep(0.03)
        run_scan_44ma("nifty500")
        time.sleep(0.03)
        run_scan_pole_and_flag("nifty500", "daily")
        time.sleep(0.03)
        run_scan_fib_pullback("nifty500")
        time.sleep(0.03)
        run_scan_cup_and_handle("nifty500", "daily")
        time.sleep(0.03)
        run_scan_triangles("nifty500", "weekly")
        time.sleep(0.03)
        run_scan_ascending("nifty500", "weekly")
        time.sleep(0.03)
        run_scan_falling_wedge("nifty500", "weekly")
        time.sleep(0.03)
        run_scan_downward_channel("nifty500", "weekly")
        time.sleep(0.03)
        run_scan_pole_and_flag("nifty500", "weekly")
        time.sleep(0.03)
        run_scan_cup_and_handle("nifty500", "weekly")
        print("All strategy scans pre-computed and cached in memory!")
    except Exception as e:
        print(f"Background pre-scan error: {e}")


@app.route("/api/scanner/44ma")
def api_scanner_44ma():
    index_param = request.args.get("index", "nifty500").lower()
    try:
        min_price = float(request.args.get("min_price", MIN_SCAN_PRICE))
    except ValueError:
        min_price = MIN_SCAN_PRICE

    try:
        min_weekly_vol = int(request.args.get("min_weekly_vol", 0))
    except ValueError:
        min_weekly_vol = 0

    try:
        min_daily_turnover = float(request.args.get("min_turnover", MIN_AVG_DAILY_TURNOVER_INR))
    except ValueError:
        min_daily_turnover = MIN_AVG_DAILY_TURNOVER_INR

    rising_only = request.args.get("rising_only", "1") == "1"
    green_only = request.args.get("green_only", "1") == "1"
    strict_chartink = request.args.get("strict_chartink", "0") == "1"
    force_refresh = request.args.get("refresh") == "1"
    status_filter = request.args.get("statuses", "")

    if force_refresh:
        clear_scan_caches()

    res = run_scan_44ma(
        index_param=index_param,
        min_price=min_price,
        min_weekly_vol=min_weekly_vol,
        min_daily_turnover=min_daily_turnover,
        rising_only=rising_only,
        green_only=green_only,
        strict_chartink=strict_chartink,
        status_filter=status_filter,
        force_refresh=force_refresh,
    )
    return jsonify(res)


@app.route("/api/scanner/triangles")
def api_scanner_triangles():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_triangles(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/ascending")
def api_scanner_ascending():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_ascending(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/falling_wedge")
def api_scanner_falling_wedge():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_falling_wedge(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/downward_channel")
def api_scanner_downward_channel():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_downward_channel(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/pole_and_flag")
def api_scanner_pole_and_flag():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_pole_and_flag(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/fib_pullback")
@app.route("/api/scanner/liquidity")
def api_scanner_fib_pullback():
    index_param = request.args.get("index", "nifty500").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_fib_pullback(index_param=index_param, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/cup_and_handle")
def api_scanner_cup_and_handle():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_cup_and_handle(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/debug/<symbol>")
def api_debug_symbol(symbol: str):
    sym = symbol.upper()
    strategy = request.args.get("strategy", "symmetrical").lower()
    tf = request.args.get("timeframe", "daily").lower().strip()
    is_fib_strat = strategy in ("fib_pullback", "fib", "fib50", "liquidity", "liq", "liquidity_scanner")
    if is_fib_strat:
        tf = "1h"

    d_candles, w_candles = get_cached_candles(sym)
    htf_candles = None
    if tf in ("1h", "4h"):
        h1_c, h4_c = get_cached_intraday_candles(sym)
        candles = h4_c if tf == "4h" else h1_c
        htf_candles = d_candles if tf == "4h" else h4_c
    else:
        candles = w_candles if tf == "weekly" else d_candles

    if not candles or (is_fib_strat and not d_candles):
        return jsonify({"error": f"Candle data not available for symbol {sym}"}), 404

    comp_name = get_company_name(sym)
    diag = strategies.get_strategy_debug(
        sym,
        comp_name,
        candles,
        strategy=strategy,
        timeframe=tf,
        daily_candles=d_candles,
        weekly_candles=w_candles,
        htf_candles=htf_candles,
    )
    return jsonify({
        "symbol": sym,
        "company": comp_name,
        "strategy": strategy,
        "timeframe": tf.upper() if tf in ("1h", "4h") else tf.capitalize(),
        "bars_analyzed": len(candles),
        **diag
    })


def _find_cached_pattern(scan_dict: Optional[dict], list_key: str, sym: str) -> Optional[dict]:
    if not scan_dict:
        return None
    for item in scan_dict.get(list_key, ()):
        if item.get("symbol") == sym:
            return item
    return None


def _find_cached_pattern_any(cache_dict: dict, suffix: str, list_keys: Tuple[str, ...], sym: str) -> Optional[dict]:
    """Looks up a symbol across all cached index buckets for a given timeframe suffix."""
    for ck, scan_dict in list(cache_dict.items()):
        if suffix and not ck.endswith(suffix):
            continue
        if not scan_dict:
            continue
        for lk in list_keys:
            hit = _find_cached_pattern(scan_dict, lk, sym)
            if hit is not None:
                return hit
    return None


def _safe_detect_pattern(detector_fn: Any, sym: str, comp_name: str, *args, **kwargs) -> Optional[dict]:
    try:
        return detector_fn(sym, comp_name, *args, **kwargs)
    except Exception as exc:
        print(f"Chart overlay detector warning ({sym}): {exc}")
        return None


def _to_daily_fib_overlay(fib_pat: Optional[dict], daily_candles: list) -> Optional[dict]:
    """Converts 1H-timestamped Fib overlay lines/markers onto Daily chart dates."""
    if not fib_pat or not daily_candles:
        return fib_pat
    out = dict(fib_pat)
    end_d = str(daily_candles[-1][0])[:10]
    start_d = str(fib_pat.get("prev_day_date") or end_d)[:10]
    if start_d >= end_d and len(daily_candles) >= 2:
        start_d = str(daily_candles[-2][0])[:10]
    if start_d < end_d:
        out["upper_line_points"] = [
            {"time": start_d, "value": fib_pat["fib_50"]},
            {"time": end_d, "value": fib_pat["fib_50"]},
        ]
        out["lower_line_points"] = [
            {"time": start_d, "value": fib_pat["fib_618"]},
            {"time": end_d, "value": fib_pat["fib_618"]},
        ]
    else:
        out["upper_line_points"] = []
        out["lower_line_points"] = []
    markers = []
    if fib_pat.get("prev_day_date"):
        markers.append({
            "time": str(fib_pat["prev_day_date"])[:10],
            "position": "belowBar",
            "color": "#2962ff",
            "shape": "circle",
            "text": fib_pat.get("daily_pattern", "BULLISH").upper(),
        })
    if fib_pat.get("pattern_end_date"):
        markers.append({
            "time": str(fib_pat["pattern_end_date"])[:10],
            "position": "belowBar",
            "color": "#089981",
            "shape": "arrowUp",
            "text": "1H GREEN FIB",
        })
    out["markers"] = markers
    return out


@app.route("/api/chart/<symbol>")
def api_chart(symbol: str):
    """
    Interactive TradingView Lightweight Chart endpoint.
    Optimized for Render Free Tier (0.1 CPU, 512 MB RAM):
      - LRU memory cache (< 1ms on cache hits)
      - Reuses already-computed pattern from scan cache before running geometry
      - Slices only recent bars needed for 120-bar display + 44 MA warmup
    """
    sym = symbol.upper()
    tf_in = request.args.get("tf", "daily").lower().strip()
    strategy = request.args.get("strategy", "").lower().strip()
    is_fib_strat = strategy in ("fib_pullback", "fib", "fib50", "liquidity", "liq", "liquidity_scanner")
    if tf_in in ("1h", "1hr", "60m", "hourly"):
        tf = "1h"
    elif tf_in in ("4h", "4hr", "240m"):
        tf = "4h"
    elif is_fib_strat and tf_in not in ("daily", "weekly"):
        tf = "1h"
    else:
        tf = tf_in

    cache_key = f"{sym}_{tf}_{strategy}"
    with _cache_lock:
        cached_payload = _CHART_CACHE.get(cache_key)
    if cached_payload is not None:
        return jsonify(cached_payload)

    d_candles, w_candles = get_cached_candles(sym)
    h1_c, h4_c = (None, None)
    if tf in ("1h", "4h") or is_fib_strat:
        h1_c, h4_c = get_cached_intraday_candles(sym)
    if tf in ("1h", "4h"):
        candles = h4_c if tf == "4h" else h1_c
    else:
        candles = w_candles if tf == "weekly" else d_candles
    if not candles:
        return jsonify({"error": f"No candle data for {sym}"}), 404

    # Slice 210 display bars on Weekly and 250 on Daily (~1Y, covers 6M–1Y Ascending/Symmetrical wedges), plus MA warmup
    slice_cap = 260 if tf == "weekly" else 310
    disp_cap = 210 if tf == "weekly" else 250
    ma_slice = candles[-slice_cap:] if len(candles) > slice_cap else candles
    closes = [c[4] for c in ma_slice]
    highs = [c[2] for c in ma_slice]
    lows = [c[3] for c in ma_slice]
    ma44_series = strategies.calculate_ma44(closes)
    ma44_high_series = strategies.calculate_ma44_high(highs)

    display_len = min(len(ma_slice), disp_cap)
    offset = len(ma_slice) - display_len

    candle_data = []
    ma_line_data = []
    ma_high_line_data = []

    for i in range(display_len):
        c_idx = offset + i
        c = ma_slice[c_idx]
        t_val = c[0]
        candle_data.append({
            "time": t_val,
            "open": c[1],
            "high": c[2],
            "low": c[3],
            "close": c[4],
            "volume": c[5],
        })
        ma_val = ma44_series[c_idx]
        if ma_val is not None:
            ma_line_data.append({"time": t_val, "value": ma_val})
        ma_high_val = ma44_high_series[c_idx]
        if ma_high_val is not None:
            ma_high_line_data.append({"time": t_val, "value": ma_high_val})

    current_ma = ma44_series[-1]
    current_ma_high = ma44_high_series[-1]
    cmp_price = closes[-1]
    dist_pct = round(((cmp_price - current_ma) / current_ma) * 100, 2) if current_ma else 0.0
    touch = strategies.is_touch(lows[-1], highs[-1], current_ma)
    status_44ma = strategies.get_status(touch, cmp_price, current_ma, dist_pct, cur_low=lows[-1], ma44_high=current_ma_high) or "Outside Band"

    comp_name = get_company_name(sym)

    # Check warm scan cache first (across all cached indices) before falling back to live geometry
    asc = None
    symm = None
    falling_wedge = None
    downward_channel = None
    poleflag = None
    fib_pat = None
    cup = None
    tf_suffix = f"_{tf}"

    if strategy in ("ascending", "asc", "ascending_triangle"):
        asc = _find_cached_pattern_any(_SCAN_ASCENDING_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_ascending_triangle, sym, comp_name, candles, timeframe=tf
        )
    elif strategy in ("symmetrical", "symm"):
        symm = _find_cached_pattern_any(_SCAN_TRIANGLES_CACHE, tf_suffix, ("symmetrical",), sym) or _safe_detect_pattern(
            strategies.detect_symmetrical_triangle, sym, comp_name, candles, timeframe=tf
        )
    elif strategy in ("falling_wedge", "wedge", "fw"):
        falling_wedge = _find_cached_pattern_any(_SCAN_FALLING_WEDGE_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_falling_wedge, sym, comp_name, candles, timeframe=tf
        )
    elif strategy in ("downward_channel", "falling_channel", "rising_channel", "channel", "dc"):
        downward_channel = _find_cached_pattern_any(_SCAN_DOWNWARD_CHANNEL_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_downward_channel, sym, comp_name, candles, timeframe=tf
        )
    elif strategy in ("pole_and_flag", "flag"):
        poleflag = _find_cached_pattern_any(_SCAN_POLEFLAG_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_pole_and_flag, sym, comp_name, candles, timeframe=tf
        )
    elif is_fib_strat:
        raw_fib = _find_cached_pattern_any(_SCAN_FIB_CACHE, "", ("results",), sym)
        if raw_fib is None and d_candles and h1_c:
            raw_fib = _safe_detect_pattern(strategies.detect_fib_pullback, sym, comp_name, d_candles, h1_c)
        fib_pat = _to_daily_fib_overlay(raw_fib, d_candles) if (raw_fib and tf == "daily") else raw_fib
    elif strategy in ("cup_and_handle", "cup", "cuphandle"):
        cup = _find_cached_pattern_any(_SCAN_CUP_CACHE, tf_suffix, ("confirmed", "forming"), sym) or _safe_detect_pattern(
            strategies.detect_cup_and_handle, sym, comp_name, candles, timeframe=tf
        )
    elif strategy in ("44ma", "ma44"):
        pass
    else:
        asc = _find_cached_pattern_any(_SCAN_ASCENDING_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_ascending_triangle, sym, comp_name, candles, timeframe=tf
        )
        symm = _find_cached_pattern_any(_SCAN_TRIANGLES_CACHE, tf_suffix, ("symmetrical",), sym) or _safe_detect_pattern(
            strategies.detect_symmetrical_triangle, sym, comp_name, candles, timeframe=tf
        )
        falling_wedge = _find_cached_pattern_any(_SCAN_FALLING_WEDGE_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_falling_wedge, sym, comp_name, candles, timeframe=tf
        )
        downward_channel = _find_cached_pattern_any(_SCAN_DOWNWARD_CHANNEL_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_downward_channel, sym, comp_name, candles, timeframe=tf
        )
        poleflag = _find_cached_pattern_any(_SCAN_POLEFLAG_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_pole_and_flag, sym, comp_name, candles, timeframe=tf
        )
        if tf == "1h" and d_candles and h1_c:
            fib_pat = _find_cached_pattern_any(_SCAN_FIB_CACHE, "", ("results",), sym) or _safe_detect_pattern(
                strategies.detect_fib_pullback, sym, comp_name, d_candles, h1_c
            )
        cup = _find_cached_pattern_any(_SCAN_CUP_CACHE, tf_suffix, ("confirmed", "forming"), sym) or _safe_detect_pattern(
            strategies.detect_cup_and_handle, sym, comp_name, candles, timeframe=tf
        )

    payload = {
        "symbol": sym,
        "company": comp_name,
        "timeframe": tf,
        "candles": candle_data,
        "ma44_line": ma_line_data,
        "ma44_high_line": ma_high_line_data,
        "current_ma44": current_ma,
        "current_ma44_high": current_ma_high,
        "cmp": cmp_price,
        "status_44ma": status_44ma,
        "distance_pct": dist_pct,
        "ascending_pattern": asc,
        "symmetrical_pattern": symm,
        "falling_wedge_pattern": falling_wedge,
        "downward_channel_pattern": downward_channel,
        "pole_and_flag_pattern": poleflag,
        "fib_pullback_pattern": fib_pat,
        "cup_and_handle_pattern": cup,
    }

    with _cache_lock:
        if len(_CHART_CACHE) >= 150:
            _CHART_CACHE.pop(next(iter(_CHART_CACHE)), None)
        _CHART_CACHE[cache_key] = payload

    return jsonify(payload)


def _export_aggregate_rows(writer, index_param: str, is_formation: bool) -> None:
    """Writes deduplicated Breakout or Formation rows across all active strategies to CSV."""
    writer.writerow([
        "Symbol", "Company", "Matched Strategies", "Primary Strategy", "Timeframe", "CMP",
        "Key Level", "Distance %", "Confidence %", "Status", "Signal Date",
    ])
    strategy_jobs = [
        ("Ascending", "Daily", run_scan_ascending(index_param, "daily"), "forming" if is_formation else "confirmed", "resistance_level"),
        ("Ascending", "Weekly", run_scan_ascending(index_param, "weekly"), "forming" if is_formation else "confirmed", "resistance_level"),
        ("Symmetrical", "Daily", run_scan_triangles(index_param, "daily"), "symmetrical_pre" if is_formation else "symmetrical_confirmed", "resistance_level"),
        ("Symmetrical", "Weekly", run_scan_triangles(index_param, "weekly"), "symmetrical_pre" if is_formation else "symmetrical_confirmed", "resistance_level"),
        ("Falling Wedge", "Daily", run_scan_falling_wedge(index_param, "daily"), "forming" if is_formation else "confirmed", "resistance_level"),
        ("Falling Wedge", "Weekly", run_scan_falling_wedge(index_param, "weekly"), "forming" if is_formation else "confirmed", "resistance_level"),
        ("Downward Channel", "Daily", run_scan_downward_channel(index_param, "daily"), "forming" if is_formation else "confirmed", "resistance_level"),
        ("Downward Channel", "Weekly", run_scan_downward_channel(index_param, "weekly"), "forming" if is_formation else "confirmed", "resistance_level"),
        ("Cup & Handle", "Daily", run_scan_cup_and_handle(index_param, "daily"), "forming" if is_formation else "confirmed", "rim_level"),
        ("Cup & Handle", "Weekly", run_scan_cup_and_handle(index_param, "weekly"), "forming" if is_formation else "confirmed", "rim_level"),
        ("Pole & Flag", "Daily", run_scan_pole_and_flag(index_param, "daily"), "pre_breakouts" if is_formation else "confirmed_breakouts", "resistance_level"),
        ("Pole & Flag", "Weekly", run_scan_pole_and_flag(index_param, "weekly"), "pre_breakouts" if is_formation else "confirmed_breakouts", "resistance_level"),
    ]
    if not is_formation:
        strategy_jobs.append(("Bullish Fib (1H)", "1H", run_scan_fib_pullback(index_param), "results", "fib_50"))

    grouped: Dict[str, dict] = {}

    def _add_match(sym: str, company: str, strat_label: str, tf_label: str, cmp_val: Any, key_level: Any, dist_pct: Any, conf: Any, status: str, sig_date: str):
        if not sym:
            return
        tag = f"{strat_label} ({tf_label})"
        entry = grouped.get(sym)
        score = float(conf if conf not in ("", None) else (72 if strat_label == "44 MA" else 75))
        if entry is None:
            grouped[sym] = {
                "symbol": sym,
                "company": company,
                "tags": [tag],
                "primary_strategy": strat_label,
                "primary_tf": tf_label,
                "cmp": cmp_val,
                "key_level": key_level,
                "distance_pct": dist_pct,
                "confidence": conf,
                "status": status,
                "sig_date": sig_date,
                "_score": score,
            }
        else:
            if tag not in entry["tags"]:
                entry["tags"].append(tag)
            if score > entry["_score"]:
                entry.update({
                    "primary_strategy": strat_label,
                    "primary_tf": tf_label,
                    "cmp": cmp_val,
                    "key_level": key_level,
                    "distance_pct": dist_pct,
                    "confidence": conf,
                    "status": status,
                    "sig_date": sig_date,
                    "_score": score,
                })

    for strat_label, tf_label, res, list_key, level_key in strategy_jobs:
        for row in res.get(list_key, []):
            _add_match(
                row.get("symbol", ""),
                row.get("company", ""),
                strat_label,
                tf_label,
                row.get("cmp", ""),
                row.get(level_key, ""),
                row.get("distance_pct", 0),
                row.get("confidence", ""),
                row.get("status", ""),
                row.get("breakout_date") or row.get("pattern_end_date", ""),
            )

    # Include rising & green 44 MA stocks split by status (Above = active bounce, Touching / Near Below = forming)
    res_ma = run_scan_44ma(index_param=index_param, rising_only=True, green_only=True).get("results", {})
    for tf_bucket in ("daily", "weekly"):
        items = list(res_ma.get(tf_bucket, []))
        for b_item in res_ma.get("both", []):
            sub = b_item.get(f"{tf_bucket}_data")
            if sub:
                items.append({**b_item, **sub})
        for row in items:
            stat = row.get("status", "")
            is_form_ma = ("Touching" in stat or "Near Below" in stat)
            if is_form_ma != is_formation:
                continue
            _add_match(
                row.get("symbol", ""),
                row.get("company", ""),
                "44 MA",
                tf_bucket.capitalize(),
                row.get("cmp", ""),
                row.get("ma44", ""),
                row.get("distance_pct", 0),
                row.get("confidence", ""),
                stat,
                "",
            )

    for entry in sorted(grouped.values(), key=lambda x: (-len(x["tags"]), -x["_score"], x["symbol"])):
        conf_str = f"{entry['confidence']}%" if entry["confidence"] not in ("", None) else ""
        writer.writerow([
            entry["symbol"],
            entry["company"],
            " | ".join(entry["tags"]),
            entry["primary_strategy"],
            entry["primary_tf"],
            entry["cmp"],
            entry["key_level"],
            f"{entry['distance_pct']}%",
            conf_str,
            entry["status"],
            entry["sig_date"],
        ])


def _write_boundary_pattern_csv(writer: Any, rows: list) -> None:
    """Shared CSV writer for Ascending Triangle, Falling Wedge, Downward Channel, and Symmetrical exports."""
    writer.writerow(["Symbol", "Company", "Pattern", "Timeframe", "CMP", "Resistance", "Support", "Formation Bars", "Touches", "Status"])
    for item in rows:
        writer.writerow([
            item["symbol"], item["company"], item["pattern"], item["timeframe"],
            item["cmp"], item["resistance_level"], item["support_level"],
            item.get("pattern_bars", ""), item.get("touches", 2), item["status"],
        ])


@app.route("/api/export/csv")
def api_export_csv():
    tab = request.args.get("tab", "symmetrical_confirmed").lower()
    index_param = request.args.get("index", "nifty500").lower()
    universe = get_universe(index_param)
    ensure_universe_cached(universe)

    output = io.StringIO()
    writer = csv.writer(output)

    # Aggregated Breakout / Formation CSV across all strategies
    if "all_breakouts" in tab or "all_formations" in tab:
        is_form = "all_formations" in tab
        _export_aggregate_rows(writer, index_param, is_form)
        prefix = "All_Formations" if is_form else "All_Breakouts"
        filename = f"{prefix}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # Cup & Handle export
    if "cup" in tab:
        is_weekly = "weekly" in tab
        tf_str = "weekly" if is_weekly else "daily"
        res_cup = run_scan_cup_and_handle(index_param=index_param, tf=tf_str)
        writer.writerow([
            "Symbol", "Company", "Timeframe", "CMP", "Rim Level", "Cup Bottom",
            "Handle Low", "Cup Depth %", "Handle Depth %", "Cup Bars", "Handle Bars",
            "Vol Ratio", "Confidence", "Status", "Signal Date",
        ])
        for row in res_cup.get("confirmed", []) + res_cup.get("forming", []):
            writer.writerow([
                row["symbol"], row["company"], row["timeframe"], row["cmp"],
                row["rim_level"], row["cup_bottom"], row["handle_low"],
                f"{row['cup_depth_pct']}%", f"{row['handle_depth_pct']}%",
                row["cup_bars"], row["handle_bars"], f"{row.get('vol_ratio', 1.0)}x",
                f"{row['confidence']}%", row["status"],
                row.get("breakout_date") or row.get("pattern_end_date", ""),
            ])
        filename = f"Cup_Handle_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # Bullish Fib 50%–61.8% (1H) export
    if "fib" in tab or "liquidity" in tab:
        fib_res = run_scan_fib_pullback(index_param=index_param)
        writer.writerow([
            "Symbol", "Company", "Daily Pattern", "Timeframe", "CMP",
            "Fib 50%", "Fib 61.8%", "Prev Day Low", "Prev Day High",
            "1H Trigger Close", "Confidence", "Status", "1H Signal Time",
        ])
        for row in fib_res.get("results", []):
            writer.writerow([
                row["symbol"], row["company"], row.get("daily_pattern", ""), row["timeframe"],
                row["cmp"], row.get("fib_50", ""), row.get("fib_618", ""),
                row.get("prev_day_low", ""), row.get("prev_day_high", ""),
                row.get("trigger_close", ""), f"{row.get('confidence', 0)}%",
                row.get("status", ""), row.get("trigger_time") or row.get("breakout_date", ""),
            ])
        filename = f"Bullish_Fib_1H_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # Pole and Flag export (cache-backed for Render speed)
    if "pole" in tab or "flag" in tab:
        is_weekly = "weekly" in tab
        tf_str = "weekly" if is_weekly else "daily"
        res_flag = run_scan_pole_and_flag(index_param=index_param, tf=tf_str)
        writer.writerow(["Symbol", "Company", "Pattern", "Timeframe", "CMP", "Upper Level", "Lower Level", "Formation Bars", "Status", "Pole Rise %", "Pole Height"])
        for flag in res_flag.get("confirmed_breakouts", []) + res_flag.get("pre_breakouts", []):
            writer.writerow([
                flag["symbol"], flag["company"], flag["pattern"], flag["timeframe"],
                flag["cmp"], flag["resistance_level"], flag["support_level"],
                flag.get("pattern_bars", ""), flag["status"], f"{flag['pole_rise_pct']}%", flag["pole_height"]
            ])
        filename = f"PoleFlag_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # Geometric pattern exports (Ascending, Falling Wedge, Downward Channel, Symmetrical - cache-backed)
    if "falling_wedge" in tab or "wedge" in tab:
        tf_str = "weekly" if "weekly" in tab else "daily"
        res_fw = run_scan_falling_wedge(index_param=index_param, tf=tf_str)
        _write_boundary_pattern_csv(writer, res_fw.get("confirmed", []) + res_fw.get("forming", []))
        filename = f"Falling_Wedges_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    if "downward_channel" in tab or "channel" in tab:
        tf_str = "weekly" if "weekly" in tab else "daily"
        res_dc = run_scan_downward_channel(index_param=index_param, tf=tf_str)
        _write_boundary_pattern_csv(writer, res_dc.get("confirmed", []) + res_dc.get("forming", []))
        filename = f"Downward_Channels_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    if "asc" in tab or "ascending" in tab:
        tf_str = "weekly" if "weekly" in tab else "daily"
        res_asc = run_scan_ascending(index_param=index_param, tf=tf_str)
        _write_boundary_pattern_csv(writer, res_asc.get("confirmed", []) + res_asc.get("forming", []))
        filename = f"Ascending_Triangles_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    if any(k in tab for k in ["symmetrical", "symm", "triangle"]):
        tf_str = "weekly" if "weekly" in tab else "daily"
        res_tri = run_scan_triangles(index_param=index_param, tf=tf_str)
        _write_boundary_pattern_csv(writer, res_tri.get("confirmed_breakouts", []) + res_tri.get("pre_breakouts", []))
        filename = f"Symmetrical_Triangles_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # 44 MA export (-1% to +3% band, cache-backed rising MA & green candle results)
    writer.writerow(["Symbol", "Company", "CMP", "44 MA", "Distance %", "Status", "Day Change %", "Volume", "Timeframe", "Stop Loss", "Target", "R:R"])
    res_ma = run_scan_44ma(index_param=index_param, rising_only=True, green_only=True).get("results", {})
    both_list = res_ma.get("both", [])
    if tab == "daily":
        export_rows = []
        for item in both_list:
            sub = item.get("daily_data")
            if sub:
                export_rows.append({**item, **sub, "timeframe": item["timeframe"]})
        export_rows.extend(res_ma.get("daily", []))
    elif tab == "weekly":
        export_rows = []
        for item in both_list:
            sub = item.get("weekly_data")
            if sub:
                export_rows.append({**item, **sub, "timeframe": item["timeframe"]})
        export_rows.extend(res_ma.get("weekly", []))
    else:
        export_rows = list(both_list) + list(res_ma.get("daily", [])) + list(res_ma.get("weekly", []))

    export_rows.sort(key=lambda x: x.get("abs_distance", 0))
    for row in export_rows:
        writer.writerow([
            row["symbol"], row["company"], row["cmp"], row["ma44"],
            f"{row['distance_pct']}%", row["status"], f"{row['day_change_pct']}%",
            row["volume"], row["timeframe"],
            row.get("stop_loss", ""), row.get("target", ""), row.get("risk_reward", ""),
        ])

    filename = f"44MA_Scanner_{index_param}_{tab}_{dt.date.today().strftime('%Y%m%d')}.csv"
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})


# Start background warmup & periodic refresh ONLY after all functions and caches are defined
threading.Thread(target=background_cache_warmup, daemon=True).start()
threading.Thread(target=_background_scan_loop, daemon=True).start()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"\n=======================================================")
    print(f"  Stock Screener Active at http://0.0.0.0:{port}")
    print(f"=======================================================\n")
    app.run(host="0.0.0.0", port=port, debug=False)
