"""
main.py — FastAPI Backend for 44 MA Scanner & Breakout Chart Patterns
=====================================================================
Full FastAPI implementation with async execution and pandas integration.
Run with:
  uvicorn main:app --reload --port 5000
"""

import os
import io
import csv
import time
# import gzip
# import json
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
from typing import Optional, List, Dict, Any
# import requests
from fastapi import FastAPI, Query, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse

import strategies
import universe_manager
import upstox_client
from patterns.geometry import resample_to_weekly, compute_avg_daily_volume, merge_daily_and_weekly_delta

app = FastAPI(
    title="Indian Stock Screener API",
    description="44 MA Touch & Near (-1% to +3%), Ascending & Symmetrical Triangles, and Pole & Flag",
    version="3.0.0"
)

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
NIFTY500_FILE = os.path.join(DATA_DIR, "nifty500.txt")
TEMPLATE_FILE = os.path.join(DATA_DIR, "templates", "dashboard.html")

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
}


def load_symbols():
    if not os.path.exists(NIFTY500_FILE):
        return list(COMPANY_NAMES.keys())
    symbols = []
    with open(NIFTY500_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                symbols.append(line.upper())
    return symbols


def load_symbol_file(filename):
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


UNIVERSE_500 = universe_manager.UNIVERSE_NIFTY500
UNIVERSE_100 = universe_manager.UNIVERSE_NIFTY100
UNIVERSE_50  = universe_manager.UNIVERSE_NIFTY50
UNIVERSE_MIDCAP      = universe_manager.get_universe("midcap")
UNIVERSE_SMALLCAP    = universe_manager.get_universe("smallcap")
UNIVERSE_MIDSMALL400 = universe_manager.get_universe("midsmall400")


def get_universe(index_param: str):
    return universe_manager.get_universe(index_param)


PERSISTENT_DIR = "/data" if os.path.isdir("/data") else DATA_DIR
INSTRUMENT_CACHE_DIR = "/data" if os.path.isdir("/data") else tempfile.gettempdir()
# Disk candle/metadata caches disabled to keep startup & live scanning fast with zero stale files
# CACHE_GZ_FILE = os.path.join(PERSISTENT_DIR, "candle_cache.json.gz")
# FALLBACK_GZ_FILE = os.path.join(DATA_DIR, "candle_cache.json.gz")
# CACHE_JSON_FILE = os.path.join(PERSISTENT_DIR, "eod_cache.json")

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

_d_cache: Dict[str, list] = {}
_w_cache: Dict[str, list] = {}
_cache_lock = threading.Lock()
_batch_lock = threading.Lock()
_failed_symbols: set = set()

# Yahoo Finance HTTP session commented out (switched to Upstox API v3 live feed)
# _http_session = requests.Session()
# _adapter = requests.adapters.HTTPAdapter(pool_connections=35, pool_maxsize=35, max_retries=2)
# _http_session.mount("https://", _adapter)
# _http_session.mount("http://", _adapter)
# _http_session.headers.update({
#     "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
#     "Accept": "application/json",
# })

_SCAN_CACHE: Dict[str, dict] = {}
_LAST_SCAN_TIME: Dict[str, float] = {}


def get_company(sym: str) -> str:
    name = universe_manager.get_company_name(sym)
    if name != f"{sym.upper()} Ltd.":
        return name
    return COMPANY_NAMES.get(sym.upper(), f"{sym.upper()} Ltd.")


def get_ist():
    utc = dt.datetime.now(dt.timezone.utc)
    return utc + dt.timedelta(hours=5, minutes=30)


# Disk cache loader commented out: startup should never read multi-MB candle_cache.json.gz
# def load_disk_cache():
#     ...
# load_disk_cache()


def _refresh_live_batch(symbols: List[str]) -> int:
    """Fetch fresh live Upstox OHLC bars (no cache) and merge into in-memory history."""
    if not symbols or not upstox_client.has_token():
        return 0
    upstox_client.ensure_instruments_loaded(cache_dir=INSTRUMENT_CACHE_DIR)
    deltas = upstox_client.fetch_batch_ohlc(symbols)
    if not deltas:
        return 0
    updated = 0
    with _cache_lock:
        for sym, delta_bar in deltas.items():
            sym_u = sym.upper()
            existing_d = _d_cache.get(sym_u)
            if not existing_d:
                continue
            new_d, new_w = merge_daily_and_weekly_delta(existing_d, _w_cache.get(sym_u), delta_bar)
            if new_d is not None:
                _d_cache[sym_u] = new_d
                if new_w is not None:
                    _w_cache[sym_u] = new_w
                updated += 1
    return updated


def fetch_candles(sym: str, fetch_if_missing: bool = True, live_refresh: bool = False) -> tuple:
    sym_upper = sym.upper()
    with _cache_lock:
        cached_d = _d_cache.get(sym_upper)
        cached_w = _w_cache.get(sym_upper)

    if cached_d and cached_w:
        if live_refresh and upstox_client.has_token():
            _refresh_live_batch([sym_upper])
            with _cache_lock:
                return _d_cache.get(sym_upper, cached_d), _w_cache.get(sym_upper, cached_w)
        return cached_d, cached_w

    if not fetch_if_missing or sym_upper in _failed_symbols:
        return None, None

    if upstox_client.has_token():
        upstox_client.ensure_instruments_loaded(cache_dir=INSTRUMENT_CACHE_DIR)
        hist_d, _err = upstox_client.fetch_historical_daily(sym_upper)
        if hist_d and len(hist_d) >= 45:
            deltas = upstox_client.fetch_batch_ohlc([sym_upper])
            delta_bar = deltas.get(sym_upper)
            if delta_bar:
                new_d, new_w = merge_daily_and_weekly_delta(hist_d, None, delta_bar)
                if new_d and new_w:
                    with _cache_lock:
                        _d_cache[sym_upper] = new_d
                        _w_cache[sym_upper] = new_w
                    return new_d, new_w
            weekly = resample_to_weekly(hist_d)
            with _cache_lock:
                _d_cache[sym_upper] = hist_d
                _w_cache[sym_upper] = weekly
            return hist_d, weekly

    # Commented out Yahoo Finance fallback:
    # mapped_sym = SYMBOL_MAP.get(sym_upper, sym_upper)
    # ticker_sym = f"{mapped_sym}.NS"
    # host = "query2.finance.yahoo.com" if (hash(sym_upper) % 2 == 0) else "query1.finance.yahoo.com"
    # url = f"https://{host}/v8/finance/chart/{ticker_sym}?range=2y&interval=1d"
    # ...

    _failed_symbols.add(sym_upper)
    return None, None


def ensure_universe_cached(universe: List[str], force_refresh: bool = False, max_workers: int = 16) -> None:
    if force_refresh:
        with _batch_lock:
            _failed_symbols.clear()

    with _cache_lock:
        warm_syms = [s for s in universe if s in _d_cache and s in _w_cache]
        symbols_to_fetch = [
            s for s in universe
            if (s not in _d_cache or s not in _w_cache) and (s not in _failed_symbols)
        ]

    # Always refresh live quotes synchronously in <1s without live quote cache
    if warm_syms and upstox_client.has_token():
        _refresh_live_batch(warm_syms)

    if not symbols_to_fetch or not upstox_client.has_token():
        return

    # Non-blocking background fetch for missing cold symbols
    if not force_refresh:
        def _bg_fetch_worker(to_fetch):
            with _batch_lock:
                def _fetch_one(s: str):
                    d, w = fetch_candles(s)
                    return s, d, w
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    for fut in as_completed({executor.submit(_fetch_one, s): s for s in to_fetch}):
                        try:
                            s, d, w = fut.result()
                            if d and w:
                                with _cache_lock:
                                    _d_cache[s] = d
                                    _w_cache[s] = w
                            else:
                                _failed_symbols.add(s)
                        except Exception:
                            pass
        threading.Thread(target=_bg_fetch_worker, args=(symbols_to_fetch,), daemon=True).start()
        return

    with _batch_lock:
        def _fetch_worker(s: str):
            d, w = fetch_candles(s)
            return s, d, w

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {executor.submit(_fetch_worker, s): s for s in symbols_to_fetch}
            for fut in as_completed(future_map):
                try:
                    s, d_candles, w_candles = fut.result()
                    if d_candles and w_candles:
                        with _cache_lock:
                            _d_cache[s] = d_candles
                            _w_cache[s] = w_candles
                    else:
                        _failed_symbols.add(s)
                except Exception:
                    pass


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    if os.path.exists(TEMPLATE_FILE):
        with open(TEMPLATE_FILE, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>Indian Stock Screener API Active</h1>")


@app.get("/api/scanner/44ma")
async def scan_44ma(
    index: str = "nifty500",
    min_price: float = 0.0,
    min_weekly_vol: int = 100000,
    rising_only: str = "1",
    green_only: str = "0",
    strict_chartink: str = "0",
    statuses: str = "",
    refresh: str = "0"
):
    norm_idx = universe_manager.normalize_index_param(index)
    universe = get_universe(norm_idx)
    allowed_stats = [s.strip().lower() for s in statuses.split(",") if s.strip()]
    force_refresh = (refresh == "1")

    cache_key = f"44ma_{norm_idx}_{min_price}_{min_weekly_vol}_{rising_only}_{green_only}_{strict_chartink}_{statuses}"
    now_time = time.time()
    use_live = upstox_client.has_token()
    if not use_live and not force_refresh and cache_key in _SCAN_CACHE and (now_time - _LAST_SCAN_TIME.get(cache_key, 0) < 180):
        return _SCAN_CACHE[cache_key]

    ensure_universe_cached(universe, force_refresh=force_refresh)

    both, daily, weekly = [], [], []
    prev_strong_daily, prev_strong_weekly = [], []
    seen_canon = set()

    for sym in universe:
        d_c, w_c = fetch_candles(sym, fetch_if_missing=False)
        if not d_c:
            continue
        if norm_idx in ("midcap", "smallcap", "midsmall400"):
            elig_ok, _ = universe_manager.passes_section_eligibility(sym, norm_idx, d_c, seen_canon=seen_canon)
            if not elig_ok:
                continue
        comp_name = get_company(sym)
        mcap_cr = None
        avg_vol_20d = None

        ps_eval = strategies.evaluate_44ma_prev_strong_candle(
            symbol=sym,
            company_name=comp_name,
            daily_candles=d_c,
            weekly_candles=w_c,
            min_price=min_price,
            min_weekly_vol=min_weekly_vol,
        )
        if ps_eval:
            mcap_cr = universe_manager.get_market_cap_cr(sym)
            avg_vol_20d = int(round(compute_avg_daily_volume(d_c)))
            for ps_key, target_list in (("daily", prev_strong_daily), ("weekly", prev_strong_weekly)):
                ps_item = ps_eval.get(ps_key)
                if ps_item is not None:
                    ps_item["market_cap_cr"] = mcap_cr
                    ps_item["avg_daily_volume"] = avg_vol_20d
                    ps_item["universe_section"] = norm_idx
                    target_list.append(ps_item)

        res = strategies.evaluate_44ma_stock(
            symbol=sym,
            company_name=comp_name,
            daily_candles=d_c,
            weekly_candles=w_c,
            min_price=min_price,
            min_weekly_vol=min_weekly_vol,
            rising_only=(rising_only == "1"),
            green_only=(green_only == "1"),
            strict_chartink=(strict_chartink == "1"),
        )
        if not res:
            continue
        if allowed_stats and not any(a in res["status"].lower() for a in allowed_stats):
            continue
        if mcap_cr is None:
            mcap_cr = universe_manager.get_market_cap_cr(sym)
        if avg_vol_20d is None:
            avg_vol_20d = int(round(compute_avg_daily_volume(d_c)))
        res["market_cap_cr"] = mcap_cr
        res["avg_daily_volume"] = avg_vol_20d
        res["universe_section"] = norm_idx
        if res["timeframe"] == "Both":
            both.append(res)
        elif res["timeframe"] == "Daily":
            daily.append(res)
        elif res["timeframe"] == "Weekly":
            weekly.append(res)

    both.sort(key=lambda x: x["abs_distance"])
    daily.sort(key=lambda x: x["abs_distance"])
    weekly.sort(key=lambda x: x["abs_distance"])
    prev_strong_daily.sort(key=lambda s: (0 if s.get("crossed_44ma") else 1, abs(s.get("prev_dist_pct", s["abs_distance"])), -s.get("prev_body_pct", 0.0)))
    prev_strong_weekly.sort(key=lambda s: (0 if s.get("crossed_44ma") else 1, abs(s.get("prev_dist_pct", s["abs_distance"])), -s.get("prev_body_pct", 0.0)))

    result = {
        "last_updated": get_ist().strftime("%d-%b-%Y %I:%M %p IST"),
        "universe": norm_idx.upper(),
        "strategy": "44 MA Rising Stocks (-1.0% to +3.0%)",
        "dist_min": -1.0,
        "dist_max": 3.0,
        "total_scanned": len(universe),
        "counts": {
            "both": len(both),
            "daily": len(daily),
            "weekly": len(weekly),
            "total_qualifying": len(both) + len(daily) + len(weekly),
            "prev_strong_daily": len(prev_strong_daily),
            "prev_strong_weekly": len(prev_strong_weekly),
        },
        "results": {
            "both": both,
            "daily": daily,
            "weekly": weekly,
            "prev_strong_daily": prev_strong_daily,
            "prev_strong_weekly": prev_strong_weekly,
        }
    }
    _SCAN_CACHE[cache_key] = result
    _LAST_SCAN_TIME[cache_key] = now_time
    return result


@app.get("/api/scanner/triangles")
async def scan_triangles(index: str = "nifty500", timeframe: str = "daily", refresh: str = "0"):
    norm_idx = universe_manager.normalize_index_param(index)
    universe = get_universe(norm_idx)
    force_refresh = (refresh == "1")
    cache_key = f"triangles_{norm_idx}_{timeframe}"
    now_time = time.time()
    use_live = upstox_client.has_token()
    if not use_live and not force_refresh and cache_key in _SCAN_CACHE and (now_time - _LAST_SCAN_TIME.get(cache_key, 0) < 900):
        return _SCAN_CACHE[cache_key]

    ensure_universe_cached(universe, force_refresh=force_refresh)

    ascending, symmetrical = [], []
    asc_confirmed, asc_pre = [], []
    symm_confirmed, symm_pre = [], []
    confirmed_breakouts, pre_breakouts = [], []
    seen_canon = set()

    is_weekly = (timeframe == "weekly")
    for sym in universe:
        d_c, w_c = fetch_candles(sym, fetch_if_missing=False)
        if not d_c:
            continue
        if norm_idx in ("midcap", "smallcap", "midsmall400"):
            elig_ok, _ = universe_manager.passes_section_eligibility(sym, norm_idx, d_c, seen_canon=seen_canon)
            if not elig_ok:
                continue
        c = w_c if is_weekly else d_c
        if not c or len(c) < 25:
            continue
        comp = get_company(sym)
        mcap_cr = universe_manager.get_market_cap_cr(sym)
        avg_vol = int(round(compute_avg_daily_volume(d_c)))
        asc = strategies.detect_ascending_triangle(sym, comp, c, timeframe=timeframe)
        symm = strategies.detect_symmetrical_triangle(sym, comp, c, timeframe=timeframe)
        if asc:
            asc["market_cap_cr"] = mcap_cr
            asc["avg_daily_volume"] = avg_vol
            asc["universe_section"] = norm_idx
            ascending.append(asc)
            if asc["status"] in ("Confirmed Breakout", "Retest Entry"):
                asc_confirmed.append(asc)
                confirmed_breakouts.append(asc)
            elif asc["status"] == "Forming":
                asc_pre.append(asc)
                pre_breakouts.append(asc)

        if symm:
            symm["market_cap_cr"] = mcap_cr
            symm["avg_daily_volume"] = avg_vol
            symm["universe_section"] = norm_idx
            symmetrical.append(symm)
            if symm["status"] in ("Confirmed Breakout", "Retest Entry"):
                symm_confirmed.append(symm)
                confirmed_breakouts.append(symm)
            elif symm["status"] == "Forming":
                symm_pre.append(symm)
                pre_breakouts.append(symm)

    ascending.sort(key=lambda x: (0 if "Breakout" in x["status"] or "Retest" in x["status"] else 1, x["abs_distance"]))
    symmetrical.sort(key=lambda x: (0 if "Breakout" in x["status"] or "Retest" in x["status"] else 1, x["abs_distance"]))

    result = {
        "last_updated": get_ist().strftime("%d-%b-%Y %I:%M %p IST"),
        "timeframe": timeframe.capitalize(),
        "ascending": ascending,
        "symmetrical": symmetrical,
        "ascending_confirmed": asc_confirmed,
        "ascending_pre": asc_pre,
        "symmetrical_confirmed": symm_confirmed,
        "symmetrical_pre": symm_pre,
        "confirmed_breakouts": confirmed_breakouts,
        "pre_breakouts": pre_breakouts,
        "counts": {
            "ascending": len(ascending),
            "symmetrical": len(symmetrical),
            "ascending_confirmed": len(asc_confirmed),
            "ascending_pre": len(asc_pre),
            "symmetrical_confirmed": len(symm_confirmed),
            "symmetrical_pre": len(symm_pre),
            "confirmed_breakouts": len(confirmed_breakouts),
            "pre_breakouts": len(pre_breakouts),
            "total_patterns": len(ascending) + len(symmetrical),
        }
    }
    _SCAN_CACHE[cache_key] = result
    _LAST_SCAN_TIME[cache_key] = now_time
    return result


@app.get("/api/scanner/pole_and_flag")
async def scan_pole_and_flag(index: str = "nifty500", timeframe: str = "daily", refresh: str = "0"):
    norm_idx = universe_manager.normalize_index_param(index)
    universe = get_universe(norm_idx)
    force_refresh = (refresh == "1")
    cache_key = f"poleflag_{norm_idx}_{timeframe}"
    now_time = time.time()
    use_live = upstox_client.has_token()
    if not use_live and not force_refresh and cache_key in _SCAN_CACHE and (now_time - _LAST_SCAN_TIME.get(cache_key, 0) < 900):
        return _SCAN_CACHE[cache_key]

    ensure_universe_cached(universe, force_refresh=force_refresh)

    all_flags = []
    confirmed = []
    pre_breakouts = []
    seen_canon = set()

    is_weekly = (timeframe == "weekly")
    for sym in universe:
        d_c, w_c = fetch_candles(sym, fetch_if_missing=False)
        if not d_c:
            continue
        if norm_idx in ("midcap", "smallcap", "midsmall400"):
            elig_ok, _ = universe_manager.passes_section_eligibility(sym, norm_idx, d_c, seen_canon=seen_canon)
            if not elig_ok:
                continue
        c = w_c if is_weekly else d_c
        if not c or len(c) < 30:
            continue
        comp = get_company(sym)
        flag = strategies.detect_pole_and_flag(sym, comp, c, timeframe=timeframe)
        if flag:
            flag["market_cap_cr"] = universe_manager.get_market_cap_cr(sym)
            flag["avg_daily_volume"] = int(round(compute_avg_daily_volume(d_c)))
            flag["universe_section"] = norm_idx
            all_flags.append(flag)
            if flag["status"] in ("Pole & Flag Breakout", "Pole & Flag Retest"):
                confirmed.append(flag)
            elif flag["status"] == "Pole & Flag Forming":
                pre_breakouts.append(flag)

    all_flags.sort(key=lambda x: (0 if "Breakout" in x["status"] or "Retest" in x["status"] else 1, x["abs_distance"]))
    confirmed.sort(key=lambda x: x["abs_distance"])
    pre_breakouts.sort(key=lambda x: x["abs_distance"])

    result = {
        "last_updated": get_ist().strftime("%d-%b-%Y %I:%M %p IST"),
        "timeframe": timeframe.capitalize(),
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
    _SCAN_CACHE[cache_key] = result
    _LAST_SCAN_TIME[cache_key] = now_time
    return result


@app.get("/api/debug/{symbol}")
async def debug_symbol(symbol: str, strategy: str = "ascending", timeframe: str = "daily"):
    sym = symbol.upper()
    d_c, w_c = fetch_candles(sym, live_refresh=True)
    candles = w_c if timeframe == "weekly" else d_c
    if not candles:
        raise HTTPException(status_code=404, detail="Candle data not found")
    comp = get_company(sym)
    diag = strategies.get_strategy_debug(sym, comp, candles, strategy=strategy, timeframe=timeframe)
    return {
        "symbol": sym,
        "company": comp,
        "strategy": strategy,
        "timeframe": timeframe.capitalize(),
        "bars_analyzed": len(candles),
        **diag
    }


_FASTAPI_CHART_CACHE: Dict[str, dict] = {}

@app.get("/api/chart/{symbol}")
async def get_chart(symbol: str, tf: str = "daily", strategy: str = ""):
    sym = symbol.upper()
    strat = strategy.lower().strip()
    cache_key = f"{sym}_{tf}_{strat}"
    if not upstox_client.has_token() and cache_key in _FASTAPI_CHART_CACHE:
        return _FASTAPI_CHART_CACHE[cache_key]

    d_c, w_c = fetch_candles(sym, live_refresh=True)
    candles = w_c if tf == "weekly" else d_c
    if not candles:
        raise HTTPException(status_code=404, detail="Candles not found")
    closes = [c[4] for c in candles]
    highs = [c[2] for c in candles]
    lows = [c[3] for c in candles]
    ma44 = strategies.calculate_ma44(closes)
    ma44_high = strategies.calculate_ma44_high(highs)

    comp = get_company(sym)
    asc = strategies.detect_ascending_triangle(sym, comp, candles, timeframe=tf)
    symm = strategies.detect_symmetrical_triangle(sym, comp, candles, timeframe=tf)
    fw = strategies.detect_falling_wedge(sym, comp, candles, timeframe=tf)
    dc = strategies.detect_downward_channel(sym, comp, candles, timeframe=tf)
    poleflag = strategies.detect_pole_and_flag(sym, comp, candles, timeframe=tf)

    disp_bars = 260
    earliest_idx = len(candles)
    for pat_obj in (asc, symm, fw, dc, poleflag):
        if not pat_obj:
            continue
        start_d = str(pat_obj.get("pole_base_date") or pat_obj.get("pattern_start_date") or "")[:10]
        if start_d:
            for idx_b, bar in enumerate(candles):
                if str(bar[0])[:10] >= start_d:
                    if idx_b < earliest_idx:
                        earliest_idx = idx_b
                    break
    if earliest_idx < len(candles):
        needed_bars = (len(candles) - earliest_idx) + 12
        if needed_bars > disp_bars:
            disp_bars = min(len(candles), needed_bars)

    display_bars = candles[-disp_bars:] if len(candles) >= disp_bars else candles
    offset = len(candles) - len(display_bars)

    candle_data = [{"time": c[0], "open": c[1], "high": c[2], "low": c[3], "close": c[4], "volume": c[5]} for c in display_bars]
    ma_line = [{"time": c[0], "value": ma44[offset + i]} for i, c in enumerate(display_bars) if ma44[offset + i] is not None]
    ma_high_line = [{"time": c[0], "value": ma44_high[offset + i]} for i, c in enumerate(display_bars) if ma44_high[offset + i] is not None]

    current_ma = ma44[-1] if ma44 else None
    current_ma_high = ma44_high[-1] if ma44_high else None
    cmp_price = closes[-1] if closes else None
    dist_pct = round(((cmp_price - current_ma) / current_ma) * 100, 2) if current_ma else 0.0
    touch = strategies.is_touch(lows[-1], highs[-1], current_ma)
    status_44ma = strategies.get_status(touch, cmp_price, current_ma, dist_pct, cur_low=lows[-1], ma44_high=current_ma_high) or "Outside Band"

    payload = {
        "symbol": sym,
        "company": comp,
        "timeframe": tf,
        "candles": candle_data,
        "ma44_line": ma_line,
        "ma44_high_line": ma_high_line,
        "current_ma44": current_ma,
        "current_ma44_high": current_ma_high,
        "cmp": cmp_price,
        "status_44ma": status_44ma,
        "distance_pct": dist_pct,
        "ascending_pattern": asc,
        "symmetrical_pattern": symm,
        "falling_wedge_pattern": fw,
        "downward_channel_pattern": dc,
        "pole_and_flag_pattern": poleflag,
    }
    if not upstox_client.has_token():
        if len(_FASTAPI_CHART_CACHE) > 300:
            _FASTAPI_CHART_CACHE.pop(next(iter(_FASTAPI_CHART_CACHE)))
        _FASTAPI_CHART_CACHE[cache_key] = payload
    return payload


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=5000, reload=True)
