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
      * Symmetrical Triangle (Body-Anchored Coil Breakout)
      * Bull Pole & Flag (Daily & Weekly)
      * Cup & Handle (Textbook U-Shaped Bowl + Shallow Handle)
      * Uptrend Pause (3+ Bar Tight Consolidation)
      * 52-Week High Consolidation & Breakout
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
    LIQ_MIN_AVG_TRADED_VALUE_20D,
    LIQ_MIN_PRICE,
    LIQ_MIN_RR,
)
from patterns.liquidity_signals import LiquiditySignalManager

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
LIQUIDITY_SIGNALS_FILE = os.path.join(PERSISTENT_DIR, "liquidity_signals.json")
_liquidity_signal_manager = LiquiditySignalManager(storage_path=LIQUIDITY_SIGNALS_FILE, persist=True)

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

_daily_cache: Dict[str, list] = {}
_weekly_cache: Dict[str, list] = {}
_h1_cache: Dict[str, list] = {}
_h4_cache: Dict[str, list] = {}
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

_http_session = requests.Session()
_adapter = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=1)
_http_session.mount("https://", _adapter)
_http_session.mount("http://", _adapter)
_http_session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json",
})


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
            with _cache_lock:
                _daily_cache.update({sym: c for sym, c in daily_data.items() if c})
                _weekly_cache.update({sym: c for sym, c in weekly_data.items() if c})
                _h1_cache.update({sym: c for sym, c in h1_data.items() if c})
                _h4_cache.update({sym: c for sym, c in h4_data.items() if c})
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
                    _daily_cache[sym] = val.get("daily", [])
                    _weekly_cache[sym] = val.get("weekly", [])
                    if val.get("h1"):
                        _h1_cache[sym] = val.get("h1", [])
                    if val.get("h4"):
                        _h4_cache[sym] = val.get("h4", [])
            print(f"Loaded {len(_daily_cache)} symbols from JSON cache.")
        except Exception as e:
            print(f"Warning: Could not load disk cache: {e}")


def _do_save_disk_cache():
    try:
        with _cache_lock:
            data = {
                "date": dt.date.today().isoformat(),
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


def get_current_ist_time() -> dt.datetime:
    utc = dt.datetime.now(dt.timezone.utc)
    return utc + dt.timedelta(hours=5, minutes=30)


def is_after_4pm_ist() -> bool:
    ist = get_current_ist_time()
    return ist.hour >= 16


def fetch_stock_candles_yf(symbol: str) -> tuple:
    """
    Fetches daily and weekly candles for an NSE stock via Yahoo Finance direct v8 API.
    Uses range=2y for fast download and sub-second weekly resampling.
    """
    sym_upper = symbol.upper()
    mapped_sym = SYMBOL_MAP.get(sym_upper, sym_upper)
    ticker_sym = f"{mapped_sym}.NS"
    host = "query2.finance.yahoo.com" if (hash(sym_upper) % 2 == 0) else "query1.finance.yahoo.com"
    url = f"https://{host}/v8/finance/chart/{ticker_sym}?range=2y&interval=1d"

    try:
        resp = _http_session.get(url, timeout=4)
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
                for ts, o, h, l, c, v in zip(timestamps, opens, highs, lows, closes, volumes):
                    if o is None or h is None or l is None or c is None:
                        continue
                    d_str = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
                    daily.append([
                        d_str,
                        round(float(o), 2),
                        round(float(h), 2),
                        round(float(l), 2),
                        round(float(c), 2),
                        int(v or 0)
                    ])
                if len(daily) >= 45:
                    weekly = resample_to_weekly(daily)
                    return daily, weekly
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
        return None, None

    d_candles, w_candles = fetch_stock_candles_yf(sym)
    if d_candles and w_candles:
        with _cache_lock:
            _daily_cache[sym] = d_candles
            _weekly_cache[sym] = w_candles
    else:
        _failed_symbols.add(sym)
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
                    h4 = resample_to_4h(h1)
                    return h1, h4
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
        return None, None

    h1_candles, h4_candles = fetch_stock_intraday_yf(sym)
    if h1_candles and h4_candles:
        with _cache_lock:
            _h1_cache[sym] = h1_candles
            _h4_cache[sym] = h4_candles
    else:
        _intraday_failed_symbols.add(sym)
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
                if h1_candles and h4_candles:
                    with _cache_lock:
                        _h1_cache[s] = h1_candles
                        _h4_cache[s] = h4_candles
                    new_count += 1
                else:
                    _intraday_failed_symbols.add(s)
            except Exception:
                pass
    return new_count


def ensure_intraday_universe_cached(
    universe: List[str],
    force_refresh: bool = False,
    max_workers: int = 16,
    on_complete: Optional[Any] = None,
) -> None:
    """Non-blocking background fetcher populating 1H and 4H intraday caches."""
    global _bg_intraday_active

    if force_refresh:
        with _intraday_batch_lock:
            _intraday_failed_symbols.clear()
            symbols_to_fetch = list(universe)
    else:
        with _cache_lock:
            symbols_to_fetch = [
                s for s in universe
                if (s not in _h1_cache or s not in _h4_cache) and (s not in _intraday_failed_symbols)
            ]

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
                        _SCAN_LIQUIDITY_CACHE.clear()
                        _CHART_CACHE.clear()

                    for i in range(0, len(rest), 100):
                        chunk = rest[i:i + 100]
                        new_chunk = _fetch_intraday_batch(chunk, max_workers=max_workers)
                        total_new += new_chunk
                        if new_chunk > 0:
                            _SCAN_LIQUIDITY_CACHE.clear()
                            _CHART_CACHE.clear()

                    if total_new > 0:
                        _SCAN_LIQUIDITY_CACHE.clear()
                        _CHART_CACHE.clear()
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
            _SCAN_LIQUIDITY_CACHE.clear()
            _CHART_CACHE.clear()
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
                if d_candles and w_candles:
                    with _cache_lock:
                        _daily_cache[s] = d_candles
                        _weekly_cache[s] = w_candles
                    new_count += 1
                else:
                    _failed_symbols.add(s)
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
    Ensures the given universe is cached.
    Non-blocking for normal scans: prioritizes the top 50 liquid stocks first
    and streams remaining symbols in chunks so UI results appear within seconds.
    """
    global _bg_fetch_active

    if force_refresh:
        with _batch_lock:
            _failed_symbols.clear()
            symbols_to_fetch = list(universe)
    else:
        with _cache_lock:
            symbols_to_fetch = [
                s for s in universe
                if (s not in _daily_cache or s not in _weekly_cache) and (s not in _failed_symbols)
            ]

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
                        if new_chunk > 0:
                            clear_scan_caches()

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
        ensure_universe_cached(UNIVERSE_NIFTY500, force_refresh=False)
        ensure_intraday_universe_cached(
            UNIVERSE_NIFTY500,
            force_refresh=False,
            on_complete=lambda: (run_scan_liquidity("nifty500", "1h"), run_scan_liquidity("nifty500", "4h")),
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
                on_complete=lambda: (run_scan_liquidity("nifty500", "1h"), run_scan_liquidity("nifty500", "4h")),
            ),
        ),
    )


def _background_scan_loop():
    while True:
        time.sleep(600)  # Refresh scan cache every 10 minutes in background
        try:
            warm_all_scanners()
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
_SCAN_TRIANGLES_CACHE: Dict[str, dict] = {}
_SCAN_POLEFLAG_CACHE: Dict[str, dict] = {}
_SCAN_LIQUIDITY_CACHE: Dict[str, dict] = {}
_SCAN_HIGH52_CACHE: Dict[str, dict] = {}
_SCAN_CUP_CACHE: Dict[str, dict] = {}
_SCAN_PAUSE_CACHE: Dict[str, dict] = {}
_SCAN_TRENDLINE_CACHE: Dict[str, dict] = {}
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


def clear_scan_caches():
    _SCAN_44MA_CACHE.clear()
    _SCAN_TRIANGLES_CACHE.clear()
    _SCAN_POLEFLAG_CACHE.clear()
    _SCAN_LIQUIDITY_CACHE.clear()
    _SCAN_HIGH52_CACHE.clear()
    _SCAN_CUP_CACHE.clear()
    _SCAN_PAUSE_CACHE.clear()
    _SCAN_TRENDLINE_CACHE.clear()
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
    min_price: float = 0.0,
    min_weekly_vol: int = 100000,
    rising_only: bool = False,
    green_only: bool = False,
    strict_chartink: bool = False,
    status_filter: str = "",
    force_refresh: bool = False,
) -> dict:
    allowed_statuses = [s.strip().lower() for s in status_filter.split(",") if s.strip()] if status_filter else []
    cache_key = f"{index_param}_{min_price}_{min_weekly_vol}_{rising_only}_{green_only}_{strict_chartink}_{status_filter}"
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


def run_scan_liquidity(
    index_param: str = "nifty500",
    tf: str = "1h",
    min_price: float = LIQ_MIN_PRICE,
    min_avg_tv: float = LIQ_MIN_AVG_TRADED_VALUE_20D,
    min_rr: float = LIQ_MIN_RR,
    force_refresh: bool = False,
) -> dict:
    tf_lower = tf.lower().strip()
    tf_norm = "4h" if tf_lower in ("4h", "4hr", "240m") else "1h"
    cache_key = f"{index_param}_{tf_norm}_{min_price}_{min_avg_tv}_{min_rr}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_LIQUIDITY_CACHE, cache_key, f"liquidity_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"liquidity_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_LIQUIDITY_CACHE, cache_key, f"liquidity_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=False)
        ensure_intraday_universe_cached(universe, force_refresh=force_refresh)

        confirmed_buys = []
        pre_setups = []
        all_setups = []
        candle_map: Dict[str, list] = {}
        is_4h = (tf_norm == "4h")

        for sym in universe:
            d_candles, _ = get_cached_candles(sym, fetch_if_missing=False)
            h1_candles, h4_candles = get_cached_intraday_candles(sym, fetch_if_missing=False)
            candles = h4_candles if is_4h else h1_candles
            if not candles:
                continue
            candle_map[sym] = candles
            htf_c = d_candles if is_4h else h4_candles
            setup = strategies.detect_liquidity_setup(
                symbol=sym,
                company=get_company_name(sym),
                candles=candles,
                htf_candles=htf_c,
                timeframe=tf_norm,
                daily_candles_for_filter=d_candles,
                min_price=min_price,
                min_avg_traded_value=min_avg_tv,
                min_rr=min_rr,
            )
            if not setup:
                continue
            all_setups.append(setup)
            if setup["stage"] == "CONFIRMED BUY":
                confirmed_buys.append(setup)
            else:
                pre_setups.append(setup)

        lifecycle = _liquidity_signal_manager.reconcile_scan(
            timeframe=tf_norm,
            detected_setups=all_setups,
            candle_map=candle_map,
            scanned_symbols=set(universe),
        )
        snapshot = _liquidity_signal_manager.get_snapshot(timeframe=tf_norm, limit=40)

        pre_rank = {
            "Bullish Setup Developing": 0,
            "Liquidity Swept – Awaiting Confirmation": 1,
            "Potential Liquidity Sweep": 2,
            "Approaching Liquidity": 3,
            "Liquidity Identified": 4,
        }
        confirmed_buys.sort(key=lambda x: (-x["confidence"], -x["rr_ratio"], x["abs_distance"]))
        pre_setups.sort(key=lambda x: (pre_rank.get(x["status"], 9), -x["confidence"], x["abs_distance"]))

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": tf_norm.upper(),
            "total_scanned": len(universe),
            "filters": {
                "min_price": min_price,
                "min_avg_traded_value_cr": round(min_avg_tv / 1e7, 2),
                "min_rr": min_rr,
            },
            "confirmed_buys": confirmed_buys,
            "pre_setups": pre_setups,
            "new_alerts": lifecycle["new_alerts"],
            "alerts": snapshot["alerts"],
            "signal_history": snapshot["history"],
            "counts": {
                "confirmed": len(confirmed_buys),
                "pre_setup": len(pre_setups),
                "total": len(confirmed_buys) + len(pre_setups),
                "promoted": sum(1 for x in confirmed_buys if x.get("promoted_from_presetup")),
                "alerts": len(snapshot["alerts"]),
                "history": len(snapshot["history"]),
            },
        }

        _SCAN_LIQUIDITY_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"liquidity_{cache_key}"] = time.time()
        return payload


def run_scan_high52(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    tf_norm = "weekly" if tf == "weekly" else "daily"
    cache_key = f"{index_param}_{tf_norm}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_HIGH52_CACHE, cache_key, f"high52_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"high52_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_HIGH52_CACHE, cache_key, f"high52_{cache_key}")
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
            res = strategies.detect_high_52w(sym, get_company_name(sym), candles, timeframe=tf_norm)
            if not res:
                continue
            if res.get("is_confirmed"):
                confirmed.append(res)
            else:
                forming.append(res)

        confirmed.sort(key=lambda x: (-x["distance_pct"], -x["vol_ratio"]))
        forming.sort(key=lambda x: (x["abs_distance"], -x["vol_ratio"]))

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
        _SCAN_HIGH52_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"high52_{cache_key}"] = time.time()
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


def run_scan_uptrend_pause(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    tf_norm = "weekly" if tf == "weekly" else "daily"
    cache_key = f"{index_param}_{tf_norm}"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_PAUSE_CACHE, cache_key, f"pause_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"pause_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_PAUSE_CACHE, cache_key, f"pause_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        results = []
        is_weekly = (tf_norm == "weekly")

        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            candles = w_candles if is_weekly else d_candles
            if not candles:
                continue
            res = strategies.detect_uptrend_pause(sym, get_company_name(sym), candles, timeframe=tf_norm)
            if res:
                results.append(res)

        results.sort(key=lambda x: (-x["confidence"], x["pause_range_pct"], -x["trend_gain_pct"]))

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": tf_norm.capitalize(),
            "total_scanned": len(universe),
            "results": results,
            "counts": {
                "total": len(results),
            },
        }
        _SCAN_PAUSE_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"pause_{cache_key}"] = time.time()
        return payload


def run_scan_trendline_breakout(
    index_param: str = "nifty500",
    force_refresh: bool = False,
) -> dict:
    """Strictly Weekly-only scanner for strong-body descending Trendline Breakouts & Retests."""
    cache_key = f"{index_param}_weekly"
    if not force_refresh:
        cached = _get_cached_scan(_SCAN_TRENDLINE_CACHE, cache_key, f"trendline_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"trendline_{cache_key}"):
        if not force_refresh:
            cached = _get_cached_scan(_SCAN_TRENDLINE_CACHE, cache_key, f"trendline_{cache_key}")
            if cached is not None:
                return cached

        universe = get_universe(index_param)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        confirmed = []
        forming = []

        for sym in universe:
            _, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            if not w_candles:
                continue
            res = strategies.detect_trendline_breakout(sym, get_company_name(sym), w_candles, timeframe="weekly")
            if not res:
                continue
            if res.get("is_confirmed"):
                confirmed.append(res)
            else:
                forming.append(res)

        confirmed.sort(key=lambda x: (-x["touches"], -x["confidence"], x["abs_distance"]))
        forming.sort(key=lambda x: (-x["touches"], -x["confidence"], x["abs_distance"]))

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "timeframe": "Weekly",
            "total_scanned": len(universe),
            "confirmed": confirmed,
            "forming": forming,
            "counts": {
                "confirmed": len(confirmed),
                "forming": len(forming),
                "total": len(confirmed) + len(forming),
            },
        }
        _SCAN_TRENDLINE_CACHE[cache_key] = payload
        _LAST_SCAN_TIME[f"trendline_{cache_key}"] = time.time()
        return payload


def warm_all_scanners():
    """
    Pre-computes and caches all strategy scans in the background.
    Starts with default landing view ('symmetrical' daily) so first paint is instant.
    """
    try:
        run_scan_triangles("nifty500", "daily")
        run_scan_44ma("nifty500")
        run_scan_pole_and_flag("nifty500", "daily")
        run_scan_liquidity("nifty500", "1h")
        run_scan_high52("nifty500", "daily")
        run_scan_cup_and_handle("nifty500", "daily")
        run_scan_uptrend_pause("nifty500", "daily")
        run_scan_triangles("nifty500", "weekly")
        run_scan_pole_and_flag("nifty500", "weekly")
        run_scan_liquidity("nifty500", "4h")
        run_scan_high52("nifty500", "weekly")
        run_scan_cup_and_handle("nifty500", "weekly")
        run_scan_uptrend_pause("nifty500", "weekly")
        run_scan_trendline_breakout("nifty500")
        print("All strategy scans pre-computed and cached in memory!")
    except Exception as e:
        print(f"Background pre-scan error: {e}")


@app.route("/api/scanner/44ma")
def api_scanner_44ma():
    index_param = request.args.get("index", "nifty500").lower()
    try:
        min_price = float(request.args.get("min_price", 0.0))
    except ValueError:
        min_price = 0.0

    try:
        min_weekly_vol = int(request.args.get("min_weekly_vol", 100000))
    except ValueError:
        min_weekly_vol = 100000

    rising_only = request.args.get("rising_only", "0") == "1"
    green_only = request.args.get("green_only", "0") == "1"
    strict_chartink = request.args.get("strict_chartink", "0") == "1"
    force_refresh = request.args.get("refresh") == "1"
    status_filter = request.args.get("statuses", "")

    if force_refresh:
        clear_scan_caches()

    res = run_scan_44ma(
        index_param=index_param,
        min_price=min_price,
        min_weekly_vol=min_weekly_vol,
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


@app.route("/api/scanner/pole_and_flag")
def api_scanner_pole_and_flag():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_pole_and_flag(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/liquidity")
def api_scanner_liquidity():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "1h").lower()
    force_refresh = request.args.get("refresh") == "1"
    try:
        min_price = float(request.args.get("min_price", LIQ_MIN_PRICE))
    except ValueError:
        min_price = LIQ_MIN_PRICE
    try:
        min_avg_tv_cr = float(request.args.get("min_avg_tv_cr", LIQ_MIN_AVG_TRADED_VALUE_20D / 1e7))
    except ValueError:
        min_avg_tv_cr = LIQ_MIN_AVG_TRADED_VALUE_20D / 1e7
    try:
        min_rr = float(request.args.get("min_rr", LIQ_MIN_RR))
    except ValueError:
        min_rr = LIQ_MIN_RR

    if force_refresh:
        clear_scan_caches()

    res = run_scan_liquidity(
        index_param=index_param,
        tf=tf,
        min_price=min_price,
        min_avg_tv=min_avg_tv_cr * 1e7,
        min_rr=min_rr,
        force_refresh=force_refresh,
    )
    return jsonify(res)


@app.route("/api/scanner/high52")
def api_scanner_high52():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_high52(index_param=index_param, tf=tf, force_refresh=force_refresh)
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


@app.route("/api/scanner/uptrend_pause")
def api_scanner_uptrend_pause():
    index_param = request.args.get("index", "nifty500").lower()
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_uptrend_pause(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/trendline_breakout")
def api_scanner_trendline_breakout():
    """Strictly Weekly-only Trendline Breakout scanner endpoint (Daily is excluded)."""
    index_param = request.args.get("index", "nifty500").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_trendline_breakout(index_param=index_param, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/debug/<symbol>")
def api_debug_symbol(symbol: str):
    sym = symbol.upper()
    strategy = request.args.get("strategy", "symmetrical").lower()
    tf = request.args.get("timeframe", "daily").lower().strip()
    if strategy in ("trendline_breakout", "trendline", "tl_breakout"):
        tf = "weekly"
    elif strategy in ("liquidity", "liq", "liquidity_scanner"):
        tf = "4h" if tf in ("4h", "4hr", "240m") else "1h"

    d_candles, w_candles = get_cached_candles(sym)
    htf_candles = None
    if tf in ("1h", "4h"):
        h1_c, h4_c = get_cached_intraday_candles(sym)
        candles = h4_c if tf == "4h" else h1_c
        htf_candles = d_candles if tf == "4h" else h4_c
    else:
        candles = w_candles if tf == "weekly" else d_candles

    if not candles:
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
    if strategy in ("trendline_breakout", "trendline", "tl_breakout"):
        tf = "weekly"
    elif tf_in in ("1h", "1hr", "60m", "hourly"):
        tf = "1h"
    elif tf_in in ("4h", "4hr", "240m"):
        tf = "4h"
    elif strategy in ("liquidity", "liq", "liquidity_scanner") and tf_in not in ("daily", "weekly"):
        tf = "1h"
    else:
        tf = tf_in

    cache_key = f"{sym}_{tf}_{strategy}"
    if cache_key in _CHART_CACHE:
        return jsonify(_CHART_CACHE[cache_key])

    d_candles, w_candles = get_cached_candles(sym)
    h1_c, h4_c = (None, None)
    if tf in ("1h", "4h"):
        h1_c, h4_c = get_cached_intraday_candles(sym)
        candles = h4_c if tf == "4h" else h1_c
    else:
        candles = w_candles if tf == "weekly" else d_candles
    if not candles:
        return jsonify({"error": f"No candle data for {sym}"}), 404

    # Slice 210 display bars on Weekly (covers multi-year Trendlines) and 150 on Daily, plus MA warmup
    slice_cap = 260 if tf == "weekly" else 210
    disp_cap = 210 if tf == "weekly" else 150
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

    # Check warm scan cache first before doing extra geometry calculation
    symm = None
    poleflag = None
    liq = None
    high52 = None
    cup = None
    pause_pat = None
    tl_pat = None

    tri_cached = _SCAN_TRIANGLES_CACHE.get(f"nifty500_{tf}") or next(
        (v for k, v in _SCAN_TRIANGLES_CACHE.items() if k.endswith(f"_{tf}")), None
    )
    flag_cached = _SCAN_POLEFLAG_CACHE.get(f"nifty500_{tf}") or next(
        (v for k, v in _SCAN_POLEFLAG_CACHE.items() if k.endswith(f"_{tf}")), None
    )
    liq_cached = _SCAN_LIQUIDITY_CACHE.get(
        f"nifty500_{tf}_{LIQ_MIN_PRICE}_{LIQ_MIN_AVG_TRADED_VALUE_20D}_{LIQ_MIN_RR}"
    ) or next(
        (v for k, v in _SCAN_LIQUIDITY_CACHE.items() if f"_{tf}_" in k), None
    )
    high52_cached = _SCAN_HIGH52_CACHE.get(f"nifty500_{tf}") or next(
        (v for k, v in _SCAN_HIGH52_CACHE.items() if k.endswith(f"_{tf}")), None
    )
    cup_cached = _SCAN_CUP_CACHE.get(f"nifty500_{tf}") or next(
        (v for k, v in _SCAN_CUP_CACHE.items() if k.endswith(f"_{tf}")), None
    )
    pause_cached = _SCAN_PAUSE_CACHE.get(f"nifty500_{tf}") or next(
        (v for k, v in _SCAN_PAUSE_CACHE.items() if k.endswith(f"_{tf}")), None
    )
    tl_cached = (
        _SCAN_TRENDLINE_CACHE.get("nifty500_weekly")
        or next((v for k, v in _SCAN_TRENDLINE_CACHE.items() if k.endswith("_weekly")), None)
    ) if tf == "weekly" else None

    if strategy in ("symmetrical", "symm"):
        symm = _find_cached_pattern(tri_cached, "symmetrical", sym)
        if symm is None:
            symm = strategies.detect_symmetrical_triangle(sym, comp_name, candles, timeframe=tf)
    elif strategy in ("pole_and_flag", "flag"):
        poleflag = _find_cached_pattern(flag_cached, "results", sym)
        if poleflag is None:
            poleflag = strategies.detect_pole_and_flag(sym, comp_name, candles, timeframe=tf)
    elif strategy in ("liquidity", "liq", "liquidity_scanner"):
        liq = _find_cached_pattern(liq_cached, "confirmed_buys", sym) or _find_cached_pattern(liq_cached, "pre_setups", sym)
        if liq is None:
            if tf == "4h":
                htf_c = d_candles
            elif tf == "1h":
                htf_c = h4_c
            else:
                htf_c = None if tf == "weekly" else w_candles
            liq = strategies.detect_liquidity_setup(
                sym, comp_name, candles, htf_candles=htf_c, timeframe=tf, daily_candles_for_filter=d_candles
            )
    elif strategy in ("high52", "52w_high", "high_52w", "52week"):
        high52 = _find_cached_pattern(high52_cached, "confirmed", sym) or _find_cached_pattern(high52_cached, "forming", sym)
        if high52 is None:
            high52 = strategies.detect_high_52w(sym, comp_name, candles, timeframe=tf)
    elif strategy in ("cup_and_handle", "cup", "cuphandle"):
        cup = _find_cached_pattern(cup_cached, "confirmed", sym) or _find_cached_pattern(cup_cached, "forming", sym)
        if cup is None:
            cup = strategies.detect_cup_and_handle(sym, comp_name, candles, timeframe=tf)
    elif strategy in ("uptrend_pause", "pause", "doji_pause"):
        pause_pat = _find_cached_pattern(pause_cached, "results", sym)
        if pause_pat is None:
            pause_pat = strategies.detect_uptrend_pause(sym, comp_name, candles, timeframe=tf)
    elif strategy in ("trendline_breakout", "trendline", "tl_breakout"):
        if tf == "weekly":
            tl_pat = _find_cached_pattern(tl_cached, "confirmed", sym) or _find_cached_pattern(tl_cached, "forming", sym)
            if tl_pat is None:
                tl_pat = strategies.detect_trendline_breakout(sym, comp_name, candles, timeframe="weekly")
    elif strategy in ("44ma", "ma44"):
        pass
    else:
        symm = _find_cached_pattern(tri_cached, "symmetrical", sym) or strategies.detect_symmetrical_triangle(sym, comp_name, candles, timeframe=tf)
        poleflag = _find_cached_pattern(flag_cached, "results", sym) or strategies.detect_pole_and_flag(sym, comp_name, candles, timeframe=tf)
        htf_c = (
            d_candles if tf == "4h"
            else (h4_c if tf == "1h" else (None if tf == "weekly" else w_candles))
        )
        liq = (
            _find_cached_pattern(liq_cached, "confirmed_buys", sym)
            or _find_cached_pattern(liq_cached, "pre_setups", sym)
            or strategies.detect_liquidity_setup(
                sym, comp_name, candles, htf_candles=htf_c, timeframe=tf, daily_candles_for_filter=d_candles
            )
        )
        high52 = _find_cached_pattern(high52_cached, "confirmed", sym) or _find_cached_pattern(high52_cached, "forming", sym) or strategies.detect_high_52w(sym, comp_name, candles, timeframe=tf)
        cup = _find_cached_pattern(cup_cached, "confirmed", sym) or _find_cached_pattern(cup_cached, "forming", sym) or strategies.detect_cup_and_handle(sym, comp_name, candles, timeframe=tf)
        pause_pat = _find_cached_pattern(pause_cached, "results", sym) or strategies.detect_uptrend_pause(sym, comp_name, candles, timeframe=tf)
        if tf == "weekly":
            tl_pat = _find_cached_pattern(tl_cached, "confirmed", sym) or _find_cached_pattern(tl_cached, "forming", sym) or strategies.detect_trendline_breakout(sym, comp_name, candles, timeframe="weekly")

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
        "symmetrical_pattern": symm,
        "pole_and_flag_pattern": poleflag,
        "liquidity_pattern": liq,
        "high52_pattern": high52,
        "cup_and_handle_pattern": cup,
        "uptrend_pause_pattern": pause_pat,
        "trendline_breakout_pattern": tl_pat,
    }

    if len(_CHART_CACHE) >= 150:
        _CHART_CACHE.pop(next(iter(_CHART_CACHE)))
    _CHART_CACHE[cache_key] = payload

    return jsonify(payload)


@app.route("/api/export/csv")
def api_export_csv():
    tab = request.args.get("tab", "symmetrical_confirmed").lower()
    index_param = request.args.get("index", "nifty500").lower()
    universe = get_universe(index_param)
    ensure_universe_cached(universe)

    output = io.StringIO()
    writer = csv.writer(output)

    # Uptrend Pause export
    if "pause" in tab:
        is_weekly = "weekly" in tab
        tf_str = "weekly" if is_weekly else "daily"
        res_p = run_scan_uptrend_pause(index_param=index_param, tf=tf_str)
        writer.writerow([
            "Symbol", "Company", "Timeframe", "CMP", "Pause High", "Pause Low",
            "Pause Range %", "Pause Bars", "Doji Count", "Avg Body %", "Trend Gain %", "Status", "Date",
        ])
        for row in res_p.get("results", []):
            writer.writerow([
                row["symbol"], row["company"], row["timeframe"], row["cmp"],
                row["pause_high"], row["pause_low"], f"{row['pause_range_pct']}%",
                row["pause_bars"], row["doji_count"], f"{row['avg_body_pct']}%",
                f"+{row['trend_gain_pct']}%", row["status"], row.get("pattern_end_date", ""),
            ])
        filename = f"Uptrend_Pause_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # 52 Week High export
    if "high52" in tab or "52w" in tab:
        is_weekly = "weekly" in tab
        tf_str = "weekly" if is_weekly else "daily"
        res_52 = run_scan_high52(index_param=index_param, tf=tf_str)
        writer.writerow([
            "Symbol", "Company", "Timeframe", "CMP", "52W High", "52W Low",
            "From Prior 52W High %", "Above 52W Low %", "Base Bars", "Tests", "Vol Ratio", "Status", "Date",
        ])
        for row in res_52.get("confirmed", []) + res_52.get("forming", []):
            writer.writerow([
                row["symbol"], row["company"], row["timeframe"], row["cmp"],
                row["high_52w"], row["low_52w"], f"{row['distance_pct']}%",
                f"{row['pct_above_52w_low']}%", row.get("formation_bars", ""), row.get("touches", ""),
                f"{row.get('vol_ratio', 1.0)}x", row["status"],
                row.get("breakout_date") or row.get("pattern_end_date", ""),
            ])
        filename = f"52W_High_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # Weekly-Only Trendline Breakout export
    if "trendline" in tab or "tl_" in tab:
        res_tl = run_scan_trendline_breakout(index_param=index_param)
        writer.writerow([
            "Symbol", "Company", "Timeframe", "CMP", "Trendline Level", "First Peak Price",
            "Decline %", "Span Weeks", "Touches", "Vol Ratio", "Confidence", "Status", "Signal Date",
        ])
        for row in res_tl.get("confirmed", []) + res_tl.get("forming", []):
            writer.writerow([
                row["symbol"], row["company"], row["timeframe"], row["cmp"],
                row["tl_level"], row["first_peak_price"], f"-{row['decline_pct']}%",
                row["span_weeks"], row["touches"], f"{row.get('vol_ratio', 1.0)}x",
                f"{row['confidence']}%", row["status"],
                row.get("breakout_date") or row.get("pattern_end_date", ""),
            ])
        filename = f"Trendline_Breakout_Weekly_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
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

    # Liquidity Scanner export (1H / 4H)
    if "liquidity" in tab:
        tf_str = "4h" if ("4h" in tab or "4hr" in tab) else "1h"
        liq_res = run_scan_liquidity(index_param=index_param, tf=tf_str)
        writer.writerow([
            "Symbol", "Company", "Stage", "Status", "Timeframe", "CMP",
            "Liquidity Type", "Liquidity Level", "FVG Zone", "FVG Status",
            "Confidence", "HTF Context", "Signal Date",
        ])
        for row in liq_res.get("confirmed_buys", []) + liq_res.get("pre_setups", []):
            fvg_str = (
                f"{row['fvg_low']} - {row['fvg_high']}"
                if row.get("fvg_low") is not None and row.get("fvg_high") is not None
                else "—"
            )
            writer.writerow([
                row["symbol"], row["company"], row["stage"], row["status"], row["timeframe"],
                row["cmp"], row.get("liquidity_type", ""), row.get("liquidity_level", ""),
                fvg_str, row.get("fvg_status", ""), f"{row['confidence']}%",
                row.get("htf_context", ""), row.get("breakout_date") or row.get("pattern_end_date", ""),
            ])
        filename = f"Liquidity_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # Pole and Flag export
    if "pole" in tab or "flag" in tab:
        is_weekly = "weekly" in tab
        tf_str = "weekly" if is_weekly else "daily"
        writer.writerow(["Symbol", "Company", "Pattern", "Timeframe", "CMP", "Upper Level", "Lower Level", "Formation Bars", "Status", "Pole Rise %", "Pole Height"])
        for sym in universe:
            d_c, w_c = get_cached_candles(sym, fetch_if_missing=False)
            c = w_c if is_weekly else d_c
            if not c or len(c) < 30:
                continue
            flag = strategies.detect_pole_and_flag(sym, get_company_name(sym), c, timeframe=tf_str)
            if flag:
                writer.writerow([
                    flag["symbol"], flag["company"], flag["pattern"], flag["timeframe"],
                    flag["cmp"], flag["resistance_level"], flag["support_level"],
                    flag.get("pattern_bars", ""), flag["status"], f"{flag['pole_rise_pct']}%", flag["pole_height"]
                ])
        filename = f"PoleFlag_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # Triangles export (Symmetrical Triangle)
    if any(k in tab for k in ["symmetrical", "symm", "triangle"]):
        writer.writerow(["Symbol", "Company", "Pattern", "Timeframe", "CMP", "Resistance", "Support", "Formation Bars", "Touches", "Status"])
        is_weekly = "weekly" in tab
        tf_str = "weekly" if is_weekly else "daily"

        for sym in universe:
            d_c, w_c = get_cached_candles(sym, fetch_if_missing=False)
            c = w_c if is_weekly else d_c
            if not c or len(c) < 30:
                continue
            comp = get_company_name(sym)
            symm = strategies.detect_symmetrical_triangle(sym, comp, c, timeframe=tf_str)
            if symm:
                writer.writerow([
                    symm["symbol"], symm["company"], symm["pattern"], symm["timeframe"],
                    symm["cmp"], symm["resistance_level"], symm["support_level"],
                    symm.get("pattern_bars", ""), symm.get("touches", 2), symm["status"]
                ])
        filename = f"Symmetrical_Triangles_{tab}_{index_param}_{dt.date.today().strftime('%Y%m%d')}.csv"
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename={filename}"})

    # 44 MA export (-1% to +3% band)
    writer.writerow(["Symbol", "Company", "CMP", "44 MA", "Distance %", "Status", "Day Change %", "Volume", "Timeframe"])
    for sym in universe:
        d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
        if not d_candles:
            continue
        eval_res = strategies.evaluate_44ma_stock(
            symbol=sym,
            company_name=get_company_name(sym),
            daily_candles=d_candles,
            weekly_candles=w_candles,
            rising_only=False,
            green_only=False,
        )
        if not eval_res:
            continue
        if tab == "daily":
            d_sub = eval_res.get("daily_data")
            if not d_sub:
                continue
            writer.writerow([
                eval_res["symbol"], eval_res["company"], d_sub["cmp"], d_sub["ma44"],
                f"{d_sub['distance_pct']}%", d_sub["status"], f"{d_sub['day_change_pct']}%",
                d_sub["volume"], eval_res["timeframe"]
            ])
        elif tab == "weekly":
            w_sub = eval_res.get("weekly_data")
            if not w_sub:
                continue
            writer.writerow([
                eval_res["symbol"], eval_res["company"], w_sub["cmp"], w_sub["ma44"],
                f"{w_sub['distance_pct']}%", w_sub["status"], f"{w_sub['day_change_pct']}%",
                w_sub["volume"], eval_res["timeframe"]
            ])
        else:
            writer.writerow([
                eval_res["symbol"], eval_res["company"], eval_res["cmp"], eval_res["ma44"],
                f"{eval_res['distance_pct']}%", eval_res["status"], f"{eval_res['day_change_pct']}%",
                eval_res["volume"], eval_res["timeframe"]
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
