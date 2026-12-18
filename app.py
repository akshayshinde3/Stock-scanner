"""
app.py — High-Conviction Chart Pattern & 44 MA Stock Screener
=============================================================
A fast, live-data stock screener for Indian NSE traders powered by Upstox API v3:
  - Universe: Nifty 50, Nifty 100, Nifty 500, Smallcap 400 (non-overlapping), Cash Stocks (NSE EQ)
  - Sub-second live OHLCV batch quotes + historical base candles via Upstox API v3 (zero live cache)
  - Strategies:
      * Symmetrical Triangle (Converging Coil Breakout & Retest)
      * Ascending Triangle (Flat Ceiling + Rising Higher Lows)
      * Falling Wedge (StockEdge Green Converging Bullish Wedge)
      * Downward Channel (StockEdge Purple Parallel Channel Breakout)
      * Bull Pole & Flag (Daily & Weekly Strong-Body Channel)
      * 44 MA Touch & Near (-1.0% to +3.0% Chartink PMPatil + Pullback)
  - Interactive Lightweight Charts with Shaded Polygons, Pivot Touches & Drawing Tools
  - Rule Diagnostics (/api/debug/<symbol>)
"""

import os
import gc
import sys
import csv
import io
import hmac
import time
import gzip
# import json
# import random
import tempfile
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
import datetime as dt
from typing import Dict, List, Optional, Tuple, Any
# import requests
from flask import Flask, jsonify, request, render_template, Response, session, redirect, url_for

import strategies
import universe_manager
import upstox_client
from patterns.geometry import (
    resample_to_weekly,
    merge_daily_and_weekly_delta,
    get_prev_day_volume,
    compute_avg_daily_volume,
    passes_basic_liquidity,
    is_nse_trading_day,
    latest_nse_trading_date,
    compute_market_context,
    compute_nifty_regime,
)
from patterns.config import (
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
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
if os.environ.get("RENDER") or os.environ.get("SESSION_COOKIE_SECURE") == "1":
    app.config["SESSION_COOKIE_SECURE"] = True

_raw_password = os.environ.get("SITE_PASSWORD") or os.environ.get("APP_PASSWORD")
if not _raw_password:
    raise RuntimeError("SITE_PASSWORD (or APP_PASSWORD) environment variable is required. Set it in .env or environment before starting.")
SITE_PASSWORD = _raw_password.strip()

COMPANY_NAMES = universe_manager.BASE_COMPANY_NAMES
load_symbol_file = universe_manager.load_symbol_file
_NIFTY50_SYMBOLS = universe_manager._NIFTY50_SYMBOLS
_NIFTY_NEXT50_SYMBOLS = universe_manager._NIFTY_NEXT50_SYMBOLS

UNIVERSE_NIFTY500 = universe_manager.UNIVERSE_NIFTY500
_NIFTY500_SET = universe_manager._NIFTY500_RAW_SET
UNIVERSE_NIFTY50 = universe_manager.UNIVERSE_NIFTY50
UNIVERSE_NIFTY100 = universe_manager.UNIVERSE_NIFTY100
UNIVERSE_SMALLCAP400 = universe_manager.get_universe("smallcap400")
UNIVERSE_CASH = universe_manager.get_universe("cash")
ALL_TRACKED_SYMBOLS: List[str] = universe_manager.get_all_tracked_symbols()
_ALL_TRACKED_SET: set = set(ALL_TRACKED_SYMBOLS)


def get_universe(index_param: str) -> List[str]:
    """Returns the active symbol list for the requested section (discovering Cash Stocks on demand)."""
    norm = universe_manager.normalize_index_param(index_param)
    if norm == "cash":
        st = universe_manager.get_cash_status()
        if (
            not st.get("discovered")
            and "pytest" not in sys.modules
            and os.environ.get("SKIP_BG_WARMUP") != "1"
            and use_upstox_feed()
        ):
            return _ensure_cash_universe_ready()
    return universe_manager.get_universe(norm)


def get_company_name(symbol: str) -> str:
    name = universe_manager.get_company_name(symbol)
    if name != f"{symbol.strip().upper()} Ltd.":
        return name
    return upstox_client.get_instrument_company_name(symbol) or name


# ═══════════════════════════════════════════════════════════════════════════
# Candle Data & Live Upstox API v3 Configuration (Zero Disk / Live Quote Cache)
# ═══════════════════════════════════════════════════════════════════════════
PERSISTENT_DIR = "/data" if os.path.isdir("/data") else DATA_DIR
INSTRUMENT_CACHE_DIR = "/data" if os.path.isdir("/data") else tempfile.gettempdir()
# Multi-MB disk caches disabled & cleaned up automatically so scanning stays fast & live
# CACHE_GZ_FILE = os.path.join(PERSISTENT_DIR, "candle_cache.json.gz")
# FALLBACK_GZ_FILE = os.path.join(DATA_DIR, "candle_cache.json.gz")
# CACHE_JSON_FILE = os.path.join(PERSISTENT_DIR, "eod_cache.json")

_UNWANTED_CACHE_FILENAMES = (
    "candle_cache.json.gz",
    "candle_cache.json.gz.tmp",
    "eod_cache.json",
    "universe_meta_cache.json.gz",
    "universe_meta_cache.json.gz.tmp",
    "liquidity_signals.json",
)


def _cleanup_unwanted_cache_files() -> int:
    """Removes legacy slow disk cache files from workspace and persistent dir."""
    removed = 0
    seen_dirs = {os.path.abspath(DATA_DIR), os.path.abspath(PERSISTENT_DIR)}
    for base_dir in seen_dirs:
        if not os.path.isdir(base_dir):
            continue
        for fname in _UNWANTED_CACHE_FILENAMES:
            fpath = os.path.join(base_dir, fname)
            if os.path.exists(fpath):
                try:
                    os.remove(fpath)
                    removed += 1
                except Exception:
                    pass
    if removed:
        print(f"Cleaned up {removed} legacy cache file(s) for faster startup & live scanning.")
    return removed


if "pytest" not in sys.modules:
    _cleanup_unwanted_cache_files()

SYMBOL_MAP = universe_manager.SYMBOL_MAP

_IS_RENDER = bool(os.environ.get("RENDER") or os.environ.get("RENDER_SERVICE_ID"))
DAILY_CACHE_MAX_BARS = 280   # ~13.5 months daily (bounds RAM while covering 200B bases + 80B context)
WEEKLY_CACHE_MAX_BARS = 160  # ~3.1 years weekly (covers 100B weekly structures + prior context cleanly)
BENCHMARK_SYMBOL = "^NSEI"
_PERM_RETRY_COOLDOWN = 21600.0   # 6 hours backoff only for unmapped/missing Upstox instruments
_TRANSIENT_RETRY_COOLDOWN = 12.0  # 12s quick backoff on transient Upstox 429/network glitches

_daily_cache: Dict[str, list] = {}
_weekly_cache: Dict[str, list] = {}
_daily_fetched_at: Dict[str, float] = {}
_symbol_feed: Dict[str, str] = {}
_adhoc_cache: Dict[str, Tuple[list, list]] = {}
_cache_lock = threading.Lock()
_batch_lock = threading.Lock()
_bg_fetch_lock = threading.Lock()
_live_batch_lock = threading.Lock()
_bg_fetch_active = False
_last_live_fetch_ms: float = 0.0
_data_source_lock = threading.Lock()
_active_data_source: str = "upstox"  # "upstox" only (yfinance commented out)
_source_generation: int = 0
_priority_fetch_lock = threading.Lock()
_priority_fetch_queue: List[str] = []
_perm_failed_symbols: set = set()
_failed_at: Dict[str, float] = {}
_transient_failed_at: Dict[str, float] = {}
_login_attempts: Dict[str, List[float]] = {}
_login_lock = threading.Lock()
# _thread_local = threading.local()


# Yahoo Finance HTTP session commented out — Upstox API v3 provides live & historical data.
# def _get_http_session() -> requests.Session:
#     ...


def _normalize_data_source(raw: Optional[str]) -> Optional[str]:
    s = (raw or "").strip().lower()
    if s in ("upstox", "uptox", "auto", ""):
        return "upstox"
    # Commented out Yahoo Finance source mode:
    # if s in ("yfinance", "yahoo", "yf", "y_finance", "yahoo_finance"):
    #     return "yfinance"
    return None


def get_active_data_source() -> str:
    return "upstox"


def use_upstox_feed() -> bool:
    return upstox_client.is_enabled()


def set_active_data_source(target: Optional[str], reset_caches: bool = True) -> Tuple[bool, Optional[str]]:
    global _active_data_source, _source_generation
    norm = _normalize_data_source(target)
    if not norm:
        return False, "Yahoo Finance has been disabled; only Upstox API v3 is supported."
    if not upstox_client.is_enabled():
        diag = upstox_client.get_token_diagnostics(reprobe_if_invalid=True)
        if not diag.get("enabled"):
            return False, diag.get("message") or "UPSTOX_ANALYTICS_TOKEN is not configured or invalid on the server."
    with _data_source_lock:
        changed = (_active_data_source != norm)
        _active_data_source = norm
        if changed:
            _source_generation += 1
    if changed and reset_caches:
        clear_scan_caches()
    return True, None


def get_current_ist_time() -> dt.datetime:
    utc = dt.datetime.now(dt.timezone.utc)
    return utc + dt.timedelta(hours=5, minutes=30)


def is_after_4pm_ist() -> bool:
    ist = get_current_ist_time()
    return ist.hour >= 16


# Live data has ZERO TTL cache — always refreshed on demand via Upstox batch OHLC (<1s).
# Legacy 15-minute symbol staleness helper and multi-MB disk cache loaders commented out:
# def _is_symbol_cache_stale(last_fetch_ts: float, now_ts: float, now_ist: dt.datetime) -> bool:
#     ...
#
# def load_disk_cache():
#     ...
#
# def _do_save_disk_cache():
#     ...
#
# def save_disk_cache():
#     ...
#
# load_disk_cache()
#
#
# Yahoo Finance chart API fetcher commented out (replaced by Upstox API v3):
# def _fetch_yahoo_chart_bars(ticker_sym: str, range_str: str) -> Tuple[Optional[list], Optional[str]]:
#     ...


def _record_cache_success(
    sym: str,
    d_candles: list,
    w_candles: list,
    now_ts: float,
    touched_sections: set,
    source: Optional[str] = None,
) -> None:
    with _cache_lock:
        _daily_cache[sym] = d_candles
        _weekly_cache[sym] = w_candles
        _daily_fetched_at[sym] = now_ts
        if source:
            _symbol_feed[sym] = source
        _perm_failed_symbols.discard(sym)
        _failed_at.pop(sym, None)
        _transient_failed_at.pop(sym, None)
    if sym == BENCHMARK_SYMBOL:
        touched_sections.update(("nifty500", "smallcap400", "cash"))
    else:
        for sec in universe_manager.get_symbol_sections(sym):
            touched_sections.add(sec)


def _has_usable_warm_hist(ex_d: Optional[list], ex_w: Optional[list]) -> bool:
    """True when cached daily + weekly base history is complete (including newer <2y IPO listings)."""
    if not ex_d or not ex_w or len(ex_d) < 45 or len(ex_w) < 8:
        return False
    if len(ex_d) >= 240 and len(ex_w) < 95:
        return False
    return True


def _fetch_stock_candles_with_source(
    symbol: str,
    existing_daily: Optional[list] = None,
    existing_weekly: Optional[list] = None,
    fetch_live_ohlc: bool = True,
) -> Tuple[Optional[list], Optional[list], Optional[str], Optional[str]]:
    """
    Upstox Analytics v3 loader returning (daily, weekly, err_kind, source).
    Set fetch_live_ohlc=False inside batch loops so live quotes can be fetched in one batch call.
    """
    sym_upper = symbol.upper()
    if not use_upstox_feed():
        return None, None, "transient", None

    has_warm_hist = _has_usable_warm_hist(existing_daily, existing_weekly)
    if has_warm_hist:
        u_batch = upstox_client.fetch_batch_ohlc(
            [sym_upper], symbol_map=SYMBOL_MAP, cache_dir=INSTRUMENT_CACHE_DIR
        )
        delta_u = u_batch.get(sym_upper)
        if delta_u:
            merged = merge_daily_and_weekly_delta(
                existing_daily,
                existing_weekly,
                delta_u,
                max_daily_bars=DAILY_CACHE_MAX_BARS,
                max_weekly_bars=WEEKLY_CACHE_MAX_BARS,
            )
            if merged is not None:
                return merged[0], merged[1], None, "upstox"
            # Merge returned None (split/adjustment divergence) -> fall through to full history

    u_daily, u_err = upstox_client.fetch_historical_daily(
        sym_upper, days=850, symbol_map=SYMBOL_MAP, cache_dir=INSTRUMENT_CACHE_DIR
    )
    if u_daily and len(u_daily) >= 45:
        u_weekly = resample_to_weekly(u_daily)[-WEEKLY_CACHE_MAX_BARS:]
        u_daily_trimmed = u_daily[-DAILY_CACHE_MAX_BARS:]
        if fetch_live_ohlc:
            u_live = upstox_client.fetch_batch_ohlc(
                [sym_upper], symbol_map=SYMBOL_MAP, cache_dir=INSTRUMENT_CACHE_DIR
            ).get(sym_upper)
            if u_live:
                merged_u = merge_daily_and_weekly_delta(
                    u_daily_trimmed,
                    u_weekly,
                    u_live,
                    max_daily_bars=DAILY_CACHE_MAX_BARS,
                    max_weekly_bars=WEEKLY_CACHE_MAX_BARS,
                )
                if merged_u is not None:
                    return merged_u[0], merged_u[1], None, "upstox"
        return u_daily_trimmed, u_weekly, None, "upstox"

    # Commented out Yahoo Finance (.NS) fallback — all data served exclusively via Upstox API v3:
    # if sym_upper.startswith("^"):
    #     ticker_sym = sym_upper
    # else:
    #     mapped_sym = SYMBOL_MAP.get(sym_upper, sym_upper)
    #     ticker_sym = f"{mapped_sym}.NS"
    # if has_warm_hist:
    #     delta_bars, delta_err = _fetch_yahoo_chart_bars(ticker_sym, "5d") ...
    # daily, err_kind = _fetch_yahoo_chart_bars(ticker_sym, "3y") ...

    if u_err == "perm" or (u_daily is not None and len(u_daily) < 45):
        return None, None, "perm", None
    return None, None, u_err or "transient", None


def _fetch_stock_candles_yf_status(
    symbol: str,
    existing_daily: Optional[list] = None,
    existing_weekly: Optional[list] = None,
) -> Tuple[Optional[list], Optional[list], Optional[str]]:
    """
    Compatibility wrapper calling the Upstox API v3 candle loader.
    """
    d_c, w_c, err_k, _ = _fetch_stock_candles_with_source(
        symbol, existing_daily=existing_daily, existing_weekly=existing_weekly, fetch_live_ohlc=True
    )
    return d_c, w_c, err_k


def fetch_stock_candles_yf(symbol: str) -> tuple:
    d_c, w_c, _ = _fetch_stock_candles_yf_status(symbol)
    return d_c, w_c


def _is_tracked_symbol(sym: str) -> bool:
    return sym == BENCHMARK_SYMBOL or universe_manager.is_tracked_symbol(sym)


def get_cached_candles(
    symbol: str,
    force_refresh: bool = False,
    fetch_if_missing: bool = True,
    live_refresh: bool = False,
) -> tuple:
    sym = symbol.upper()
    with _cache_lock:
        d = _daily_cache.get(sym)
        w = _weekly_cache.get(sym)
        if d is None and sym in _adhoc_cache:
            d, w = _adhoc_cache[sym]
    if d is not None and w is not None:
        if (live_refresh or force_refresh) and use_upstox_feed() and _has_usable_warm_hist(d, w):
            _refresh_live_quotes_for_symbols([sym])
            with _cache_lock:
                nd = _daily_cache.get(sym)
                nw = _weekly_cache.get(sym)
                if nd is None and sym in _adhoc_cache:
                    nd, nw = _adhoc_cache[sym]
                if nd is not None and nw is not None:
                    return nd, nw
            # Fall through if live merge detected a split divergence and popped warm history
            d, w = None, None
        elif not force_refresh:
            return d, w

    if not fetch_if_missing or not use_upstox_feed():
        return None, None

    now_ts = time.time()
    if not force_refresh:
        if sym in _perm_failed_symbols and (now_ts - _failed_at.get(sym, 0.0)) < _PERM_RETRY_COOLDOWN:
            return None, None
        if sym in _transient_failed_at and (now_ts - _transient_failed_at.get(sym, 0.0)) < _TRANSIENT_RETRY_COOLDOWN:
            return None, None

    d_candles, w_candles, err_kind = _fetch_stock_candles_yf_status(
        sym,
        existing_daily=d if _has_usable_warm_hist(d, w) else None,
        existing_weekly=w if _has_usable_warm_hist(d, w) else None,
    )
    now_ts = time.time()
    if d_candles and w_candles:
        with _cache_lock:
            if _is_tracked_symbol(sym):
                _daily_cache[sym] = d_candles
                _weekly_cache[sym] = w_candles
                _daily_fetched_at[sym] = now_ts
                _symbol_feed[sym] = "upstox"
            else:
                if len(_adhoc_cache) >= 40:
                    _adhoc_cache.pop(next(iter(_adhoc_cache)), None)
                _adhoc_cache[sym] = (d_candles, w_candles)
            _perm_failed_symbols.discard(sym)
            _failed_at.pop(sym, None)
            _transient_failed_at.pop(sym, None)
    elif err_kind == "perm":
        _perm_failed_symbols.add(sym)
        _failed_at[sym] = now_ts
        _transient_failed_at.pop(sym, None)
    else:
        _transient_failed_at[sym] = now_ts
    return d_candles, w_candles


def _refresh_live_quotes_for_symbols(symbols: List[str]) -> Tuple[int, float, set]:
    """
    Fetches live Upstox API v3 OHLCV quotes (< 1s batch HTTP, up to 500 symbols/request)
    with ZERO live quote cache and merges them directly into in-memory candles.
    """
    global _last_live_fetch_ms
    if not symbols or not use_upstox_feed():
        return 0, 0.0, set()

    dedup_syms = list(dict.fromkeys(s.upper() for s in symbols if s))
    with _cache_lock:
        warm_items = [
            (s, _daily_cache.get(s), _weekly_cache.get(s))
            for s in dedup_syms
            if _has_usable_warm_hist(_daily_cache.get(s), _weekly_cache.get(s))
        ]
    if not warm_items:
        return 0, 0.0, set()

    warm_syms = [s for s, _, _ in warm_items]
    t0 = time.perf_counter()
    with _live_batch_lock:
        upstox_client.ensure_instruments_loaded(cache_dir=INSTRUMENT_CACHE_DIR)
        u_quotes = upstox_client.fetch_batch_ohlc(
            warm_syms, symbol_map=SYMBOL_MAP, cache_dir=INSTRUMENT_CACHE_DIR
        )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    _last_live_fetch_ms = elapsed_ms

    if not u_quotes:
        return 0, elapsed_ms, set()

    updated = 0
    touched_sections: set = set()
    now_ts = time.time()
    for sym, ex_d, ex_w in warm_items:
        delta_u = u_quotes.get(sym)
        if not delta_u:
            continue
        merged = merge_daily_and_weekly_delta(
            ex_d,
            ex_w,
            delta_u,
            max_daily_bars=DAILY_CACHE_MAX_BARS,
            max_weekly_bars=WEEKLY_CACHE_MAX_BARS,
        )
        if merged is not None:
            _record_cache_success(sym, merged[0], merged[1], now_ts, touched_sections, source="upstox")
            updated += 1
        else:
            # Corporate action / split divergence: force re-sync of historical base bars
            with _cache_lock:
                _daily_cache.pop(sym, None)
                _weekly_cache.pop(sym, None)
    return updated, elapsed_ms, touched_sections


def _fetch_symbols_batch_stats(
    symbols: List[str],
    max_workers: int = 12,
    full_reload: bool = False,
) -> Tuple[int, int, set]:
    """
    Fetches live batch OHLC quotes (< 1s) for warm symbols and historical bars
    concurrently for cold symbols using Upstox API v3 (zero Yahoo Finance).
    """
    global _last_live_fetch_ms
    if not symbols or not use_upstox_feed():
        return 0, 0, set()

    upstox_client.ensure_instruments_loaded(cache_dir=INSTRUMENT_CACHE_DIR)

    with _cache_lock:
        existing_snap: Dict[str, Tuple[Optional[list], Optional[list]]] = (
            {} if full_reload
            else {s: (_daily_cache.get(s), _weekly_cache.get(s)) for s in symbols}
        )

    new_count = 0
    transient_hits = 0
    touched_sections: set = set()
    fallback_syms: List[str] = []

    if not full_reload:
        warm_syms: List[str] = []
        for s in symbols:
            ex_d, ex_w = existing_snap.get(s, (None, None))
            if _has_usable_warm_hist(ex_d, ex_w):
                warm_syms.append(s)
            else:
                fallback_syms.append(s)

        if warm_syms:
            t0 = time.perf_counter()
            u_quotes = upstox_client.fetch_batch_ohlc(
                warm_syms, symbol_map=SYMBOL_MAP, cache_dir=INSTRUMENT_CACHE_DIR
            )
            _last_live_fetch_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            now_ts = time.time()
            for s in warm_syms:
                delta_u = u_quotes.get(s)
                if not delta_u:
                    fallback_syms.append(s)
                    continue
                ex_d, ex_w = existing_snap[s]
                merged = merge_daily_and_weekly_delta(
                    ex_d,
                    ex_w,
                    delta_u,
                    max_daily_bars=DAILY_CACHE_MAX_BARS,
                    max_weekly_bars=WEEKLY_CACHE_MAX_BARS,
                )
                if merged is not None:
                    _record_cache_success(s, merged[0], merged[1], now_ts, touched_sections, source="upstox")
                    new_count += 1
                else:
                    existing_snap[s] = (None, None)
                    fallback_syms.append(s)
    else:
        fallback_syms = list(symbols)

    if not fallback_syms:
        return new_count, transient_hits, touched_sections

    def _fetch_one(s: str):
        ex_d, ex_w = existing_snap.get(s, (None, None))
        d, w, err_kind, src = _fetch_stock_candles_with_source(
            s, existing_daily=ex_d, existing_weekly=ex_w, fetch_live_ohlc=False
        )
        return s, d, w, err_kind, src

    cold_upstox_live: Dict[str, Tuple[list, list]] = {}
    eff_workers = max(1, min(max_workers, 10 if _IS_RENDER else 18))
    with ThreadPoolExecutor(max_workers=eff_workers) as executor:
        for fut in as_completed({executor.submit(_fetch_one, s): s for s in fallback_syms}):
            try:
                s, d_candles, w_candles, err_kind, src = fut.result()
                now_ts = time.time()
                if d_candles and w_candles:
                    _record_cache_success(s, d_candles, w_candles, now_ts, touched_sections, source=src)
                    new_count += 1
                    if src == "upstox":
                        cold_upstox_live[s] = (d_candles, w_candles)
                elif err_kind == "perm":
                    with _cache_lock:
                        _perm_failed_symbols.add(s)
                        _failed_at[s] = now_ts
                        _transient_failed_at.pop(s, None)
                else:
                    with _cache_lock:
                        _transient_failed_at[s] = now_ts
                    transient_hits += 1
            except Exception:
                pass

    if cold_upstox_live and use_upstox_feed():
        live_map = upstox_client.fetch_batch_ohlc(
            list(cold_upstox_live.keys()), symbol_map=SYMBOL_MAP, cache_dir=INSTRUMENT_CACHE_DIR
        )
        now_ts = time.time()
        for sym_u, (base_d, base_w) in cold_upstox_live.items():
            delta_u = live_map.get(sym_u)
            if not delta_u:
                continue
            merged_u = merge_daily_and_weekly_delta(
                base_d,
                base_w,
                delta_u,
                max_daily_bars=DAILY_CACHE_MAX_BARS,
                max_weekly_bars=WEEKLY_CACHE_MAX_BARS,
            )
            if merged_u is not None:
                _record_cache_success(sym_u, merged_u[0], merged_u[1], now_ts, touched_sections, source="upstox")

    return new_count, transient_hits, touched_sections


def _fetch_symbols_batch(
    symbols: List[str],
    max_workers: int = 12,
    full_reload: bool = False,
) -> int:
    new_count, _, _ = _fetch_symbols_batch_stats(symbols, max_workers=max_workers, full_reload=full_reload)
    return new_count


_cash_discover_lock = threading.Lock()
_CASH_REFRESH_TTL_SEC = 6 * 3600.0
_CASH_UNIVERSE_CAP = 450


def _sync_universe_globals() -> None:
    """Refreshes module-level universe exports."""
    global UNIVERSE_SMALLCAP400, UNIVERSE_CASH, ALL_TRACKED_SYMBOLS, _ALL_TRACKED_SET
    UNIVERSE_SMALLCAP400 = universe_manager.get_universe("smallcap400")
    UNIVERSE_CASH = universe_manager.get_universe("cash")
    ALL_TRACKED_SYMBOLS = universe_manager.get_all_tracked_symbols()
    _ALL_TRACKED_SET = set(ALL_TRACKED_SYMBOLS)


def _on_metadata_ready() -> None:
    clear_scan_caches_for_sections(("nifty500", "smallcap400", "cash"))


def _ensure_cash_universe_ready(force: bool = False) -> List[str]:
    """
    On-demand fast discovery for Priority 3 'Cash Stocks':
      1. Reads NSE mainboard EQ symbols from loaded Upstox instrument master (<1ms).
      2. Excludes EVERY stock in Nifty 500 & Smallcap 400 (raw or canonical alias -> zero repeats).
      3. Pre-screens remaining equities via batched live+prev 1D OHLC (~0.6s for ~1,600 stocks)
         to rank liquid cash stocks (CMP >= Rs 28, daily turnover >= Rs 1.2 Cr, top 450).
    """
    if not use_upstox_feed():
        return universe_manager.get_universe("cash")

    st = universe_manager.get_cash_status()
    now_ts = time.time()
    if (
        not force
        and st.get("discovered")
        and st.get("count", 0) > 0
        and (now_ts - float(st.get("last_refresh_ts") or 0.0)) < _CASH_REFRESH_TTL_SEC
    ):
        return universe_manager.get_universe("cash")

    with _cash_discover_lock:
        st = universe_manager.get_cash_status()
        now_ts = time.time()
        if (
            not force
            and st.get("discovered")
            and st.get("count", 0) > 0
            and (now_ts - float(st.get("last_refresh_ts") or 0.0)) < _CASH_REFRESH_TTL_SEC
        ):
            return universe_manager.get_universe("cash")

        if not upstox_client.ensure_instruments_loaded(cache_dir=INSTRUMENT_CACHE_DIR):
            return universe_manager.get_universe("cash")

        raw_eq = upstox_client.get_nse_eq_candidates()
        candidates = universe_manager.filter_cash_candidates(raw_eq)
        if not candidates:
            universe_manager.set_cash_universe([])
            _sync_universe_globals()
            return []

        quotes = upstox_client.fetch_batch_ohlc(
            candidates, symbol_map=SYMBOL_MAP, cache_dir=INSTRUMENT_CACHE_DIR
        )
        ranked: List[Tuple[float, str]] = []
        names_map: Dict[str, str] = {}
        for sym in candidates:
            bars = quotes.get(sym)
            if not bars:
                continue
            max_turnover = 0.0
            ref_close = 0.0
            for b in bars:
                if not b or len(b) < 6:
                    continue
                cl = float(b[4] or 0.0)
                vol = float(b[5] or 0.0)
                to = cl * vol
                if to > max_turnover:
                    max_turnover = to
                ref_close = cl
            if ref_close < 28.0 or max_turnover < 12_000_000.0:
                continue
            ranked.append((max_turnover, sym))
            cname = upstox_client.get_instrument_company_name(sym)
            if cname:
                names_map[sym] = cname

        ranked.sort(key=lambda pair: pair[0], reverse=True)
        selected = [sym for _, sym in ranked[:_CASH_UNIVERSE_CAP]]
        result = universe_manager.set_cash_universe(selected, company_names=names_map)
        _sync_universe_globals()
        clear_scan_caches_for_sections(("cash",))
        return result


def _is_candle_cache_warm() -> bool:
    tracked = universe_manager.get_all_tracked_symbols()
    if not tracked:
        return True
    with _cache_lock:
        done = sum(1 for sym in tracked if sym in _daily_cache or sym in _perm_failed_symbols)
    return done >= len(tracked) * 0.9


def _is_section_cache_warm(norm_idx: str) -> bool:
    u = get_universe(norm_idx)
    if not u:
        return True
    with _cache_lock:
        done = sum(1 for sym in u if sym in _daily_cache or sym in _perm_failed_symbols)
    return done >= len(u) * 0.9


def _enqueue_priority_symbols(symbols: List[str]) -> None:
    if not symbols:
        return
    with _cache_lock:
        missing = [s for s in symbols if s not in _daily_cache or s not in _weekly_cache]
    if not missing:
        return
    with _priority_fetch_lock:
        existing = set(_priority_fetch_queue)
        new_items = [s for s in missing if s not in existing]
        if new_items:
            _priority_fetch_queue[:0] = new_items


def _mark_unmapped_symbols_perm_failed(symbols: List[str]) -> List[str]:
    """
    If Upstox NSE instruments are already loaded, marks any unmapped ticker as perm-failed
    in 0ms so section progress never hangs waiting for non-existent tickers.
    Returns remaining symbols that DO resolve (or all if instruments aren't loaded yet).
    """
    if not symbols:
        return []
    u_stats = upstox_client.get_stats()
    if not u_stats.get("instruments_loaded") or int(u_stats.get("instruments_count") or 0) <= 0:
        return symbols
    mapped_syms: List[str] = []
    unmapped: List[str] = []
    for sym in symbols:
        if sym == BENCHMARK_SYMBOL or upstox_client.resolve_instrument_key(sym, symbol_map=SYMBOL_MAP):
            mapped_syms.append(sym)
        else:
            unmapped.append(sym)
    if unmapped:
        now_ts = time.time()
        with _cache_lock:
            for sym in unmapped:
                _perm_failed_symbols.add(sym)
                _failed_at[sym] = now_ts
                _transient_failed_at.pop(sym, None)
    return mapped_syms


def ensure_universe_cached(
    universe: List[str],
    force_refresh: bool = False,
    max_workers: int = 10,
    on_complete: Optional[Any] = None,
    full_reload: bool = False,
    live_sync: bool = True,
) -> None:
    """
    Ensures base historical candles are loaded and ALWAYS refreshes live OHLCV quotes
    synchronously in < 1s via Upstox v3 batch OHLC (zero live quote cache).
    """
    global _bg_fetch_active

    if not use_upstox_feed():
        if on_complete and not force_refresh:
            on_complete()
        return

    target_list = list(universe)
    if BENCHMARK_SYMBOL not in target_list:
        target_list = [BENCHMARK_SYMBOL] + target_list

    if full_reload:
        with _batch_lock:
            _perm_failed_symbols.clear()
            _failed_at.clear()
            _transient_failed_at.clear()
            clear_pattern_memo()
            t0 = time.time()
            new_count = _fetch_symbols_batch(target_list, max_workers=max_workers, full_reload=True)
            t1 = time.time()
            print(f"Upstox full reload: {new_count}/{len(target_list)} fetched in {t1 - t0:.2f}s")
            clear_scan_caches()
        return

    now_ts = time.time()
    warm_syms: List[str] = []
    cold_missing: List[str] = []

    with _cache_lock:
        if force_refresh:
            _transient_failed_at.clear()
        for s in target_list:
            ex_d = _daily_cache.get(s)
            ex_w = _weekly_cache.get(s)
            if _has_usable_warm_hist(ex_d, ex_w):
                warm_syms.append(s)
                continue
            if not force_refresh:
                if s in _perm_failed_symbols and (now_ts - _failed_at.get(s, 0.0)) < _PERM_RETRY_COOLDOWN:
                    continue
                if s in _transient_failed_at and (now_ts - _transient_failed_at.get(s, 0.0)) < _TRANSIENT_RETRY_COOLDOWN:
                    continue
            cold_missing.append(s)

    # Zero-cache live sync (< 1s): synchronously pull latest live OHLCV for all warm symbols
    if live_sync and warm_syms:
        _refresh_live_quotes_for_symbols(warm_syms)

    cold_missing = _mark_unmapped_symbols_perm_failed(cold_missing)
    if not cold_missing:
        if on_complete and not force_refresh:
            on_complete()
        return

    cold_missing.sort(
        key=lambda sym: (-1, 0.0) if sym == BENCHMARK_SYMBOL else universe_manager.get_download_priority_key(sym)
    )

    if force_refresh and len(cold_missing) <= 40:
        with _batch_lock:
            _fetch_symbols_batch_stats(cold_missing, max_workers=18 if _IS_RENDER else 24)
        clear_scan_caches()
        return

    # Preempt active background queue immediately with the section the user just switched to
    _enqueue_priority_symbols(cold_missing)
    with _bg_fetch_lock:
        if _bg_fetch_active:
            return
        _bg_fetch_active = True

    def _bg_fetch_worker(base_queue: List[str]):
        global _bg_fetch_active
        total_new = 0
        since_gc = 0
        since_inval = 0
        pending_inval_sections: set = set()
        loaded_for_live: List[str] = []
        transient_retry: set = set()
        processed: set = set()
        cold_workers = 18 if _IS_RENDER else 24
        retry_passes = 0
        with _data_source_lock:
            worker_gen = _source_generation

        try:
            upstox_client.ensure_instruments_loaded(cache_dir=INSTRUMENT_CACHE_DIR)
            base_queue = _mark_unmapped_symbols_perm_failed(base_queue)
            base_idx = 0
            base_len = len(base_queue)
            in_flight: Dict[Any, str] = {}

            def _next_candidate() -> Optional[str]:
                nonlocal base_idx
                while True:
                    cand = None
                    with _priority_fetch_lock:
                        if _priority_fetch_queue:
                            cand = _priority_fetch_queue.pop(0)
                    if cand is None:
                        while base_idx < base_len:
                            b = base_queue[base_idx]
                            base_idx += 1
                            if b not in processed:
                                cand = b
                                break
                    if cand is None:
                        return None
                    if cand in processed:
                        continue
                    processed.add(cand)
                    with _cache_lock:
                        already_done = (cand in _daily_cache) or (cand in _perm_failed_symbols)
                    if not already_done:
                        return cand

            def _fetch_one(sym_target: str):
                d_c, w_c, err_k, src = _fetch_stock_candles_with_source(
                    sym_target, fetch_live_ohlc=False
                )
                return sym_target, d_c, w_c, err_k, src

            def _sync_live_wave(clear_all_touched: bool = False) -> None:
                nonlocal since_inval
                if loaded_for_live and use_upstox_feed():
                    wave_syms = list(loaded_for_live)
                    loaded_for_live.clear()
                    _refresh_live_quotes_for_symbols(wave_syms)
                if clear_all_touched and pending_inval_sections:
                    clear_scan_caches_for_sections(pending_inval_sections)
                    pending_inval_sections.clear()
                    since_inval = 0

            with ThreadPoolExecutor(max_workers=cold_workers) as executor:
                while True:
                    with _data_source_lock:
                        if _source_generation != worker_gen:
                            break

                    while len(in_flight) < cold_workers:
                        cand = _next_candidate()
                        if cand is None:
                            break
                        in_flight[executor.submit(_fetch_one, cand)] = cand

                    if not in_flight:
                        with _cache_lock:
                            retryable = [
                                s for s in transient_retry
                                if s not in _daily_cache and s not in _perm_failed_symbols
                            ]
                        retryable = _mark_unmapped_symbols_perm_failed(retryable)
                        if retryable and retry_passes < 1:
                            retry_passes += 1
                            transient_retry.clear()
                            _sync_live_wave(clear_all_touched=True)
                            time.sleep(1.2)
                            with _cache_lock:
                                for rs in retryable:
                                    _transient_failed_at.pop(rs, None)
                            processed.difference_update(retryable)
                            with _priority_fetch_lock:
                                _priority_fetch_queue.extend(retryable)
                            continue
                        break

                    done_futs, _ = wait(
                        list(in_flight.keys()),
                        timeout=0.5,
                        return_when=FIRST_COMPLETED,
                    )
                    if not done_futs:
                        if loaded_for_live or pending_inval_sections:
                            _sync_live_wave(clear_all_touched=True)
                        continue
                    now_ts = time.time()
                    for fut in done_futs:
                        sym_key = in_flight.pop(fut, "")
                        try:
                            sym_d, d_candles, w_candles, err_kind, src = fut.result()
                            if d_candles and w_candles:
                                _record_cache_success(
                                    sym_d, d_candles, w_candles, now_ts, pending_inval_sections, source=src
                                )
                                loaded_for_live.append(sym_d)
                                total_new += 1
                                since_gc += 1
                                since_inval += 1
                            elif err_kind == "perm":
                                with _cache_lock:
                                    _perm_failed_symbols.add(sym_d)
                                    _failed_at[sym_d] = now_ts
                                    _transient_failed_at.pop(sym_d, None)
                            else:
                                with _cache_lock:
                                    _transient_failed_at[sym_d] = now_ts
                                transient_retry.add(sym_d)
                        except Exception:
                            if sym_key:
                                with _cache_lock:
                                    _transient_failed_at[sym_key] = now_ts
                                transient_retry.add(sym_key)

                    if since_inval >= 160 and pending_inval_sections:
                        _sync_live_wave(clear_all_touched=True)

                    if since_gc >= 180:
                        gc.collect()
                        since_gc = 0

            _sync_live_wave(clear_all_touched=False)
            if total_new > 0:
                clear_scan_caches()
        finally:
            with _bg_fetch_lock:
                _bg_fetch_active = False
        if on_complete and total_new > 0:
            on_complete()

    threading.Thread(target=_bg_fetch_worker, args=(cold_missing,), daemon=True).start()


def background_cache_warmup():
    print("Background Upstox history warmup starting...")
    diag = upstox_client.get_token_diagnostics(reprobe_if_invalid=False)
    print(f"Feed status: {diag.get('message')}")
    _sync_universe_globals()

    if not use_upstox_feed():
        print("Upstox token not active — skipping historical background warmup.")
        return

    tracked = universe_manager.get_all_tracked_symbols()
    cold_workers = 18 if _IS_RENDER else 24

    ensure_universe_cached(
        tracked,
        force_refresh=False,
        max_workers=cold_workers,
        live_sync=False,
    )


def _background_scan_loop():
    while True:
        time.sleep(45)
        try:
            if not use_upstox_feed():
                continue
            _sync_universe_globals()
            tracked = universe_manager.get_all_tracked_symbols()
            if universe_manager.get_cash_status().get("discovered"):
                cash_syms = universe_manager.get_universe("cash")
                seen_t = set(tracked)
                tracked = tracked + [s for s in cash_syms if s not in seen_t]
            with _cache_lock:
                has_missing = any(s not in _daily_cache for s in tracked if s not in _perm_failed_symbols)
            if has_missing:
                ensure_universe_cached(
                    tracked,
                    force_refresh=False,
                    max_workers=18 if _IS_RENDER else 24,
                    live_sync=False,
                )
        except Exception:
            pass


KEEPALIVE_INTERVAL_SEC = 420  # 7 minutes (< 15-min Render free-tier idle spin-down)
KEEPALIVE_OFFHOURS_SLEEP_SEC = 60
_last_keepalive_ping_ts: float = 0.0
_last_keepalive_status: Optional[str] = None


def is_market_keepalive_window(now_ist: Optional[dt.datetime] = None) -> bool:
    """True strictly during Mon-Fri 09:00 to 16:00 IST (9 AM to 4 PM IST weekdays only)."""
    ist = now_ist if now_ist is not None else get_current_ist_time()
    if ist.weekday() >= 5:  # 5=Saturday, 6=Sunday
        return False
    mins = ist.hour * 60 + ist.minute
    return (9 * 60) <= mins <= (16 * 60)


def get_keepalive_target_url() -> str:
    """Resolves external public URL (KEEPALIVE_URL or Render's RENDER_EXTERNAL_URL) + /health."""
    raw = (
        os.environ.get("KEEPALIVE_URL")
        or os.environ.get("RENDER_EXTERNAL_URL")
        or ""
    ).strip().rstrip("/")
    if not raw or not (raw.startswith("http://") or raw.startswith("https://")):
        return ""
    if raw.endswith("/health"):
        return raw
    return f"{raw}/health"


def _ping_keepalive_once(now_ist: Optional[dt.datetime] = None) -> Tuple[bool, str]:
    """Performs one external keep-alive GET strictly inside Mon-Fri 09:00-16:00 IST."""
    global _last_keepalive_ping_ts, _last_keepalive_status
    if not is_market_keepalive_window(now_ist):
        return False, "outside_market_hours"
    target = get_keepalive_target_url()
    if not target:
        return False, "no_external_url"
    try:
        req = urllib.request.Request(
            target,
            headers={"User-Agent": "StockScreener-KeepAlive/1.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            code = getattr(resp, "status", 200)
        _last_keepalive_ping_ts = time.time()
        _last_keepalive_status = f"ok:{code}"
        return True, f"ok:{code}"
    except Exception as exc:
        _last_keepalive_status = f"err:{exc}"
        return False, _last_keepalive_status


def _market_hours_keepalive_loop():
    """Keeps Render instance active via external-URL health ping every 7 min during 09:00-16:00 IST Mon-Fri."""
    while True:
        try:
            in_window = is_market_keepalive_window()
            if in_window and get_keepalive_target_url():
                _ping_keepalive_once()
                time.sleep(KEEPALIVE_INTERVAL_SEC)
            else:
                time.sleep(KEEPALIVE_OFFHOURS_SLEEP_SEC)
        except Exception:
            time.sleep(KEEPALIVE_OFFHOURS_SLEEP_SEC)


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
    ist_now = get_current_ist_time()
    in_win = is_market_keepalive_window(ist_now)
    if (
        in_win
        and "pytest" not in sys.modules
        and os.environ.get("SKIP_BG_WARMUP") != "1"
        and use_upstox_feed()
        and not _bg_fetch_active
        and not _is_candle_cache_warm()
    ):
        tracked = universe_manager.get_all_tracked_symbols()
        ensure_universe_cached(
            tracked,
            force_refresh=False,
            max_workers=18 if _IS_RENDER else 24,
            live_sync=False,
        )
    return jsonify({
        "status": "ok",
        "ist_time": ist_now.strftime("%Y-%m-%d %H:%M:%S IST"),
        "weekday": ist_now.weekday() < 5,
        "market_hours": in_win,
        "warm": _is_candle_cache_warm(),
        "bg_active": bool(_bg_fetch_active),
    }), 200


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("authenticated"):
        return redirect(url_for("index_page"))

    error = None
    if request.method == "POST":
        client_ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "local").split(",")[0].strip()
        now_ts = time.time()
        with _login_lock:
            attempts = [ts for ts in _login_attempts.get(client_ip, []) if (now_ts - ts) < 300.0]
            _login_attempts[client_ip] = attempts
            rate_limited = len(attempts) >= 12

        if rate_limited:
            error = "Too many login attempts. Please wait a few minutes and try again."
            return render_template("login.html", error=error), 429

        entered_password = request.form.get("password", "").strip()
        remember = request.form.get("remember") == "on"

        if hmac.compare_digest(entered_password.encode("utf-8"), SITE_PASSWORD.encode("utf-8")):
            with _login_lock:
                _login_attempts.pop(client_ip, None)
            session.permanent = remember
            session["authenticated"] = True
            return redirect(url_for("index_page"))
        else:
            with _login_lock:
                _login_attempts.setdefault(client_ip, []).append(now_ts)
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
    _sync_universe_globals()
    summary = universe_manager.get_metadata_summary()
    return jsonify({
        "nifty50_count": len(UNIVERSE_NIFTY50),
        "nifty100_count": len(UNIVERSE_NIFTY100),
        **summary,
    })


def _build_cache_status_dict(index_param: str) -> dict:
    norm_idx = universe_manager.normalize_index_param(index_param)
    universe = get_universe(norm_idx)
    total = len(universe)
    with _cache_lock:
        cached = 0
        upstox_cnt = 0
        perm_list = []
        transient_cnt = 0
        for sym in universe:
            if sym in _daily_cache:
                cached += 1
                if _symbol_feed.get(sym, "upstox") == "upstox":
                    upstox_cnt += 1
            elif sym in _perm_failed_symbols:
                perm_list.append(sym)
            elif sym in _transient_failed_at:
                transient_cnt += 1
    with _scan_cache_lock:
        funnel = dict(_SCAN_FUNNEL_CACHE.get(f"{norm_idx}_daily") or _SCAN_FUNNEL_CACHE.get(f"{norm_idx}_weekly") or {})
    meta_summary = universe_manager.get_metadata_summary()
    u_stats = upstox_client.get_stats()
    u_diag = upstox_client.get_token_diagnostics(reprobe_if_invalid=False)
    attempted_done = cached + len(perm_list)
    cash_pending = (norm_idx == "cash") and use_upstox_feed() and (not meta_summary.get("cash_discovered"))
    sec_ready = False if cash_pending else ((attempted_done >= total * 0.90) if total > 0 else True)
    sec_bg_active = bool(_bg_fetch_active or cash_pending) and (not sec_ready)
    if not cash_pending and not _bg_fetch_active and transient_cnt == 0 and cached > 0:
        sec_ready = True
    return {
        "index": norm_idx,
        "total": total,
        "cached": cached,
        "pct": round(min(100.0, (attempted_done / total) * 100), 1) if total > 0 else (0 if cash_pending else 100),
        "ready": sec_ready,
        "bg_active": sec_bg_active,
        "perm_failed": len(perm_list),
        "perm_failed_sample": perm_list[:10],
        "transient_failed": transient_cnt,
        "liq_eligible": funnel.get("liq_eligible"),
        "upstox_available": upstox_client.is_enabled(),
        "upstox_enabled": use_upstox_feed(),
        "active_source": get_active_data_source(),
        "upstox_diag": u_diag,
        "data_feed": "Upstox API v3 (Live)" if use_upstox_feed() else "Upstox Token Required",
        "live_latency_ms": _last_live_fetch_ms,
        "feed_breakdown": {
            "upstox": upstox_cnt,
            "yahoo": 0,
            "disk": 0,
        },
        "upstox_stats": u_stats,
        "meta_ready": True,
        "meta_bg_active": False,
        "mcap_known_count": meta_summary.get("mcap_known_count"),
        "mcap_missing_count": meta_summary.get("mcap_missing_count"),
        "universe_counts": {
            "nifty500": meta_summary.get("nifty500_count", len(UNIVERSE_NIFTY500)),
            "smallcap400": meta_summary.get("smallcap400_count", 0),
            "cash": meta_summary.get("cash_count", 0),
            "cash_discovered": bool(meta_summary.get("cash_discovered", False)),
        },
    }


def _apply_source_arg_if_present() -> Optional[str]:
    """Validates optional ?source= param (only Upstox API v3 is active)."""
    raw_src = (request.args.get("source") or "").strip()
    if not raw_src:
        return None
    norm = _normalize_data_source(raw_src)
    if not norm:
        return "Yahoo Finance has been disabled; only Upstox API v3 is active."
    return None


@app.route("/api/data-source", methods=["POST"])
def api_data_source():
    """Confirms active Upstox API v3 live feed and optionally triggers cache status."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    raw_src = payload.get("source") or request.form.get("source") or request.args.get("source") or "upstox"
    index_param = universe_manager.normalize_index_param(
        payload.get("index") or request.args.get("index") or "nifty500"
    )
    ok, err = set_active_data_source(raw_src, reset_caches=False)
    if not ok:
        return jsonify({
            "ok": False,
            "error": err or "Upstox API v3 token not configured.",
            "active_source": get_active_data_source(),
            "upstox_available": upstox_client.is_enabled(),
            "upstox_diag": upstox_client.get_token_diagnostics(reprobe_if_invalid=False),
        }), 400

    clear_scan_caches()
    return jsonify({
        "ok": True,
        "active_source": get_active_data_source(),
        "upstox_available": upstox_client.is_enabled(),
        "upstox_enabled": use_upstox_feed(),
        "section_warm": _is_section_cache_warm(index_param),
        "cache_status": _build_cache_status_dict(index_param),
    })


@app.route("/api/cache-status")
def api_cache_status():
    """Returns current cache population progress and failure funnel for the selected universe."""
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    return jsonify(_build_cache_status_dict(index_param))


# In-memory scanner results cache + lock + per-key compute locks (prevents duplicate concurrent scans)
_scan_cache_lock = threading.RLock()
_SCAN_44MA_CACHE: Dict[str, dict] = {}
_SCAN_ASCENDING_CACHE: Dict[str, dict] = {}
_SCAN_TRIANGLES_CACHE: Dict[str, dict] = {}
_SCAN_FALLING_WEDGE_CACHE: Dict[str, dict] = {}
_SCAN_DOWNWARD_CHANNEL_CACHE: Dict[str, dict] = {}
_SCAN_POLEFLAG_CACHE: Dict[str, dict] = {}
_SCAN_FUNNEL_CACHE: Dict[str, dict] = {}
_LAST_SCAN_TIME: Dict[str, float] = {}
_CHART_CACHE: Dict[str, dict] = {}
_compute_locks: Dict[str, threading.Lock] = {}
_compute_locks_mutex = threading.Lock()

_OVERLAY_STRIP_KEYS = (
    "upper_touches",
    "lower_touches",
    "upper_line_points",
    "lower_line_points",
    "flag_upper_line_points",
    "flag_lower_line_points",
    "triangle_overlay",
    "pole_overlay",
    "reject_reasons",
)


def _strip_overlay_fields(item: dict) -> dict:
    """Returns a shallow copy omitting chart-only polygon/touch arrays for fast table API payloads."""
    return {k: v for k, v in item.items() if k not in _OVERLAY_STRIP_KEYS}


def _strip_overlay_list(items: Optional[List[dict]]) -> List[dict]:
    return [_strip_overlay_fields(it) for it in (items or ())]


def _get_cached_scan(cache_dict: dict, cache_key: str, time_key: str) -> Optional[dict]:
    """
    When live Upstox feed is active, scan results are NEVER served from a stale TTL cache —
    always recomputed cleanly over fresh <1s live OHLCV (with per-symbol candle-signature memo).
    """
    if use_upstox_feed():
        return None
    norm_idx = cache_key.split("_", 1)[0]
    sec_warm = _is_section_cache_warm(norm_idx)
    ttl = 30 if (_bg_fetch_active and not sec_warm) else 300
    with _scan_cache_lock:
        val = cache_dict.get(cache_key)
        if val is None:
            return None
        if time.time() - _LAST_SCAN_TIME.get(time_key, 0) < ttl:
            return val
    return None


_pattern_memo_lock = threading.Lock()
_SYM_PATTERN_MEMO: Dict[Tuple[str, str], Tuple[tuple, Tuple[Optional[dict], ...]]] = {}


def clear_pattern_memo() -> None:
    with _pattern_memo_lock:
        _SYM_PATTERN_MEMO.clear()


def _candles_signature(candles: list) -> tuple:
    n = len(candles)
    first_d = str(candles[0][0])[:10]
    last_b = candles[-1]
    prev_b = candles[-2] if n > 1 else None
    return (
        n,
        first_d,
        str(last_b[0])[:10],
        last_b[1], last_b[2], last_b[3], last_b[4], last_b[5],
        prev_b[4] if prev_b else None,
        prev_b[5] if prev_b else None,
    )


def _clone_pat(p: Optional[dict]) -> Optional[dict]:
    return dict(p) if p is not None else None


def _safe_detect_pattern(detector_fn: Any, sym: str, comp_name: str, *args, **kwargs) -> Optional[dict]:
    try:
        return detector_fn(sym, comp_name, *args, **kwargs)
    except Exception as exc:
        print(f"Chart overlay detector warning ({sym}): {exc}")
        return None


def _memo_detect_all_patterns(
    sym: str,
    comp_name: str,
    candles: list,
    tf_norm: str,
) -> Tuple[Optional[dict], Optional[dict], Optional[dict], Optional[dict], Optional[dict]]:
    """
    Signature-keyed pattern detector memo: recomputes immediately on any live
    price/volume tick change while avoiding duplicate geometry math on unchanged bars.
    """
    if not candles:
        return None, None, None, None, None
    key = (sym.upper(), tf_norm)
    sig = _candles_signature(candles)
    with _pattern_memo_lock:
        hit = _SYM_PATTERN_MEMO.get(key)
    if hit is not None and hit[0] == sig:
        symm_r, asc_r, fw_r, dc_r, flag_r = hit[1]
        return (
            _clone_pat(symm_r),
            _clone_pat(asc_r),
            _clone_pat(fw_r),
            _clone_pat(dc_r),
            _clone_pat(flag_r),
        )

    symm = _safe_detect_pattern(strategies.detect_symmetrical_triangle, sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
    asc = _safe_detect_pattern(strategies.detect_ascending_triangle, sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
    fw = _safe_detect_pattern(strategies.detect_falling_wedge, sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
    dc = _safe_detect_pattern(strategies.detect_downward_channel, sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
    flag = _safe_detect_pattern(strategies.detect_pole_and_flag, sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)

    with _pattern_memo_lock:
        if len(_SYM_PATTERN_MEMO) >= 2500:
            _SYM_PATTERN_MEMO.clear()
        _SYM_PATTERN_MEMO[key] = (sig, (symm, asc, fw, dc, flag))

    return (
        _clone_pat(symm),
        _clone_pat(asc),
        _clone_pat(fw),
        _clone_pat(dc),
        _clone_pat(flag),
    )


def _get_compute_lock(key: str) -> threading.Lock:
    with _compute_locks_mutex:
        lk = _compute_locks.get(key)
        if lk is None:
            lk = threading.Lock()
            _compute_locks[key] = lk
        return lk


def clear_scan_caches_for_sections(sections) -> None:
    """Invalidates cached scan payloads only for the given section prefixes."""
    sec_set = set(sections or ())
    if not sec_set:
        return
    prefixes = tuple(f"{s}_" for s in sec_set)
    with _scan_cache_lock:
        for cache_dict in (
            _SCAN_44MA_CACHE,
            _SCAN_ASCENDING_CACHE,
            _SCAN_TRIANGLES_CACHE,
            _SCAN_FALLING_WEDGE_CACHE,
            _SCAN_DOWNWARD_CHANNEL_CACHE,
            _SCAN_POLEFLAG_CACHE,
            _SCAN_FUNNEL_CACHE,
        ):
            for k in [key for key in cache_dict if key.startswith(prefixes)]:
                cache_dict.pop(k, None)
        for tk in [
            key for key in _LAST_SCAN_TIME
            if any(f"_{s}_" in key or key.startswith(prefixes) for s in sec_set)
        ]:
            _LAST_SCAN_TIME.pop(tk, None)
    with _cache_lock:
        _CHART_CACHE.clear()


def clear_scan_caches():
    with _scan_cache_lock:
        _SCAN_44MA_CACHE.clear()
        _SCAN_ASCENDING_CACHE.clear()
        _SCAN_TRIANGLES_CACHE.clear()
        _SCAN_FALLING_WEDGE_CACHE.clear()
        _SCAN_DOWNWARD_CHANNEL_CACHE.clear()
        _SCAN_POLEFLAG_CACHE.clear()
        _SCAN_FUNNEL_CACHE.clear()
        _LAST_SCAN_TIME.clear()
    with _cache_lock:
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


def _apply_market_context(item_dict: dict, ctx: dict) -> None:
    """Attaches Stage-2, RS vs Nifty 50, VCP tightness, and Accumulation context to a signal."""
    item_dict["stage2"] = ctx.get("stage2", False)
    item_dict["above_sma200"] = ctx.get("above_sma200")
    item_dict["vcp_tight"] = ctx.get("vcp_tight", False)
    item_dict["accumulation_ratio"] = ctx.get("accumulation_ratio", 1.0)
    item_dict["rs_60d"] = ctx.get("rs_60d")
    if "confidence" in item_dict:
        conf = int(item_dict["confidence"])
        if ctx.get("stage2"):
            conf += 3
        if ctx.get("vcp_tight"):
            conf += 2
        if ctx.get("rs_60d") is not None and ctx["rs_60d"] >= 5.0:
            conf += 2
        item_dict["confidence"] = max(50, min(98, conf))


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
    bypass_scan_cache: bool = False,
    full_reload: bool = False,
    live_sync: bool = True,
) -> dict:
    norm_idx = universe_manager.normalize_index_param(index_param)
    allowed_statuses = [s.strip().lower() for s in status_filter.split(",") if s.strip()] if status_filter else []
    cache_key = f"{norm_idx}_{min_price}_{min_weekly_vol}_{min_daily_turnover}_{rising_only}_{green_only}_{strict_chartink}_{status_filter}"
    if not force_refresh and not bypass_scan_cache:
        cached = _get_cached_scan(_SCAN_44MA_CACHE, cache_key, f"44ma_{cache_key}")
        if cached is not None:
            return cached

    with _get_compute_lock(f"44ma_{cache_key}"):
        if not force_refresh and not bypass_scan_cache:
            cached = _get_cached_scan(_SCAN_44MA_CACHE, cache_key, f"44ma_{cache_key}")
            if cached is not None:
                return cached

        if norm_idx in ("smallcap400", "cash"):
            _sync_universe_globals()

        universe = get_universe(norm_idx)
        ensure_universe_cached(universe, force_refresh=force_refresh, full_reload=full_reload, live_sync=live_sync)
        bench_d, _ = get_cached_candles(BENCHMARK_SYMBOL, fetch_if_missing=False)

        both_results = []
        daily_results = []
        weekly_results = []
        prev_strong_daily = []
        prev_strong_weekly = []
        seen_canon = set()

        # Pure in-memory tight loop (zero ThreadPool/GIL overhead, zero blocking network I/O)
        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            if not d_candles:
                continue
            elig_ok, _ = universe_manager.passes_section_eligibility(
                sym, norm_idx, d_candles, seen_canon=seen_canon
            )
            if not elig_ok:
                continue

            comp_name = get_company_name(sym)
            mcap_cr = None
            avg_vol_20d = None
            ctx_d = None

            ps_eval = strategies.evaluate_44ma_prev_strong_candle(
                symbol=sym,
                company_name=comp_name,
                daily_candles=d_candles,
                weekly_candles=w_candles,
                min_price=min_price,
                min_weekly_vol=min_weekly_vol,
                min_daily_turnover=min_daily_turnover,
            )
            if ps_eval:
                mcap_cr = universe_manager.get_market_cap_cr(sym)
                avg_vol_20d = int(round(compute_avg_daily_volume(d_candles)))
                ctx_d = compute_market_context(d_candles, timeframe="daily", benchmark_candles=bench_d)
                for ps_key, target_list in (("daily", prev_strong_daily), ("weekly", prev_strong_weekly)):
                    ps_item = ps_eval.get(ps_key)
                    if ps_item is not None:
                        ps_item["market_cap_cr"] = mcap_cr
                        ps_item["avg_daily_volume"] = avg_vol_20d
                        ps_item["universe_section"] = norm_idx
                        _apply_market_context(ps_item, ctx_d)
                        target_list.append(ps_item)

            stock_eval = strategies.evaluate_44ma_stock(
                symbol=sym,
                company_name=comp_name,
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
                statuses_to_check = [stock_eval["status"].lower()]
                if stock_eval.get("daily_data"):
                    statuses_to_check.append(stock_eval["daily_data"]["status"].lower())
                if stock_eval.get("weekly_data"):
                    statuses_to_check.append(stock_eval["weekly_data"]["status"].lower())
                if not any(any(a in st for a in allowed_statuses) for st in statuses_to_check):
                    continue

            if mcap_cr is None:
                mcap_cr = universe_manager.get_market_cap_cr(sym)
            if avg_vol_20d is None:
                avg_vol_20d = int(round(compute_avg_daily_volume(d_candles)))
            if ctx_d is None:
                ctx_d = compute_market_context(d_candles, timeframe="daily", benchmark_candles=bench_d)
            stock_eval["market_cap_cr"] = mcap_cr
            stock_eval["avg_daily_volume"] = avg_vol_20d
            stock_eval["universe_section"] = norm_idx
            _apply_market_context(stock_eval, ctx_d)

            tf = stock_eval["timeframe"]
            if tf == "Both":
                both_results.append(stock_eval)
            elif tf == "Daily":
                daily_results.append(stock_eval)
            elif tf == "Weekly":
                weekly_results.append(stock_eval)

        both_results.sort(key=lambda s: (s["abs_distance"], -s.get("confidence", 0)))
        daily_results.sort(key=lambda s: (s["abs_distance"], -s.get("confidence", 0)))
        weekly_results.sort(key=lambda s: (s["abs_distance"], -s.get("confidence", 0)))
        prev_strong_daily.sort(key=lambda s: (0 if s.get("crossed_44ma") else 1, abs(s.get("prev_dist_pct", s["abs_distance"])), -s.get("prev_body_pct", 0.0)))
        prev_strong_weekly.sort(key=lambda s: (0 if s.get("crossed_44ma") else 1, abs(s.get("prev_dist_pct", s["abs_distance"])), -s.get("prev_body_pct", 0.0)))

        now_ist = get_current_ist_time()
        payload = {
            "last_updated": now_ist.strftime("%d-%b-%Y %I:%M %p IST"),
            "universe": norm_idx.upper(),
            "strategy": "44 MA Rising Stocks (-1.0% to +3.0%)",
            "dist_min": -1.0,
            "dist_max": 3.0,
            "total_scanned": len(universe),
            "market_regime": compute_nifty_regime(bench_d),
            "counts": {
                "both": len(both_results),
                "daily": len(daily_results),
                "weekly": len(weekly_results),
                "total_qualifying": len(both_results) + len(daily_results) + len(weekly_results),
                "prev_strong_daily": len(prev_strong_daily),
                "prev_strong_weekly": len(prev_strong_weekly),
            },
            "results": {
                "both": both_results,
                "daily": daily_results,
                "weekly": weekly_results,
                "prev_strong_daily": prev_strong_daily,
                "prev_strong_weekly": prev_strong_weekly,
            }
        }

        if universe or norm_idx not in ("smallcap400", "cash"):
            with _scan_cache_lock:
                _SCAN_44MA_CACHE[cache_key] = payload
                _LAST_SCAN_TIME[f"44ma_{cache_key}"] = time.time()
        return payload


def _sort_pattern_lists(all_items: list, confirmed_items: list, forming_items: list) -> None:
    all_items.sort(key=lambda x: (0 if "Breakout" in x["status"] or "Retest" in x["status"] else 1, -x["confidence"], x["abs_distance"]))
    confirmed_items.sort(key=lambda x: (-x["confidence"], x["abs_distance"]))
    forming_items.sort(key=lambda x: (-x["confidence"], x["abs_distance"]))


def _ensure_tf_scans_computed(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
    bypass_scan_cache: bool = False,
    full_reload: bool = False,
    live_sync: bool = True,
) -> Tuple[dict, dict, dict, dict, dict]:
    """
    Single-pass unified scanner computing Symmetrical, Ascending, Falling Wedge,
    Downward Channel, and Pole & Flag together in ONE loop per timeframe.
    Uses sub-second Upstox batch live sync + candle-signature memoization.
    """
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    cache_key = f"{norm_idx}_{tf_norm}"

    def _try_get_all_cached() -> Optional[Tuple[dict, dict, dict, dict, dict]]:
        tri_c = _get_cached_scan(_SCAN_TRIANGLES_CACHE, cache_key, f"triangles_{cache_key}")
        asc_c = _get_cached_scan(_SCAN_ASCENDING_CACHE, cache_key, f"ascending_{cache_key}")
        fw_c = _get_cached_scan(_SCAN_FALLING_WEDGE_CACHE, cache_key, f"falling_wedge_{cache_key}")
        dc_c = _get_cached_scan(_SCAN_DOWNWARD_CHANNEL_CACHE, cache_key, f"downward_channel_{cache_key}")
        flag_c = _get_cached_scan(_SCAN_POLEFLAG_CACHE, cache_key, f"poleflag_{cache_key}")
        if (
            tri_c is not None
            and asc_c is not None
            and fw_c is not None
            and dc_c is not None
            and flag_c is not None
        ):
            return tri_c, asc_c, fw_c, dc_c, flag_c
        return None

    if not force_refresh and not bypass_scan_cache:
        cached_tuple = _try_get_all_cached()
        if cached_tuple is not None:
            return cached_tuple

    with _get_compute_lock(f"unified_{cache_key}"):
        if not force_refresh and not bypass_scan_cache:
            cached_tuple = _try_get_all_cached()
            if cached_tuple is not None:
                return cached_tuple

        if norm_idx in ("smallcap400", "cash"):
            _sync_universe_globals()

        universe = get_universe(norm_idx)
        ensure_universe_cached(universe, force_refresh=force_refresh, full_reload=full_reload, live_sync=live_sync)
        bench_d, bench_w = get_cached_candles(BENCHMARK_SYMBOL, fetch_if_missing=False)
        is_weekly = (tf_norm == "weekly")
        bench_c = bench_w if is_weekly else bench_d
        market_regime = compute_nifty_regime(bench_d)

        sym_all, sym_conf, sym_form = [], [], []
        asc_all, asc_conf, asc_form = [], [], []
        fw_all, fw_conf, fw_form = [], [], []
        dc_all, dc_conf, dc_form = [], [], []
        flag_all, flag_conf, flag_form = [], [], []

        cached_cnt = 0
        liq_eligible_cnt = 0
        seen_canon = set()

        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            if not d_candles:
                continue
            cached_cnt += 1

            elig_ok, _ = universe_manager.passes_section_eligibility(
                sym, norm_idx, d_candles, seen_canon=seen_canon
            )
            if not elig_ok:
                continue

            candles = w_candles if is_weekly else d_candles
            if not candles or len(candles) < 17:
                continue

            liq_ok, _ = passes_basic_liquidity(
                candles,
                timeframe=tf_norm,
                daily_candles=d_candles,
            )
            if not liq_ok:
                continue

            liq_eligible_cnt += 1
            comp_name = get_company_name(sym)
            prev_day_vol = None
            avg_vol_20d = None
            mcap_cr = None
            ctx = None

            def _enrich_item(item_dict: dict) -> None:
                nonlocal prev_day_vol, avg_vol_20d, mcap_cr, ctx
                if ctx is None:
                    prev_day_vol = get_prev_day_volume(d_candles)
                    avg_vol_20d = int(round(compute_avg_daily_volume(d_candles)))
                    mcap_cr = universe_manager.get_market_cap_cr(sym)
                    ctx = compute_market_context(candles, timeframe=tf_norm, benchmark_candles=bench_c)
                item_dict["prev_day_volume"] = prev_day_vol
                item_dict["avg_daily_volume"] = avg_vol_20d
                item_dict["market_cap_cr"] = mcap_cr
                item_dict["universe_section"] = norm_idx
                _apply_market_context(item_dict, ctx)

            symm, asc, fw, dc, flag = _memo_detect_all_patterns(sym, comp_name, candles, tf_norm)
            if symm:
                _enrich_item(symm)
                sym_all.append(symm)
                if symm["status"] in ("Confirmed Breakout", "Retest Entry"):
                    sym_conf.append(symm)
                elif symm["status"] == "Forming":
                    sym_form.append(symm)

            if asc:
                _enrich_item(asc)
                asc_all.append(asc)
                if asc["status"] in ("Confirmed Breakout", "Retest Entry"):
                    asc_conf.append(asc)
                elif asc["status"] == "Forming":
                    asc_form.append(asc)

            if fw:
                _enrich_item(fw)
                fw_all.append(fw)
                if fw["status"] in ("Confirmed Breakout", "Retest Entry"):
                    fw_conf.append(fw)
                elif fw["status"] == "Forming":
                    fw_form.append(fw)

            if dc:
                _enrich_item(dc)
                dc_all.append(dc)
                if dc["status"] in ("Confirmed Breakout", "Retest Entry"):
                    dc_conf.append(dc)
                elif dc["status"] == "Forming":
                    dc_form.append(dc)

            if flag:
                _enrich_item(flag)
                flag_all.append(flag)
                if flag["status"] in ("Pole & Flag Breakout", "Pole & Flag Retest"):
                    flag_conf.append(flag)
                elif flag["status"] == "Pole & Flag Forming":
                    flag_form.append(flag)

        _sort_pattern_lists(sym_all, sym_conf, sym_form)
        _sort_pattern_lists(asc_all, asc_conf, asc_form)
        _sort_pattern_lists(fw_all, fw_conf, fw_form)
        _sort_pattern_lists(dc_all, dc_conf, dc_form)
        _sort_pattern_lists(flag_all, flag_conf, flag_form)

        now_ts = time.time()
        updated_str = get_current_ist_time().strftime("%d-%b-%Y %I:%M %p IST")
        tf_cap = tf_norm.capitalize()
        funnel_info = {
            "total": len(universe),
            "cached": cached_cnt,
            "liq_eligible": liq_eligible_cnt,
        }

        tri_payload = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "market_regime": market_regime,
            "symmetrical": sym_all,
            "symmetrical_confirmed": sym_conf,
            "symmetrical_pre": sym_form,
            "confirmed_breakouts": sym_conf,
            "pre_breakouts": sym_form,
            "counts": {
                "symmetrical": len(sym_all),
                "symmetrical_confirmed": len(sym_conf),
                "symmetrical_pre": len(sym_form),
                "confirmed_breakouts": len(sym_conf),
                "pre_breakouts": len(sym_form),
                "total_patterns": len(sym_all),
            },
        }
        asc_payload = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "market_regime": market_regime,
            "results": asc_all,
            "confirmed": asc_conf,
            "forming": asc_form,
            "counts": {"total": len(asc_all), "confirmed": len(asc_conf), "forming": len(asc_form)},
        }
        fw_payload = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "market_regime": market_regime,
            "results": fw_all,
            "confirmed": fw_conf,
            "forming": fw_form,
            "counts": {"total": len(fw_all), "confirmed": len(fw_conf), "forming": len(fw_form)},
        }
        dc_payload = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "market_regime": market_regime,
            "results": dc_all,
            "confirmed": dc_conf,
            "forming": dc_form,
            "counts": {"total": len(dc_all), "confirmed": len(dc_conf), "forming": len(dc_form)},
        }
        flag_payload = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "market_regime": market_regime,
            "results": flag_all,
            "confirmed_breakouts": flag_conf,
            "pre_breakouts": flag_form,
            "counts": {"total": len(flag_all), "confirmed": len(flag_conf), "pre_breakout": len(flag_form)},
        }

        if universe or norm_idx not in ("smallcap400", "cash"):
            with _scan_cache_lock:
                _SCAN_FUNNEL_CACHE[cache_key] = funnel_info
                _SCAN_TRIANGLES_CACHE[cache_key] = tri_payload
                _SCAN_ASCENDING_CACHE[cache_key] = asc_payload
                _SCAN_FALLING_WEDGE_CACHE[cache_key] = fw_payload
                _SCAN_DOWNWARD_CHANNEL_CACHE[cache_key] = dc_payload
                _SCAN_POLEFLAG_CACHE[cache_key] = flag_payload
                _LAST_SCAN_TIME[f"triangles_{cache_key}"] = now_ts
                _LAST_SCAN_TIME[f"ascending_{cache_key}"] = now_ts
                _LAST_SCAN_TIME[f"falling_wedge_{cache_key}"] = now_ts
                _LAST_SCAN_TIME[f"downward_channel_{cache_key}"] = now_ts
                _LAST_SCAN_TIME[f"poleflag_{cache_key}"] = now_ts

        return tri_payload, asc_payload, fw_payload, dc_payload, flag_payload


def run_scan_triangles(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
    bypass_scan_cache: bool = False,
    full_reload: bool = False,
) -> dict:
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    return _ensure_tf_scans_computed(
        norm_idx, tf_norm, force_refresh=force_refresh,
        bypass_scan_cache=bypass_scan_cache, full_reload=full_reload,
    )[0]


def run_scan_ascending(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
    bypass_scan_cache: bool = False,
    full_reload: bool = False,
) -> dict:
    """Scans for high-conviction Ascending Triangles (flat ceiling + rising higher lows)."""
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    return _ensure_tf_scans_computed(
        norm_idx, tf_norm, force_refresh=force_refresh,
        bypass_scan_cache=bypass_scan_cache, full_reload=full_reload,
    )[1]


def run_scan_falling_wedge(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
    bypass_scan_cache: bool = False,
    full_reload: bool = False,
) -> dict:
    """Scans for high-conviction Falling Wedges (StockEdge green converging wedge)."""
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    return _ensure_tf_scans_computed(
        norm_idx, tf_norm, force_refresh=force_refresh,
        bypass_scan_cache=bypass_scan_cache, full_reload=full_reload,
    )[2]


def run_scan_downward_channel(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
    bypass_scan_cache: bool = False,
    full_reload: bool = False,
) -> dict:
    """Scans for high-conviction Downward Channels (StockEdge purple parallel falling channel)."""
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    return _ensure_tf_scans_computed(
        norm_idx, tf_norm, force_refresh=force_refresh,
        bypass_scan_cache=bypass_scan_cache, full_reload=full_reload,
    )[3]


def run_scan_pole_and_flag(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
    bypass_scan_cache: bool = False,
    full_reload: bool = False,
) -> dict:
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    return _ensure_tf_scans_computed(
        norm_idx, tf_norm, force_refresh=force_refresh,
        bypass_scan_cache=bypass_scan_cache, full_reload=full_reload,
    )[4]


def warm_all_scanners(bypass_scan_cache: bool = False):
    """
    Pre-computes Daily pattern scans, 44 MA, and Weekly pattern scans across
    Nifty 500 and Smallcap 400.
    When bypass_scan_cache=True, overwrites existing caches in place so users never see an empty state.
    """
    try:
        curated_secs = ("nifty500", "smallcap400")
        for sec in curated_secs:
            if sec != "nifty500" and not get_universe(sec):
                continue
            _ensure_tf_scans_computed(sec, "daily", bypass_scan_cache=bypass_scan_cache)
            time.sleep(0.01)
            run_scan_44ma(sec, bypass_scan_cache=bypass_scan_cache)
            time.sleep(0.01)
            _ensure_tf_scans_computed(sec, "weekly", bypass_scan_cache=bypass_scan_cache)
            time.sleep(0.01)

        if bypass_scan_cache:
            with _scan_cache_lock:
                tri_keys = list(_SCAN_TRIANGLES_CACHE.keys())
                ma_keys = list(_SCAN_44MA_CACHE.keys())

            for k in tri_keys:
                if "_" not in k:
                    continue
                idx, tf_key = k.rsplit("_", 1)
                if idx not in curated_secs and tf_key in ("daily", "weekly"):
                    _ensure_tf_scans_computed(idx, tf_key, bypass_scan_cache=True)
                    time.sleep(0.01)

            default_suffix = f"_{MIN_SCAN_PRICE}_0_{MIN_AVG_DAILY_TURNOVER_INR}_True_True_False_"
            stale_ma_keys: List[str] = []
            for k in ma_keys:
                idx = k.split("_", 1)[0]
                if k == f"{idx}{default_suffix}":
                    if idx not in curated_secs:
                        run_scan_44ma(idx, bypass_scan_cache=True)
                        time.sleep(0.01)
                else:
                    stale_ma_keys.append(k)

            if stale_ma_keys:
                with _scan_cache_lock:
                    for k in stale_ma_keys:
                        _SCAN_44MA_CACHE.pop(k, None)
                        _LAST_SCAN_TIME.pop(f"44ma_{k}", None)

            with _cache_lock:
                _CHART_CACHE.clear()

        gc.collect()
        print("All strategy scans pre-computed and cached in memory!")
    except Exception as e:
        print(f"Background pre-scan error: {e}")


def _pack_stripped_scan(scan_dict: dict, list_keys: Tuple[str, ...]) -> dict:
    """Returns a response copy with chart-only overlay arrays omitted from table lists."""
    out = dict(scan_dict)
    for lk in list_keys:
        if lk in out:
            out[lk] = _strip_overlay_list(out[lk])
    return out


def _csv_safe_cell(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if s.startswith(("=", "+", "@", "\t", "\r")):
            return "'" + val
        if s.startswith("-"):
            try:
                float(s)
            except ValueError:
                return "'" + val
    return val


def _filter_rows_by_criteria(
    rows: List[dict],
    min_vol: float = 0.0,
    min_conf: float = 0.0,
    trend: str = "all",
) -> List[dict]:
    out = []
    for r in rows:
        if min_vol > 0 and float(r.get("vol_ratio") or 0.0) < min_vol:
            continue
        if min_conf > 0 and float(r.get("confidence") or 0.0) < min_conf:
            continue
        if trend == "stage2" and not r.get("stage2"):
            continue
        elif trend == "rs_pos":
            rs_val = r.get("rs_60d")
            if rs_val is None or float(rs_val) <= 0.0:
                continue
        elif trend == "vcp" and not r.get("vcp_tight"):
            continue
        out.append(r)
    return out


@app.route("/api/bootstrap")
def api_bootstrap():
    """
    Unified fast-paint endpoint loading multiple strategy tabs in ONE HTTP request:
      - scope='daily': all Daily patterns + 44 MA (Daily & Weekly) + funnel + cache status
      - scope='weekly': all Weekly patterns + funnel + cache status
      - scope='all': Daily + Weekly patterns + 44 MA + funnel + cache status
    """
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    scope = request.args.get("scope", "daily").lower().strip()
    force_refresh = request.args.get("refresh") == "1"
    full_reload = request.args.get("full") == "1"
    allow_live_sync = request.args.get("live", "1") != "0"

    payload: Dict[str, Any] = {"index": index_param, "scope": scope}

    def _pack_tf(tf_key: str, do_refresh: bool, do_bypass: bool = False, do_live_sync: bool = True) -> dict:
        tri, asc, fw, dc, flag = _ensure_tf_scans_computed(
            index_param,
            tf_key,
            force_refresh=do_refresh,
            bypass_scan_cache=do_bypass,
            full_reload=full_reload,
            live_sync=do_live_sync,
        )
        return {
            "last_updated": tri.get("last_updated", ""),
            "funnel": tri.get("funnel", {}),
            "market_regime": tri.get("market_regime"),
            "symmetrical": {
                "confirmed": _strip_overlay_list(tri.get("symmetrical_confirmed", [])),
                "forming": _strip_overlay_list(tri.get("symmetrical_pre", [])),
            },
            "ascending": {
                "confirmed": _strip_overlay_list(asc.get("confirmed", [])),
                "forming": _strip_overlay_list(asc.get("forming", [])),
            },
            "falling_wedge": {
                "confirmed": _strip_overlay_list(fw.get("confirmed", [])),
                "forming": _strip_overlay_list(fw.get("forming", [])),
            },
            "downward_channel": {
                "confirmed": _strip_overlay_list(dc.get("confirmed", [])),
                "forming": _strip_overlay_list(dc.get("forming", [])),
            },
            "pole_and_flag": {
                "confirmed": _strip_overlay_list(flag.get("confirmed_breakouts", [])),
                "forming": _strip_overlay_list(flag.get("pre_breakouts", [])),
            },
        }

    live_synced = False
    refreshed_once = False
    if scope in ("daily", "all"):
        d_pack = _pack_tf("daily", do_refresh=force_refresh, do_bypass=False, do_live_sync=allow_live_sync)
        live_synced = allow_live_sync
        refreshed_once = force_refresh
        payload["daily"] = d_pack
        if request.args.get("ma", "1") != "0":
            ma = run_scan_44ma(
                index_param=index_param,
                rising_only=True,
                green_only=True,
                force_refresh=False,
                bypass_scan_cache=force_refresh,
                live_sync=False,
            )
            payload["ma44"] = ma.get("results", {})
            payload["market_regime"] = d_pack.get("market_regime") or ma.get("market_regime")
        else:
            payload["market_regime"] = d_pack.get("market_regime")
        payload["last_updated"] = d_pack.get("last_updated", "")

    if scope in ("weekly", "all"):
        w_pack = _pack_tf(
            "weekly",
            do_refresh=(force_refresh and not refreshed_once),
            do_bypass=(force_refresh and refreshed_once),
            do_live_sync=(allow_live_sync and not live_synced),
        )
        payload["weekly"] = w_pack
        if scope == "weekly" and request.args.get("ma") == "1":
            ma_w = run_scan_44ma(
                index_param=index_param,
                rising_only=True,
                green_only=True,
                force_refresh=False,
                bypass_scan_cache=force_refresh,
                live_sync=False,
            )
            payload["ma44"] = ma_w.get("results", {})
        if not payload.get("last_updated"):
            payload["last_updated"] = w_pack.get("last_updated", "")
        if not payload.get("market_regime"):
            payload["market_regime"] = w_pack.get("market_regime")

    payload["live_latency_ms"] = _last_live_fetch_ms
    payload["cache_status"] = _build_cache_status_dict(index_param)
    return jsonify(payload)


@app.route("/api/scanner/44ma")
def api_scanner_44ma():
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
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
    full_reload = request.args.get("full") == "1"
    status_filter = request.args.get("statuses", "")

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
        full_reload=full_reload,
    )
    return jsonify(res)


@app.route("/api/scanner/triangles")
def api_scanner_triangles():
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"
    full_reload = request.args.get("full") == "1"

    res = run_scan_triangles(
        index_param=index_param, tf=tf, force_refresh=force_refresh, full_reload=full_reload
    )
    return jsonify(_pack_stripped_scan(
        res,
        ("symmetrical", "symmetrical_confirmed", "symmetrical_pre", "confirmed_breakouts", "pre_breakouts"),
    ))


@app.route("/api/scanner/ascending")
def api_scanner_ascending():
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"
    full_reload = request.args.get("full") == "1"

    res = run_scan_ascending(
        index_param=index_param, tf=tf, force_refresh=force_refresh, full_reload=full_reload
    )
    return jsonify(_pack_stripped_scan(res, ("results", "confirmed", "forming")))


@app.route("/api/scanner/falling_wedge")
def api_scanner_falling_wedge():
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"
    full_reload = request.args.get("full") == "1"

    res = run_scan_falling_wedge(
        index_param=index_param, tf=tf, force_refresh=force_refresh, full_reload=full_reload
    )
    return jsonify(_pack_stripped_scan(res, ("results", "confirmed", "forming")))


@app.route("/api/scanner/downward_channel")
def api_scanner_downward_channel():
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"
    full_reload = request.args.get("full") == "1"

    res = run_scan_downward_channel(
        index_param=index_param, tf=tf, force_refresh=force_refresh, full_reload=full_reload
    )
    return jsonify(_pack_stripped_scan(res, ("results", "confirmed", "forming")))


@app.route("/api/scanner/pole_and_flag")
def api_scanner_pole_and_flag():
    err = _apply_source_arg_if_present()
    if err:
        return jsonify({"error": err}), 400
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"
    full_reload = request.args.get("full") == "1"

    res = run_scan_pole_and_flag(
        index_param=index_param, tf=tf, force_refresh=force_refresh, full_reload=full_reload
    )
    return jsonify(_pack_stripped_scan(res, ("results", "confirmed_breakouts", "pre_breakouts")))


@app.route("/api/export/csv")
def api_export_csv():
    """Exports scan results as a sanitized CSV without Entry/SL/Target/R:R columns."""
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    strategy = request.args.get("strategy", "symmetrical").lower().strip()
    tf_raw = request.args.get("timeframe", "daily").lower().strip()
    tf_norm = "weekly" if tf_raw == "weekly" else "daily"
    filter_mode = request.args.get("filter", "all").lower().strip()
    trend = request.args.get("trend", "all").lower().strip()
    try:
        min_vol = float(request.args.get("min_vol", 0) or 0)
    except ValueError:
        min_vol = 0.0
    try:
        min_conf = float(request.args.get("min_conf", 0) or 0)
    except ValueError:
        min_conf = 0.0

    buf = io.StringIO()
    writer = csv.writer(buf)

    if strategy in ("44ma", "ma44"):
        rising_only = request.args.get("rising_only", "1") == "1"
        green_only = request.args.get("green_only", "1") == "1"
        strict_chartink = request.args.get("strict_chartink", "0") == "1"
        res = run_scan_44ma(
            index_param=index_param,
            rising_only=rising_only,
            green_only=green_only,
            strict_chartink=strict_chartink,
        )
        groups = res.get("results", {})
        if filter_mode in ("both", "prev_strong_daily", "prev_strong_weekly"):
            selected_keys = (filter_mode,)
        elif filter_mode == "daily":
            selected_keys = ("both", "daily")
        elif filter_mode == "weekly":
            selected_keys = ("both", "weekly")
        elif filter_mode in ("breakout", "formation"):
            selected_keys = ("both", tf_norm)
        elif tf_raw == "weekly":
            selected_keys = ("both", "weekly", "prev_strong_weekly")
        else:
            selected_keys = ("both", "daily", "weekly", "prev_strong_daily", "prev_strong_weekly")

        rows_with_cat: List[Tuple[str, dict]] = []
        sub_key = f"{tf_norm}_data"
        for gk in selected_keys:
            for it in groups.get(gk, []):
                row_item = it
                if gk == "both" and isinstance(it.get(sub_key), dict):
                    row_item = {**it, **it[sub_key], "timeframe": it.get("timeframe", "Both")}
                st_str = str(row_item.get("status", ""))
                if filter_mode == "breakout" and "Above" not in st_str:
                    continue
                if filter_mode == "formation" and "Above" in st_str:
                    continue
                rows_with_cat.append((gk, row_item))

        filtered_items = _filter_rows_by_criteria([r for _, r in rows_with_cat], min_vol=min_vol, min_conf=min_conf, trend=trend)
        keep_ids = {id(it) for it in filtered_items}

        writer.writerow([
            "Symbol", "Company", "Category", "Timeframe", "Status", "CMP", "MA44",
            "Distance %", "Day Change %", "Volume Ratio", "Confidence",
            "Stage 2", "RS 60d %", "VCP Tight", "Accumulation Ratio", "Market Cap (Cr)",
        ])
        for gk, it in rows_with_cat:
            if id(it) not in keep_ids:
                continue
            writer.writerow([_csv_safe_cell(v) for v in (
                it.get("symbol", ""),
                it.get("company", ""),
                gk,
                it.get("timeframe", ""),
                it.get("status", ""),
                it.get("cmp", ""),
                it.get("ma44", ""),
                it.get("distance_pct", ""),
                it.get("day_change_pct", ""),
                it.get("vol_ratio", ""),
                it.get("confidence", ""),
                "Yes" if it.get("stage2") else "No",
                it.get("rs_60d", ""),
                "Yes" if it.get("vcp_tight") else "No",
                it.get("accumulation_ratio", ""),
                it.get("market_cap_cr", ""),
            )])
        dl_name = f"scanner_{index_param}_44ma.csv"
    else:
        strat_map = {
            "symmetrical": (run_scan_triangles, "symmetrical", "symmetrical_confirmed", "symmetrical_pre"),
            "triangles": (run_scan_triangles, "symmetrical", "symmetrical_confirmed", "symmetrical_pre"),
            "ascending": (run_scan_ascending, "results", "confirmed", "forming"),
            "falling_wedge": (run_scan_falling_wedge, "results", "confirmed", "forming"),
            "downward_channel": (run_scan_downward_channel, "results", "confirmed", "forming"),
            "pole_and_flag": (run_scan_pole_and_flag, "results", "confirmed_breakouts", "pre_breakouts"),
        }
        fn, k_all, k_conf, k_form = strat_map.get(strategy, strat_map["symmetrical"])
        res = fn(index_param=index_param, tf=tf_norm)
        if filter_mode in ("confirmed", "breakout"):
            rows = res.get(k_conf, [])
        elif filter_mode in ("forming", "pre", "watchlist"):
            rows = res.get(k_form, [])
        else:
            rows = res.get(k_all, [])
        rows = _filter_rows_by_criteria(rows, min_vol=min_vol, min_conf=min_conf, trend=trend)

        writer.writerow([
            "Symbol", "Company", "Strategy", "Timeframe", "Status", "Pattern Stage",
            "CMP", "Breakout Level", "Support Level", "Distance %", "Volume Ratio",
            "Confidence", "Pattern Bars", "Stage 2", "RS 60d %", "VCP Tight",
            "Accumulation Ratio", "Overhead Resistance", "Overhead Gap %", "Market Cap (Cr)",
        ])
        for it in rows:
            writer.writerow([_csv_safe_cell(v) for v in (
                it.get("symbol", ""),
                it.get("company", ""),
                it.get("pattern", strategy),
                it.get("timeframe", tf_norm.capitalize()),
                it.get("status", ""),
                it.get("development_stage") or it.get("entry_type", ""),
                it.get("cmp", ""),
                it.get("resistance_level", ""),
                it.get("support_level", ""),
                it.get("distance_pct", ""),
                it.get("vol_ratio", ""),
                it.get("confidence", ""),
                it.get("pattern_bars", ""),
                "Yes" if it.get("stage2") else "No",
                it.get("rs_60d", ""),
                "Yes" if it.get("vcp_tight") else "No",
                it.get("accumulation_ratio", ""),
                it.get("overhead_resistance", ""),
                it.get("overhead_gap_pct", ""),
                it.get("market_cap_cr", ""),
            )])
        dl_name = f"scanner_{index_param}_{strategy}_{tf_norm}.csv"

    csv_bytes = buf.getvalue().encode("utf-8")
    return Response(
        csv_bytes,
        status=200,
        headers={
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": f'attachment; filename="{dl_name}"',
        },
    )


@app.route("/api/debug/<symbol>")
def api_debug_symbol(symbol: str):
    sym = symbol.upper()
    strategy = request.args.get("strategy", "symmetrical").lower()
    tf = request.args.get("timeframe", "daily").lower().strip()

    d_candles, w_candles = get_cached_candles(sym, live_refresh=True)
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
    )
    meta = universe_manager.get_symbol_metadata(sym)
    avg_vol = int(round(compute_avg_daily_volume(d_candles))) if d_candles else 0
    return jsonify({
        "symbol": sym,
        "company": comp_name,
        "strategy": strategy,
        "timeframe": tf.capitalize(),
        "bars_analyzed": len(candles),
        "market_cap_cr": meta.get("market_cap_cr"),
        "avg_daily_volume": avg_vol,
        "universe_section": universe_manager.get_symbol_section(sym),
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
    with _scan_cache_lock:
        cache_items = list(cache_dict.items())
    for ck, scan_dict in cache_items:
        if suffix and not ck.endswith(suffix):
            continue
        if not scan_dict:
            continue
        for lk in list_keys:
            hit = _find_cached_pattern(scan_dict, lk, sym)
            if hit is not None:
                return hit
    return None


def _earliest_pattern_date(pat_obj: Optional[dict]) -> str:
    if not pat_obj:
        return ""
    dates = []
    for k in ("pole_base_date", "pattern_start_date"):
        v = str(pat_obj.get(k) or "")[:10]
        if v:
            dates.append(v)
    for k in ("upper_line_points", "lower_line_points", "flag_upper_line_points", "flag_lower_line_points"):
        pts = pat_obj.get(k)
        if pts and isinstance(pts, list):
            v = str(pts[0].get("time") or "")[:10] if isinstance(pts[0], dict) else ""
            if v:
                dates.append(v)
    ov = pat_obj.get("triangle_overlay") or {}
    for k in ("upper", "lower"):
        pts = ov.get(k)
        if pts and isinstance(pts, list):
            v = str(pts[0].get("time") or "")[:10] if isinstance(pts[0], dict) else ""
            if v:
                dates.append(v)
    return min(dates) if dates else ""


@app.route("/api/chart/<symbol>")
def api_chart(symbol: str):
    """
    Interactive TradingView Lightweight Chart endpoint.
    Always pulls fresh live Upstox OHLC when active (zero live cache), detects
    all chart pattern overlays cleanly, and ensures full pattern spans fit on canvas.
    """
    sym = symbol.upper()
    tf_in = request.args.get("tf", "daily").lower().strip()
    strategy = request.args.get("strategy", "").lower().strip()
    tf = "weekly" if tf_in == "weekly" else "daily"

    live_mode = use_upstox_feed()
    cache_key = f"{sym}_{tf}_{strategy}"
    if not live_mode:
        with _cache_lock:
            cached_payload = _CHART_CACHE.get(cache_key)
        if cached_payload is not None:
            return jsonify(cached_payload)

    d_candles, w_candles = get_cached_candles(sym, live_refresh=True)
    candles = w_candles if tf == "weekly" else d_candles
    if not candles:
        return jsonify({"error": f"No candle data for {sym}"}), 404

    comp_name = get_company_name(sym)
    bench_d, bench_w = get_cached_candles(BENCHMARK_SYMBOL, fetch_if_missing=False)
    bench_c = bench_w if tf == "weekly" else bench_d
    market_ctx = compute_market_context(candles, timeframe=tf, benchmark_candles=bench_c)

    symm, asc, falling_wedge, downward_channel, poleflag = _memo_detect_all_patterns(
        sym, comp_name, candles, tf
    )

    slice_cap = 300 if tf == "weekly" else 340
    disp_cap = 220 if tf == "weekly" else 260
    ma_slice = candles[-slice_cap:] if len(candles) > slice_cap else candles
    closes = [c[4] for c in ma_slice]
    highs = [c[2] for c in ma_slice]
    lows = [c[3] for c in ma_slice]
    ma44_series = strategies.calculate_ma44(closes)
    ma44_high_series = strategies.calculate_ma44_high(highs)

    # Expand display window so no pattern start / bull pole is ever clipped off the left edge
    earliest_dates = [
        _earliest_pattern_date(p)
        for p in (symm, asc, falling_wedge, downward_channel, poleflag)
        if p
    ]
    earliest_dates = [d for d in earliest_dates if d]
    display_len = min(len(ma_slice), disp_cap)
    if earliest_dates:
        min_start = min(earliest_dates)
        for idx_s, bar_s in enumerate(ma_slice):
            if str(bar_s[0])[:10] >= min_start:
                needed_len = min(len(ma_slice), (len(ma_slice) - idx_s) + 12)
                if needed_len > display_len:
                    display_len = needed_len
                break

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

    payload = {
        "symbol": sym,
        "company": comp_name,
        "timeframe": tf,
        "live_latency_ms": _last_live_fetch_ms,
        "candles": candle_data,
        "ma44_line": ma_line_data,
        "ma44_high_line": ma_high_line_data,
        "current_ma44": current_ma,
        "current_ma44_high": current_ma_high,
        "cmp": cmp_price,
        "status_44ma": status_44ma,
        "distance_pct": dist_pct,
        "market_context": market_ctx,
        "ascending_pattern": asc,
        "symmetrical_pattern": symm,
        "falling_wedge_pattern": falling_wedge,
        "downward_channel_pattern": downward_channel,
        "pole_and_flag_pattern": poleflag,
    }

    if not live_mode:
        with _cache_lock:
            if len(_CHART_CACHE) >= 80:
                _CHART_CACHE.pop(next(iter(_CHART_CACHE)), None)
            _CHART_CACHE[cache_key] = payload

    return jsonify(payload)


# Start background warmup & periodic refresh ONLY after all functions and caches are defined
if "pytest" not in sys.modules and os.environ.get("SKIP_BG_WARMUP") != "1":
    threading.Thread(target=background_cache_warmup, daemon=True).start()
    threading.Thread(target=_background_scan_loop, daemon=True).start()
    threading.Thread(target=_market_hours_keepalive_loop, daemon=True).start()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"\n=======================================================")
    print(f"  Stock Screener Active at http://0.0.0.0:{port}")
    print(f"=======================================================\n")
    app.run(host="0.0.0.0", port=port, debug=False)
