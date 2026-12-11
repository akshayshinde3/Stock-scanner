"""
app.py — High-Conviction Chart Pattern & 44 MA Stock Screener
=============================================================
A responsive, low-memory stock screener for Indian NSE traders:
  - Universe: Nifty 50, Nifty 100, Nifty 500, Midcap 150, Smallcap 250
  - 5-year Daily & Weekly OHLCV from Yahoo Finance (.NS tickers) with gzip cache
  - Strategies:
      * Symmetrical Triangle (Converging Coil Breakout & Retest)
      * Ascending Triangle (Flat Ceiling + Rising Higher Lows)
      * Falling Wedge (StockEdge Green Converging Bullish Wedge)
      * Downward Channel (StockEdge Purple Parallel Channel Breakout)
      * Bull Pole & Flag (Daily & Weekly Strong-Body Channel)
      * 44 MA Touch & Near (-1.0% to +3.0% Chartink PMPatil + Pullback)
  - Interactive Lightweight Charts with Shaded Polygons & Clean Confirmed / Formation Signals
  - Fast Render-Only Engine (range=2y + incremental range=5d Yahoo deltas + single-pass scan)
  - Rule Diagnostics (/api/debug/<symbol>)
"""

import os
import gc
import time
import gzip
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
from typing import Dict, List, Optional, Tuple, Any
import requests
from flask import Flask, jsonify, request, render_template, Response, session, redirect, url_for

import strategies
import universe_manager
from patterns.geometry import (
    resample_to_weekly,
    merge_daily_and_weekly_delta,
    get_prev_day_volume,
    compute_avg_daily_volume,
    passes_basic_liquidity,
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
UNIVERSE_MIDCAP = universe_manager.get_universe("midcap")
UNIVERSE_SMALLCAP = universe_manager.get_universe("smallcap")
UNIVERSE_MIDSMALL400 = universe_manager.get_universe("midsmall400")
ALL_TRACKED_SYMBOLS: List[str] = universe_manager.get_all_tracked_symbols()


def get_universe(index_param: str) -> List[str]:
    """Returns the universe list for a given index parameter."""
    return universe_manager.get_universe(index_param)


def get_company_name(symbol: str) -> str:
    return universe_manager.get_company_name(symbol)


# ═══════════════════════════════════════════════════════════════════════════
# Candle Cache & Data Fetching (3 to 5 years of daily data for weekly patterns)
# ═══════════════════════════════════════════════════════════════════════════
PERSISTENT_DIR = "/data" if os.path.isdir("/data") else DATA_DIR
CACHE_GZ_FILE = os.path.join(PERSISTENT_DIR, "candle_cache.json.gz")
FALLBACK_GZ_FILE = os.path.join(DATA_DIR, "candle_cache.json.gz")
CACHE_JSON_FILE = os.path.join(PERSISTENT_DIR, "eod_cache.json")

SYMBOL_MAP = universe_manager.SYMBOL_MAP

DAILY_CACHE_MAX_BARS = 300   # ~14.5 months daily (bounds RAM for Render 512MB while covering 200B bases)
WEEKLY_CACHE_MAX_BARS = 260  # ~5 years weekly
_PERM_RETRY_COOLDOWN = 21600.0  # 6 hours backoff only for true HTTP 404 / delisted tickers
_TRANSIENT_RETRY_COOLDOWN = 180.0  # 3 minutes retry for Yahoo 429 rate-limits / network glitches

_daily_cache: Dict[str, list] = {}
_weekly_cache: Dict[str, list] = {}
_daily_fetched_at: Dict[str, float] = {}
_cache_lock = threading.Lock()
_batch_lock = threading.Lock()
_bg_fetch_lock = threading.Lock()
_disk_save_lock = threading.Lock()
_bg_fetch_active = False
_priority_fetch_lock = threading.Lock()
_priority_fetch_queue: List[str] = []
_perm_failed_symbols: set = set()
_failed_at: Dict[str, float] = {}
_transient_failed_at: Dict[str, float] = {}

_http_session = requests.Session()
_adapter = requests.adapters.HTTPAdapter(pool_connections=24, pool_maxsize=24, max_retries=1)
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
            schema_v = int(data.get("schema_v") or 1)
            saved_epoch = float(data.get("saved_at_epoch") or 0.0)
            with _cache_lock:
                for sym, c in daily_data.items():
                    if c:
                        _daily_cache[sym] = c[-DAILY_CACHE_MAX_BARS:]
                for sym, c in weekly_data.items():
                    if c:
                        _weekly_cache[sym] = c[-WEEKLY_CACHE_MAX_BARS:]
                if schema_v >= 2 and saved_epoch > 0:
                    for sym in _daily_cache:
                        w_len = len(_weekly_cache.get(sym, ()))
                        d_len = len(_daily_cache.get(sym, ()))
                        _daily_fetched_at[sym] = saved_epoch if not (w_len < 95 and d_len >= 240) else 0.0
            del data, daily_data, weekly_data
            gc.collect()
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
            del data
            gc.collect()
            print(f"Loaded {len(_daily_cache)} symbols from JSON cache.")
        except Exception as e:
            print(f"Warning: Could not load disk cache: {e}")


def _do_save_disk_cache():
    if not _disk_save_lock.acquire(blocking=False):
        return
    try:
        ist_now = get_current_ist_time()
        with _cache_lock:
            daily_snap = dict(_daily_cache)
            weekly_snap = dict(_weekly_cache)
        sym_count = len(daily_snap)
        data = {
            "schema_v": 3,
            "date": ist_now.date().isoformat(),
            "saved_at_epoch": time.time(),
            "daily": daily_snap,
            "weekly": weekly_snap,
        }

        target_path = CACHE_GZ_FILE if os.path.isdir(PERSISTENT_DIR) else FALLBACK_GZ_FILE
        tmp_path = target_path + ".tmp"
        try:
            with gzip.open(tmp_path, "wt", compresslevel=1, encoding="utf-8") as f:
                json.dump(data, f, separators=(",", ":"))
            if os.path.exists(target_path):
                os.replace(tmp_path, target_path)
            else:
                os.rename(tmp_path, target_path)
            print(f"Candle cache saved to disk ({sym_count} symbols).")
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
            del data, daily_snap, weekly_snap
            gc.collect()
    except Exception as e:
        print(f"Warning: Could not save disk cache: {e}")
    finally:
        _disk_save_lock.release()


def save_disk_cache():
    threading.Thread(target=_do_save_disk_cache, daemon=True).start()


load_disk_cache()


def _fetch_yahoo_chart_bars(ticker_sym: str, range_str: str) -> Tuple[Optional[list], Optional[str]]:
    """
    Fetches daily OHLCV bars from Yahoo Finance v8 chart API for the requested range
    with host-failover retry across query1/query2 on HTTP 429/5xx/network transients.
    Returns (daily_bars, error_kind) where error_kind is None | 'perm' | 'transient'.
    """
    primary_host = "query2.finance.yahoo.com" if (hash(ticker_sym) % 2 == 0) else "query1.finance.yahoo.com"
    alt_host = "query1.finance.yahoo.com" if primary_host == "query2.finance.yahoo.com" else "query2.finance.yahoo.com"

    saw_perm_not_found = False
    for attempt, host in enumerate((primary_host, alt_host)):
        url = f"https://{host}/v8/finance/chart/{ticker_sym}?range={range_str}&interval=1d"
        try:
            resp = _http_session.get(url, timeout=6)
            if resp.status_code == 200:
                data = resp.json()
                res_list = data.get("chart", {}).get("result")
                if not res_list:
                    saw_perm_not_found = True
                    continue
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
                return daily, None
            elif resp.status_code == 404:
                return None, "perm"
            elif resp.status_code in (429, 500, 502, 503, 504):
                if attempt == 0:
                    time.sleep(0.35 + random.uniform(0.1, 0.3))
                    continue
                return None, "transient"
        except Exception:
            if attempt == 0:
                time.sleep(0.25 + random.uniform(0.05, 0.2))
                continue
            return None, "transient"

    return None, ("perm" if saw_perm_not_found else "transient")


def _fetch_stock_candles_yf_status(
    symbol: str,
    existing_daily: Optional[list] = None,
    existing_weekly: Optional[list] = None,
) -> Tuple[Optional[list], Optional[list], Optional[str]]:
    """
    Hybrid Yahoo Finance loader optimized for Render 512MB / 0.1-vCPU:
      - Refresh mode (when >=60 daily & >=95 weekly bars already cached): fetches tiny range=5d
        (~5 bars) and incrementally merges daily & current-week bars (saves ~98% bandwidth/CPU).
      - Cold/split fallback mode: fetches range=2y (~500 daily / ~104 weekly bars, 2.5x lighter than 5y)
        covering all 200-bar Daily bases and 95–100-bar Weekly patterns + 44 MA.
    """
    sym_upper = symbol.upper()
    mapped_sym = SYMBOL_MAP.get(sym_upper, sym_upper)
    ticker_sym = f"{mapped_sym}.NS"

    if existing_daily and len(existing_daily) >= 60 and existing_weekly and len(existing_weekly) >= 95:
        delta_bars, delta_err = _fetch_yahoo_chart_bars(ticker_sym, "5d")
        if delta_bars:
            merged = merge_daily_and_weekly_delta(
                existing_daily,
                existing_weekly,
                delta_bars,
                max_daily_bars=DAILY_CACHE_MAX_BARS,
                max_weekly_bars=WEEKLY_CACHE_MAX_BARS,
            )
            if merged is not None:
                return merged[0], merged[1], None
        elif delta_err == "perm":
            return None, None, "perm"
        elif delta_err == "transient":
            return None, None, "transient"

    daily, err_kind = _fetch_yahoo_chart_bars(ticker_sym, "2y")
    if err_kind is not None:
        return None, None, err_kind
    if daily and len(daily) >= 45:
        weekly = resample_to_weekly(daily)[-WEEKLY_CACHE_MAX_BARS:]
        daily_trimmed = daily[-DAILY_CACHE_MAX_BARS:]
        return daily_trimmed, weekly, None
    return None, None, "perm"


def fetch_stock_candles_yf(symbol: str) -> tuple:
    d_c, w_c, _ = _fetch_stock_candles_yf_status(symbol)
    return d_c, w_c


def get_cached_candles(symbol: str, force_refresh: bool = False, fetch_if_missing: bool = True) -> tuple:
    sym = symbol.upper()
    with _cache_lock:
        d = _daily_cache.get(sym)
        w = _weekly_cache.get(sym)
    if not force_refresh and d is not None and w is not None:
        return d, w

    if not fetch_if_missing:
        return None, None

    now_ts = time.time()
    if not force_refresh:
        if sym in _perm_failed_symbols and (now_ts - _failed_at.get(sym, 0.0)) < _PERM_RETRY_COOLDOWN:
            return None, None
        if sym in _transient_failed_at and (now_ts - _transient_failed_at.get(sym, 0.0)) < _TRANSIENT_RETRY_COOLDOWN:
            return None, None

    d_candles, w_candles, err_kind = _fetch_stock_candles_yf_status(
        sym,
        existing_daily=None if force_refresh else d,
        existing_weekly=None if force_refresh else w,
    )
    now_ts = time.time()
    if d_candles and w_candles:
        with _cache_lock:
            _daily_cache[sym] = d_candles
            _weekly_cache[sym] = w_candles
            _daily_fetched_at[sym] = now_ts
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


def _fetch_symbols_batch_stats(symbols: List[str], max_workers: int = 16) -> Tuple[int, int, set]:
    """Fetches daily/weekly updates concurrently, returning (new_count, transient_hits, updated_sections)."""
    if not symbols:
        return 0, 0, set()

    with _cache_lock:
        existing_snap = {s: (_daily_cache.get(s), _weekly_cache.get(s)) for s in symbols}

    def _fetch_one(s: str):
        ex_d, ex_w = existing_snap.get(s, (None, None))
        d, w, err_kind = _fetch_stock_candles_yf_status(s, existing_daily=ex_d, existing_weekly=ex_w)
        return s, d, w, err_kind

    new_count = 0
    transient_hits = 0
    touched_sections: set = set()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for fut in as_completed({executor.submit(_fetch_one, s): s for s in symbols}):
            try:
                s, d_candles, w_candles, err_kind = fut.result()
                now_ts = time.time()
                if d_candles and w_candles:
                    with _cache_lock:
                        _daily_cache[s] = d_candles
                        _weekly_cache[s] = w_candles
                        _daily_fetched_at[s] = now_ts
                        _perm_failed_symbols.discard(s)
                        _failed_at.pop(s, None)
                        _transient_failed_at.pop(s, None)
                    new_count += 1
                    sec = universe_manager.get_symbol_section(s)
                    if sec in ("nifty500", "midcap", "smallcap", "midsmall400"):
                        touched_sections.add(sec)
                    if sec in ("midcap", "smallcap"):
                        touched_sections.add("midsmall400")
                elif err_kind == "perm":
                    _perm_failed_symbols.add(s)
                    _failed_at[s] = now_ts
                    _transient_failed_at.pop(s, None)
                else:
                    _transient_failed_at[s] = now_ts
                    transient_hits += 1
            except Exception:
                pass
    return new_count, transient_hits, touched_sections


def _fetch_symbols_batch(symbols: List[str], max_workers: int = 16) -> int:
    """Fetches daily/weekly updates politely (prefers range=5d delta when history exists)."""
    new_count, _, _ = _fetch_symbols_batch_stats(symbols, max_workers=max_workers)
    return new_count


def _sync_universe_globals() -> None:
    """Refreshes module-level universe exports."""
    global UNIVERSE_MIDCAP, UNIVERSE_SMALLCAP, UNIVERSE_MIDSMALL400, ALL_TRACKED_SYMBOLS
    UNIVERSE_MIDCAP = universe_manager.get_universe("midcap")
    UNIVERSE_SMALLCAP = universe_manager.get_universe("smallcap")
    UNIVERSE_MIDSMALL400 = universe_manager.get_universe("midsmall400")
    ALL_TRACKED_SYMBOLS = universe_manager.get_all_tracked_symbols()


def _on_metadata_ready() -> None:
    clear_scan_caches_for_sections(("nifty500", "midcap", "smallcap", "midsmall400"))


def _is_candle_cache_warm() -> bool:
    tracked = universe_manager.get_all_tracked_symbols()
    if not tracked:
        return True
    with _cache_lock:
        done = len(_daily_cache) + sum(1 for sym in tracked if sym in _perm_failed_symbols and sym not in _daily_cache)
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


def ensure_universe_cached(
    universe: List[str],
    force_refresh: bool = False,
    max_workers: int = 16,
    on_complete: Optional[Any] = None,
) -> None:
    """
    Ensures the given universe is cached and up to date.
    Downloads cold/uncached symbols before stale deltas, prioritizes Mid-Cap and active
    liquid Small-Cap stocks, accepts demand-driven priority promotions while active,
    and saves partial disk checkpoints cleanly.
    """
    global _bg_fetch_active

    if force_refresh:
        with _batch_lock:
            _perm_failed_symbols.clear()
            _failed_at.clear()
            _transient_failed_at.clear()
            symbols_to_fetch = list(universe)
    else:
        now_ts = time.time()
        now_ist = get_current_ist_time()
        cold_missing: List[str] = []
        stale_deltas: List[str] = []
        with _cache_lock:
            for s in universe:
                if s in _perm_failed_symbols and (now_ts - _failed_at.get(s, 0.0)) < _PERM_RETRY_COOLDOWN:
                    continue
                if s in _transient_failed_at and (now_ts - _transient_failed_at.get(s, 0.0)) < _TRANSIENT_RETRY_COOLDOWN:
                    continue
                if s not in _daily_cache or s not in _weekly_cache:
                    cold_missing.append(s)
                elif _is_symbol_cache_stale(_daily_fetched_at.get(s, 0.0), now_ts, now_ist):
                    stale_deltas.append(s)

        cold_missing.sort(key=universe_manager.get_download_priority_key)
        stale_deltas.sort(key=universe_manager.get_download_priority_key)
        symbols_to_fetch = cold_missing + stale_deltas

    if not symbols_to_fetch:
        if on_complete and not force_refresh:
            on_complete()
        return

    if not force_refresh:
        _enqueue_priority_symbols(symbols_to_fetch if len(symbols_to_fetch) <= 450 else universe)
        keep_existing_scans = _is_candle_cache_warm() and bool(_SCAN_TRIANGLES_CACHE)
        with _bg_fetch_lock:
            if _bg_fetch_active:
                return
            _bg_fetch_active = True

        def _bg_fetch_worker(base_queue: List[str], preserve_scans: bool):
            global _bg_fetch_active
            total_new = 0
            unsaved_new = 0
            processed: set = set()
            midcap_warmed_early = _is_section_cache_warm("midcap")
            base_idx = 0
            base_len = len(base_queue)

            try:
                with _batch_lock:
                    while True:
                        chunk: List[str] = []
                        chunk_limit = 36

                        with _priority_fetch_lock:
                            while _priority_fetch_queue and len(chunk) < chunk_limit:
                                cand = _priority_fetch_queue.pop(0)
                                if cand not in processed:
                                    processed.add(cand)
                                    chunk.append(cand)

                        while base_idx < base_len and len(chunk) < chunk_limit:
                            cand = base_queue[base_idx]
                            base_idx += 1
                            if cand not in processed:
                                processed.add(cand)
                                chunk.append(cand)

                        if not chunk:
                            break

                        new_cnt, transient_hits, touched = _fetch_symbols_batch_stats(
                            chunk, max_workers=max_workers
                        )
                        total_new += new_cnt
                        unsaved_new += new_cnt

                        if new_cnt > 0 and not preserve_scans:
                            clear_scan_caches_for_sections(touched)

                        if not midcap_warmed_early and _is_section_cache_warm("midcap"):
                            midcap_warmed_early = True
                            try:
                                _ensure_tf_scans_computed("midcap", "daily", bypass_scan_cache=True)
                                run_scan_44ma("midcap", bypass_scan_cache=True)
                                _ensure_tf_scans_computed("midcap", "weekly", bypass_scan_cache=True)
                            except Exception:
                                pass

                        if unsaved_new >= 160:
                            save_disk_cache()
                            unsaved_new = 0

                        if transient_hits > 0:
                            time.sleep(0.12)

                    if total_new > 0:
                        if not preserve_scans or on_complete is None:
                            clear_scan_caches()
                        save_disk_cache()
                    gc.collect()
            finally:
                with _bg_fetch_lock:
                    _bg_fetch_active = False
            if on_complete:
                if preserve_scans and total_new > 0 and on_complete is warm_all_scanners:
                    warm_all_scanners(bypass_scan_cache=True)
                elif not preserve_scans or total_new > 0:
                    on_complete()

        threading.Thread(target=_bg_fetch_worker, args=(symbols_to_fetch, keep_existing_scans), daemon=True).start()
        return

    with _batch_lock:
        t0 = time.time()
        new_count = _fetch_symbols_batch(symbols_to_fetch, max_workers=max_workers)
        t1 = time.time()
        print(f"Parallel fetch: {new_count}/{len(symbols_to_fetch)} cached in {t1 - t0:.2f}s")
        if new_count > 0:
            clear_scan_caches()
            save_disk_cache()
        gc.collect()


def background_cache_warmup():
    print("Background candle warmup starting...")
    _sync_universe_globals()
    # Non-blocking background enrichment for UI display MCap column (never blocks scanners)
    universe_manager.ensure_metadata_warm(blocking=False, on_complete=_on_metadata_ready)

    with _cache_lock:
        cached_count = len(_daily_cache)
    if cached_count >= len(UNIVERSE_NIFTY500) * 0.9:
        print(f"Nifty 500 candle cache ready ({cached_count} symbols in memory).")
        _ensure_tf_scans_computed("nifty500", "daily")
        run_scan_44ma("nifty500")
        _ensure_tf_scans_computed("nifty500", "weekly")

    tracked = universe_manager.get_all_tracked_symbols()
    if _is_candle_cache_warm():
        print(f"All curated universes ready ({len(_daily_cache)} symbols in memory).")
        warm_all_scanners()
        ensure_universe_cached(tracked, force_refresh=False, max_workers=16, on_complete=warm_all_scanners)
        return

    ensure_universe_cached(
        tracked,
        force_refresh=False,
        max_workers=16,
        on_complete=warm_all_scanners,
    )


def _background_scan_loop():
    while True:
        time.sleep(480)  # Check staleness & refresh Daily+Weekly across curated universes every 8 minutes
        try:
            universe_manager.ensure_metadata_warm(blocking=False, on_complete=_on_metadata_ready)
            _sync_universe_globals()
            ensure_universe_cached(
                universe_manager.get_all_tracked_symbols(),
                force_refresh=False,
                max_workers=16,
                on_complete=warm_all_scanners,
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
        perm_list = []
        transient_cnt = 0
        for sym in universe:
            if sym in _daily_cache:
                cached += 1
            elif sym in _perm_failed_symbols:
                perm_list.append(sym)
            elif sym in _transient_failed_at:
                transient_cnt += 1
    funnel = _SCAN_FUNNEL_CACHE.get(f"{norm_idx}_daily") or _SCAN_FUNNEL_CACHE.get(f"{norm_idx}_weekly") or {}
    meta_summary = universe_manager.get_metadata_summary()
    attempted_done = cached + len(perm_list)
    sec_ready = (attempted_done >= total * 0.9) if total > 0 else True
    sec_bg_active = bool(_bg_fetch_active) and not sec_ready
    return {
        "index": norm_idx,
        "total": total,
        "cached": cached,
        "pct": round(min(100.0, (attempted_done / total) * 100), 1) if total > 0 else 100,
        "ready": sec_ready,
        "bg_active": sec_bg_active,
        "perm_failed": len(perm_list),
        "perm_failed_sample": perm_list[:10],
        "transient_failed": transient_cnt,
        "liq_eligible": funnel.get("liq_eligible"),
        "meta_ready": True,
        "meta_bg_active": False,
        "mcap_known_count": meta_summary.get("mcap_known_count"),
        "mcap_missing_count": meta_summary.get("mcap_missing_count"),
        "universe_counts": {
            "nifty500": meta_summary.get("nifty500_count", len(UNIVERSE_NIFTY500)),
            "midcap": meta_summary.get("midcap_count", 0),
            "smallcap": meta_summary.get("smallcap_count", 0),
            "midsmall400": meta_summary.get("midsmall400_count", 0),
        },
    }


@app.route("/api/cache-status")
def api_cache_status():
    """Returns current cache population progress and failure funnel for the selected universe."""
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    return jsonify(_build_cache_status_dict(index_param))


# In-memory scanner results cache + per-key compute locks (prevents duplicate concurrent scans)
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


def _get_cached_scan(cache_dict: dict, cache_key: str, time_key: str) -> Optional[dict]:
    """
    Returns cached scan result if still valid:
      - During cold-start candle download of THAT section (<90% cached): 45s TTL for progressive results.
      - Once THAT section is >=90% cached: full 30m TTL even if another section continues warming.
    """
    if cache_key not in cache_dict:
        return None
    norm_idx = cache_key.split("_", 1)[0]
    sec_warm = _is_section_cache_warm(norm_idx)
    ttl = 45 if (_bg_fetch_active and not sec_warm) else 1800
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


def clear_scan_caches_for_sections(sections) -> None:
    """Invalidates cached scan payloads only for the given section prefixes."""
    sec_set = set(sections or ())
    if not sec_set:
        return
    prefixes = tuple(f"{s}_" for s in sec_set)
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


def clear_scan_caches():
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

        if norm_idx in ("midcap", "smallcap", "midsmall400"):
            universe_manager.ensure_metadata_warm(blocking=False, on_complete=_on_metadata_ready)
            _sync_universe_globals()

        universe = get_universe(norm_idx)
        ensure_universe_cached(universe, force_refresh=force_refresh)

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
            if norm_idx in ("midcap", "smallcap", "midsmall400"):
                elig_ok, _ = universe_manager.passes_section_eligibility(
                    sym, norm_idx, d_candles, seen_canon=seen_canon
                )
                if not elig_ok:
                    continue

            comp_name = get_company_name(sym)
            mcap_cr = None
            avg_vol_20d = None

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
                for ps_key, target_list in (("daily", prev_strong_daily), ("weekly", prev_strong_weekly)):
                    ps_item = ps_eval.get(ps_key)
                    if ps_item is not None:
                        ps_item["market_cap_cr"] = mcap_cr
                        ps_item["avg_daily_volume"] = avg_vol_20d
                        ps_item["universe_section"] = norm_idx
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
                stat = stock_eval["status"].lower()
                if not any(a in stat for a in allowed_statuses):
                    continue

            if mcap_cr is None:
                mcap_cr = universe_manager.get_market_cap_cr(sym)
            if avg_vol_20d is None:
                avg_vol_20d = int(round(compute_avg_daily_volume(d_candles)))
            stock_eval["market_cap_cr"] = mcap_cr
            stock_eval["avg_daily_volume"] = avg_vol_20d
            stock_eval["universe_section"] = norm_idx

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

        if universe or norm_idx not in ("midcap", "smallcap", "midsmall400"):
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
) -> None:
    """
    Single-pass unified scanner computing Symmetrical, Ascending, Falling Wedge,
    Downward Channel, and Pole & Flag together in ONE loop per timeframe.
    Cuts Render 0.1-vCPU scan time by ~5x and avoids redundant liquidity/prev-volume checks.
    """
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    cache_key = f"{norm_idx}_{tf_norm}"

    if not force_refresh and not bypass_scan_cache:
        all_cached = (
            _get_cached_scan(_SCAN_TRIANGLES_CACHE, cache_key, f"triangles_{cache_key}") is not None
            and _get_cached_scan(_SCAN_ASCENDING_CACHE, cache_key, f"ascending_{cache_key}") is not None
            and _get_cached_scan(_SCAN_FALLING_WEDGE_CACHE, cache_key, f"falling_wedge_{cache_key}") is not None
            and _get_cached_scan(_SCAN_DOWNWARD_CHANNEL_CACHE, cache_key, f"downward_channel_{cache_key}") is not None
            and _get_cached_scan(_SCAN_POLEFLAG_CACHE, cache_key, f"poleflag_{cache_key}") is not None
        )
        if all_cached:
            return

    with _get_compute_lock(f"unified_{cache_key}"):
        if not force_refresh and not bypass_scan_cache:
            all_cached = (
                _get_cached_scan(_SCAN_TRIANGLES_CACHE, cache_key, f"triangles_{cache_key}") is not None
                and _get_cached_scan(_SCAN_ASCENDING_CACHE, cache_key, f"ascending_{cache_key}") is not None
                and _get_cached_scan(_SCAN_FALLING_WEDGE_CACHE, cache_key, f"falling_wedge_{cache_key}") is not None
                and _get_cached_scan(_SCAN_DOWNWARD_CHANNEL_CACHE, cache_key, f"downward_channel_{cache_key}") is not None
                and _get_cached_scan(_SCAN_POLEFLAG_CACHE, cache_key, f"poleflag_{cache_key}") is not None
            )
            if all_cached:
                return

        if norm_idx in ("midcap", "smallcap", "midsmall400"):
            universe_manager.ensure_metadata_warm(blocking=False, on_complete=_on_metadata_ready)
            _sync_universe_globals()

        universe = get_universe(norm_idx)
        ensure_universe_cached(universe, force_refresh=force_refresh)

        sym_all, sym_conf, sym_form = [], [], []
        asc_all, asc_conf, asc_form = [], [], []
        fw_all, fw_conf, fw_form = [], [], []
        dc_all, dc_conf, dc_form = [], [], []
        flag_all, flag_conf, flag_form = [], [], []

        is_weekly = (tf_norm == "weekly")
        cached_cnt = 0
        liq_eligible_cnt = 0
        seen_canon = set()

        for sym in universe:
            d_candles, w_candles = get_cached_candles(sym, fetch_if_missing=False)
            if not d_candles:
                continue
            cached_cnt += 1

            if norm_idx in ("midcap", "smallcap", "midsmall400"):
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
            prev_day_vol = get_prev_day_volume(d_candles)
            avg_vol_20d = int(round(compute_avg_daily_volume(d_candles)))
            mcap_cr = universe_manager.get_market_cap_cr(sym)

            def _enrich_item(item_dict: dict) -> None:
                item_dict["prev_day_volume"] = prev_day_vol
                item_dict["avg_daily_volume"] = avg_vol_20d
                item_dict["market_cap_cr"] = mcap_cr
                item_dict["universe_section"] = norm_idx

            symm = strategies.detect_symmetrical_triangle(sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
            if symm:
                _enrich_item(symm)
                sym_all.append(symm)
                if symm["status"] in ("Confirmed Breakout", "Retest Entry"):
                    sym_conf.append(symm)
                elif symm["status"] == "Forming":
                    sym_form.append(symm)

            asc = strategies.detect_ascending_triangle(sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
            if asc:
                _enrich_item(asc)
                asc_all.append(asc)
                if asc["status"] in ("Confirmed Breakout", "Retest Entry"):
                    asc_conf.append(asc)
                elif asc["status"] == "Forming":
                    asc_form.append(asc)

            fw = strategies.detect_falling_wedge(sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
            if fw:
                _enrich_item(fw)
                fw_all.append(fw)
                if fw["status"] in ("Confirmed Breakout", "Retest Entry"):
                    fw_conf.append(fw)
                elif fw["status"] == "Forming":
                    fw_form.append(fw)

            dc = strategies.detect_downward_channel(sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
            if dc:
                _enrich_item(dc)
                dc_all.append(dc)
                if dc["status"] in ("Confirmed Breakout", "Retest Entry"):
                    dc_conf.append(dc)
                elif dc["status"] == "Forming":
                    dc_form.append(dc)

            flag = strategies.detect_pole_and_flag(sym, comp_name, candles, timeframe=tf_norm, skip_liquidity=True)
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
        _SCAN_FUNNEL_CACHE[cache_key] = funnel_info

        _SCAN_TRIANGLES_CACHE[cache_key] = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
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
        _SCAN_ASCENDING_CACHE[cache_key] = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "results": asc_all,
            "confirmed": asc_conf,
            "forming": asc_form,
            "counts": {"total": len(asc_all), "confirmed": len(asc_conf), "forming": len(asc_form)},
        }
        _SCAN_FALLING_WEDGE_CACHE[cache_key] = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "results": fw_all,
            "confirmed": fw_conf,
            "forming": fw_form,
            "counts": {"total": len(fw_all), "confirmed": len(fw_conf), "forming": len(fw_form)},
        }
        _SCAN_DOWNWARD_CHANNEL_CACHE[cache_key] = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "results": dc_all,
            "confirmed": dc_conf,
            "forming": dc_form,
            "counts": {"total": len(dc_all), "confirmed": len(dc_conf), "forming": len(dc_form)},
        }
        _SCAN_POLEFLAG_CACHE[cache_key] = {
            "last_updated": updated_str,
            "timeframe": tf_cap,
            "total_scanned": len(universe),
            "funnel": funnel_info,
            "results": flag_all,
            "confirmed_breakouts": flag_conf,
            "pre_breakouts": flag_form,
            "counts": {"total": len(flag_all), "confirmed": len(flag_conf), "pre_breakout": len(flag_form)},
        }

        if universe or norm_idx not in ("midcap", "smallcap", "midsmall400"):
            _LAST_SCAN_TIME[f"triangles_{cache_key}"] = now_ts
            _LAST_SCAN_TIME[f"ascending_{cache_key}"] = now_ts
            _LAST_SCAN_TIME[f"falling_wedge_{cache_key}"] = now_ts
            _LAST_SCAN_TIME[f"downward_channel_{cache_key}"] = now_ts
            _LAST_SCAN_TIME[f"poleflag_{cache_key}"] = now_ts


def run_scan_triangles(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    _ensure_tf_scans_computed(norm_idx, tf_norm, force_refresh=force_refresh)
    return _SCAN_TRIANGLES_CACHE[f"{norm_idx}_{tf_norm}"]


def run_scan_ascending(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    """Scans for high-conviction Ascending Triangles (flat ceiling + rising higher lows)."""
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    _ensure_tf_scans_computed(norm_idx, tf_norm, force_refresh=force_refresh)
    return _SCAN_ASCENDING_CACHE[f"{norm_idx}_{tf_norm}"]


def run_scan_falling_wedge(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    """Scans for high-conviction Falling Wedges (StockEdge green converging wedge)."""
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    _ensure_tf_scans_computed(norm_idx, tf_norm, force_refresh=force_refresh)
    return _SCAN_FALLING_WEDGE_CACHE[f"{norm_idx}_{tf_norm}"]


def run_scan_downward_channel(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    """Scans for high-conviction Downward Channels (StockEdge purple parallel falling channel)."""
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    _ensure_tf_scans_computed(norm_idx, tf_norm, force_refresh=force_refresh)
    return _SCAN_DOWNWARD_CHANNEL_CACHE[f"{norm_idx}_{tf_norm}"]


def run_scan_pole_and_flag(
    index_param: str = "nifty500",
    tf: str = "daily",
    force_refresh: bool = False,
) -> dict:
    norm_idx = universe_manager.normalize_index_param(index_param)
    tf_norm = "weekly" if tf == "weekly" else "daily"
    _ensure_tf_scans_computed(norm_idx, tf_norm, force_refresh=force_refresh)
    return _SCAN_POLEFLAG_CACHE[f"{norm_idx}_{tf_norm}"]


def warm_all_scanners(bypass_scan_cache: bool = False):
    """
    Pre-computes Daily pattern scans, 44 MA, and Weekly pattern scans across
    Nifty 500, Midcap 150, Smallcap 250, and MidSmallcap 400.
    When bypass_scan_cache=True, overwrites existing caches in place so users never see an empty state.
    """
    try:
        curated_secs = ("nifty500", "midcap", "smallcap", "midsmall400")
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
            for k in list(_SCAN_TRIANGLES_CACHE.keys()):
                if "_" not in k:
                    continue
                idx, tf_key = k.rsplit("_", 1)
                if idx not in curated_secs and tf_key in ("daily", "weekly"):
                    _ensure_tf_scans_computed(idx, tf_key, bypass_scan_cache=True)
                    time.sleep(0.01)

            default_suffix = f"_{MIN_SCAN_PRICE}_0_{MIN_AVG_DAILY_TURNOVER_INR}_True_True_False_"
            for k in list(_SCAN_44MA_CACHE.keys()):
                idx = k.split("_", 1)[0]
                if k == f"{idx}{default_suffix}":
                    if idx not in curated_secs:
                        run_scan_44ma(idx, bypass_scan_cache=True)
                        time.sleep(0.01)
                else:
                    _SCAN_44MA_CACHE.pop(k, None)
                    _LAST_SCAN_TIME.pop(f"44ma_{k}", None)

            with _cache_lock:
                _CHART_CACHE.clear()

        gc.collect()
        print("All strategy scans pre-computed and cached in memory!")
    except Exception as e:
        print(f"Background pre-scan error: {e}")


@app.route("/api/bootstrap")
def api_bootstrap():
    """
    Unified fast-paint endpoint loading multiple strategy tabs in ONE HTTP request:
      - scope='daily': all Daily patterns + 44 MA (Daily & Weekly) + funnel + cache status
      - scope='weekly': all Weekly patterns + funnel + cache status
      - scope='all': Daily + Weekly patterns + 44 MA + funnel + cache status
    """
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    scope = request.args.get("scope", "daily").lower().strip()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    payload: Dict[str, Any] = {"index": index_param, "scope": scope}

    def _pack_tf(tf_key: str, do_refresh: bool) -> dict:
        tri = run_scan_triangles(index_param, tf_key, force_refresh=do_refresh)
        asc = _SCAN_ASCENDING_CACHE[f"{index_param}_{tf_key}"]
        fw = _SCAN_FALLING_WEDGE_CACHE[f"{index_param}_{tf_key}"]
        dc = _SCAN_DOWNWARD_CHANNEL_CACHE[f"{index_param}_{tf_key}"]
        flag = _SCAN_POLEFLAG_CACHE[f"{index_param}_{tf_key}"]
        return {
            "last_updated": tri.get("last_updated", ""),
            "funnel": tri.get("funnel", {}),
            "symmetrical": {
                "confirmed": tri.get("symmetrical_confirmed", []),
                "forming": tri.get("symmetrical_pre", []),
            },
            "ascending": {
                "confirmed": asc.get("confirmed", []),
                "forming": asc.get("forming", []),
            },
            "falling_wedge": {
                "confirmed": fw.get("confirmed", []),
                "forming": fw.get("forming", []),
            },
            "downward_channel": {
                "confirmed": dc.get("confirmed", []),
                "forming": dc.get("forming", []),
            },
            "pole_and_flag": {
                "confirmed": flag.get("confirmed_breakouts", []),
                "forming": flag.get("pre_breakouts", []),
            },
        }

    refreshed_once = False
    if scope in ("daily", "all"):
        d_pack = _pack_tf("daily", do_refresh=force_refresh)
        refreshed_once = force_refresh
        ma = run_scan_44ma(index_param=index_param, rising_only=True, green_only=True, force_refresh=False)
        payload["daily"] = d_pack
        payload["ma44"] = ma.get("results", {})
        payload["last_updated"] = d_pack.get("last_updated", "")

    if scope in ("weekly", "all"):
        w_pack = _pack_tf("weekly", do_refresh=(force_refresh and not refreshed_once))
        payload["weekly"] = w_pack
        if not payload.get("last_updated"):
            payload["last_updated"] = w_pack.get("last_updated", "")

    payload["cache_status"] = _build_cache_status_dict(index_param)
    return jsonify(payload)


@app.route("/api/scanner/44ma")
def api_scanner_44ma():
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
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_triangles(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/ascending")
def api_scanner_ascending():
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_ascending(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/falling_wedge")
def api_scanner_falling_wedge():
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_falling_wedge(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/downward_channel")
def api_scanner_downward_channel():
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_downward_channel(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/scanner/pole_and_flag")
def api_scanner_pole_and_flag():
    index_param = universe_manager.normalize_index_param(request.args.get("index", "nifty500"))
    tf = request.args.get("timeframe", "daily").lower()
    force_refresh = request.args.get("refresh") == "1"

    if force_refresh:
        clear_scan_caches()

    res = run_scan_pole_and_flag(index_param=index_param, tf=tf, force_refresh=force_refresh)
    return jsonify(res)


@app.route("/api/debug/<symbol>")
def api_debug_symbol(symbol: str):
    sym = symbol.upper()
    strategy = request.args.get("strategy", "symmetrical").lower()
    tf = request.args.get("timeframe", "daily").lower().strip()

    d_candles, w_candles = get_cached_candles(sym)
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


@app.route("/api/chart/<symbol>")
def api_chart(symbol: str):
    """
    Interactive TradingView Lightweight Chart endpoint.
    Optimized for Render Free Tier (0.1 CPU, 512 MB RAM):
      - Bounded LRU cache (< 1ms on hits)
      - Reuses already-computed pattern from scan cache before running geometry
    """
    sym = symbol.upper()
    tf_in = request.args.get("tf", "daily").lower().strip()
    strategy = request.args.get("strategy", "").lower().strip()
    tf = "weekly" if tf_in == "weekly" else "daily"

    cache_key = f"{sym}_{tf}_{strategy}"
    with _cache_lock:
        cached_payload = _CHART_CACHE.get(cache_key)
    if cached_payload is not None:
        return jsonify(cached_payload)

    d_candles, w_candles = get_cached_candles(sym)
    candles = w_candles if tf == "weekly" else d_candles
    if not candles:
        return jsonify({"error": f"No candle data for {sym}"}), 404

    slice_cap = 260 if tf == "weekly" else 280
    disp_cap = 210 if tf == "weekly" else 240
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

    asc = None
    symm = None
    falling_wedge = None
    downward_channel = None
    poleflag = None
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
    elif strategy in ("downward_channel", "falling_channel", "channel", "dc"):
        downward_channel = _find_cached_pattern_any(_SCAN_DOWNWARD_CHANNEL_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_downward_channel, sym, comp_name, candles, timeframe=tf
        )
    elif strategy in ("pole_and_flag", "flag"):
        poleflag = _find_cached_pattern_any(_SCAN_POLEFLAG_CACHE, tf_suffix, ("results",), sym) or _safe_detect_pattern(
            strategies.detect_pole_and_flag, sym, comp_name, candles, timeframe=tf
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
    }

    with _cache_lock:
        if len(_CHART_CACHE) >= 80:
            _CHART_CACHE.pop(next(iter(_CHART_CACHE)), None)
        _CHART_CACHE[cache_key] = payload

    return jsonify(payload)


# Start background warmup & periodic refresh ONLY after all functions and caches are defined
threading.Thread(target=background_cache_warmup, daemon=True).start()
threading.Thread(target=_background_scan_loop, daemon=True).start()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"\n=======================================================")
    print(f"  Stock Screener Active at http://0.0.0.0:{port}")
    print(f"=======================================================\n")
    app.run(host="0.0.0.0", port=port, debug=False)
