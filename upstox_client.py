"""
upstox_client.py — Upstox API v3 Read-Only Analytics Token Hybrid Client
=========================================================================
Uses Upstox's long-lived (1-year, read-only, zero daily OAuth) Analytics Token:
  - Batch 1D OHLCV quotes (GET /v3/market-quote/ohlc) up to 450 symbols per HTTP call
    (updates ~900 NSE stocks + Nifty 50 in just 2 requests).
  - Historical daily candles (GET /v3/historical-candle/.../days/1/to/from) up to 10y.
  - NSE instrument master cache (NSE.json.gz -> disk + compact in-RAM symbol map).
  - Graceful fallback: disables itself cleanly on 401/missing token so Yahoo Finance
    continues seamlessly without interrupting scanner availability.
"""

import os
import gzip
import json
import time
import threading
import datetime as dt
from urllib.parse import quote
from typing import Dict, List, Optional, Tuple, Any
import requests

UPSTOX_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
UPSTOX_V3_OHLC_URL = "https://api.upstox.com/v3/market-quote/ohlc"
UPSTOX_V3_HIST_URL = "https://api.upstox.com/v3/historical-candle"
NIFTY50_INDEX_KEY = "NSE_INDEX|Nifty 50"

MAX_BATCH_INSTRUMENTS = 450  # Upstox allows 500 per request; keep safety margin
_INSTRUMENTS_TTL_SEC = 86400.0  # Refresh instrument master once every 24h

_inst_lock = threading.Lock()
_eq_key_map: Dict[str, str] = {}
_index_nifty_key: str = NIFTY50_INDEX_KEY
_instruments_loaded_at: float = 0.0

_auth_lock = threading.Lock()
_invalid_token_seen: Optional[str] = None
_token_error_logged: bool = False

_hist_rate_lock = threading.Lock()
_last_hist_req_ts: float = 0.0
_HIST_MIN_INTERVAL_SEC = 0.14  # ~7 req/s (~420 req/min, safely under Upstox 500/min)

_thread_local = threading.local()


def get_analytics_token() -> str:
    """Returns configured Upstox Analytics (or manual access) token, stripped cleanly."""
    tok = os.environ.get("UPSTOX_ANALYTICS_TOKEN") or os.environ.get("UPSTOX_ACCESS_TOKEN") or ""
    return tok.strip()


def is_enabled() -> bool:
    """True when an Upstox token is configured and has not been rejected with 401."""
    tok = get_analytics_token()
    if not tok:
        return False
    with _auth_lock:
        return _invalid_token_seen != tok


def _mark_token_invalid(tok: str, reason: str = "") -> None:
    global _invalid_token_seen, _token_error_logged
    with _auth_lock:
        _invalid_token_seen = tok
        if not _token_error_logged:
            print(f"Upstox Analytics token disabled ({reason or '401 Unauthorized'}); falling back to Yahoo Finance.")
            _token_error_logged = True


def _get_session() -> requests.Session:
    sess = getattr(_thread_local, "upstox_session", None)
    if sess is None:
        sess = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=1)
        sess.mount("https://", adapter)
        sess.headers.update({"Accept": "application/json"})
        _thread_local.upstox_session = sess
    return sess


def _ist_date_from_ms(ts_ms: Any) -> Optional[str]:
    """Converts Upstox epoch milliseconds to IST calendar date YYYY-MM-DD."""
    try:
        ms_val = float(ts_ms)
        if ms_val <= 0:
            return None
        utc_dt = dt.datetime.fromtimestamp(ms_val / 1000.0, tz=dt.timezone.utc)
        ist_dt = utc_dt + dt.timedelta(hours=5, minutes=30)
        return ist_dt.strftime("%Y-%m-%d")
    except Exception:
        return None


def _current_ist_date_str() -> str:
    utc_now = dt.datetime.now(dt.timezone.utc)
    return (utc_now + dt.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")


def _parse_instruments_payload(raw_bytes: bytes) -> Tuple[Dict[str, str], str]:
    """Extracts compact symbol -> instrument_key mapping for NSE equities + Nifty 50."""
    text = gzip.decompress(raw_bytes).decode("utf-8")
    items = json.loads(text)
    eq_map: Dict[str, str] = {}
    eq_priority: Dict[str, int] = {}
    nifty_key = NIFTY50_INDEX_KEY

    for item in items:
        if not isinstance(item, dict):
            continue
        seg = item.get("segment")
        ikey = item.get("instrument_key")
        if not ikey:
            continue

        if seg == "NSE_EQ":
            tsym = str(item.get("trading_symbol") or item.get("symbol") or "").strip().upper()
            if not tsym:
                continue
            itype = str(item.get("instrument_type") or "").strip().upper()
            prio = 2 if itype == "EQ" else (1 if itype in ("BE", "SM") else 0)
            if tsym not in eq_map or prio > eq_priority.get(tsym, -1):
                eq_map[tsym] = str(ikey)
                eq_priority[tsym] = prio
        elif seg == "NSE_INDEX":
            name_u = str(item.get("name") or item.get("trading_symbol") or "").strip().upper()
            if name_u == "NIFTY 50":
                nifty_key = str(ikey)

    return eq_map, nifty_key


def ensure_instruments_loaded(cache_dir: Optional[str] = None, force: bool = False) -> bool:
    """
    Loads Upstox NSE instrument mapping into compact memory from disk cache (<24h)
    or downloads NSE.json.gz once. Memory footprint is <300 KB.
    """
    global _eq_key_map, _index_nifty_key, _instruments_loaded_at

    now_ts = time.time()
    with _inst_lock:
        if not force and _eq_key_map and (now_ts - _instruments_loaded_at) < _INSTRUMENTS_TTL_SEC:
            return True

    disk_path = os.path.join(cache_dir, "upstox_nse_instruments.json.gz") if cache_dir else None
    if not force and disk_path and os.path.exists(disk_path):
        try:
            age = now_ts - os.path.getmtime(disk_path)
            if age < _INSTRUMENTS_TTL_SEC:
                with open(disk_path, "rb") as f:
                    raw_disk = f.read()
                eq_map, nifty_k = _parse_instruments_payload(raw_disk)
                if eq_map:
                    with _inst_lock:
                        _eq_key_map = eq_map
                        _index_nifty_key = nifty_k
                        _instruments_loaded_at = now_ts
                    return True
        except Exception as exc:
            print(f"Upstox instrument disk cache warning: {exc}")

    try:
        resp = _get_session().get(UPSTOX_INSTRUMENTS_URL, timeout=20)
        if resp.status_code == 200 and resp.content:
            raw_net = resp.content
            eq_map, nifty_k = _parse_instruments_payload(raw_net)
            if eq_map:
                with _inst_lock:
                    _eq_key_map = eq_map
                    _index_nifty_key = nifty_k
                    _instruments_loaded_at = time.time()
                if disk_path:
                    try:
                        tmp_path = f"{disk_path}.tmp"
                        with open(tmp_path, "wb") as wf:
                            wf.write(raw_net)
                        os.replace(tmp_path, disk_path)
                    except Exception:
                        pass
                return True
    except Exception as exc:
        print(f"Upstox instrument master download warning: {exc}")

    # Stale disk fallback if live CDN fails
    if disk_path and os.path.exists(disk_path):
        try:
            with open(disk_path, "rb") as f:
                eq_map, nifty_k = _parse_instruments_payload(f.read())
            if eq_map:
                with _inst_lock:
                    _eq_key_map = eq_map
                    _index_nifty_key = nifty_k
                    _instruments_loaded_at = time.time()
                return True
        except Exception:
            pass
    return False


def resolve_instrument_key(symbol: str, symbol_map: Optional[Dict[str, str]] = None) -> Optional[str]:
    """Resolves internal scanner ticker (or ^NSEI) to Upstox instrument_key."""
    sym_u = (symbol or "").strip().upper()
    if not sym_u:
        return None
    if sym_u == "^NSEI":
        with _inst_lock:
            return _index_nifty_key

    clean = sym_u[:-3] if sym_u.endswith(".NS") else sym_u
    with _inst_lock:
        if clean in _eq_key_map:
            return _eq_key_map[clean]
        if symbol_map and clean in symbol_map:
            mapped = str(symbol_map[clean]).strip().upper()
            if mapped in _eq_key_map:
                return _eq_key_map[mapped]
    return None


def _extract_ohlc_bar(ohlc_obj: Any, today_cap: str) -> Optional[list]:
    if not isinstance(ohlc_obj, dict):
        return None
    try:
        o = float(ohlc_obj.get("open") or 0.0)
        h = float(ohlc_obj.get("high") or 0.0)
        l = float(ohlc_obj.get("low") or 0.0)
        c = float(ohlc_obj.get("close") or 0.0)
        v = int(float(ohlc_obj.get("volume") or 0))
        ts = ohlc_obj.get("ts")
    except (TypeError, ValueError):
        return None

    if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
        return None
    d_str = _ist_date_from_ms(ts)
    if not d_str or d_str > today_cap:
        return None
    return [d_str, round(o, 2), round(h, 2), round(l, 2), round(c, 2), v]


def fetch_batch_ohlc(
    symbols: List[str],
    symbol_map: Optional[Dict[str, str]] = None,
    cache_dir: Optional[str] = None,
) -> Dict[str, List[list]]:
    """
    Fetches previous & live daily OHLCV bars in batches of up to 450 instruments
    via GET /v3/market-quote/ohlc?interval=1d.
    Returns {symbol: [sorted valid bars]}. Unresolved or failed symbols are omitted.
    """
    if not symbols or not is_enabled():
        return {}
    if not ensure_instruments_loaded(cache_dir=cache_dir):
        return {}

    tok = get_analytics_token()
    if not tok:
        return {}

    # Build ordered key -> symbols mapping cleanly (handles potential aliases sharing same key)
    key_to_syms: Dict[str, List[str]] = {}
    unique_keys: List[str] = []
    for sym in symbols:
        ikey = resolve_instrument_key(sym, symbol_map=symbol_map)
        if not ikey:
            continue
        if ikey not in key_to_syms:
            key_to_syms[ikey] = []
            unique_keys.append(ikey)
        key_to_syms[ikey].append(sym)

    if not unique_keys:
        return {}

    results: Dict[str, List[list]] = {}
    today_cap = _current_ist_date_str()
    sess = _get_session()
    headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}

    for start in range(0, len(unique_keys), MAX_BATCH_INSTRUMENTS):
        if not is_enabled():
            break
        batch_keys = unique_keys[start : start + MAX_BATCH_INSTRUMENTS]
        try:
            resp = sess.get(
                UPSTOX_V3_OHLC_URL,
                params={"instrument_key": ",".join(batch_keys), "interval": "1d"},
                headers=headers,
                timeout=8,
            )
            if resp.status_code == 401:
                _mark_token_invalid(tok, "HTTP 401 on OHLC quote")
                break
            if resp.status_code == 429:
                time.sleep(0.4)
                continue
            if resp.status_code != 200:
                continue

            payload = resp.json()
            data_map = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data_map, dict):
                continue

            for resp_k, entry in data_map.items():
                if not isinstance(entry, dict):
                    continue
                inst_tok = entry.get("instrument_token") or entry.get("instrument_key")
                matched_syms = key_to_syms.get(inst_tok) or key_to_syms.get(resp_k)
                if not matched_syms:
                    # Handle NSE_EQ:SYMBOL key fallback if instrument_token missing
                    if isinstance(resp_k, str) and ":" in resp_k:
                        suffix_sym = resp_k.split(":", 1)[1].strip().upper()
                        alt_key = resolve_instrument_key(suffix_sym, symbol_map=symbol_map)
                        if alt_key:
                            matched_syms = key_to_syms.get(alt_key)
                if not matched_syms:
                    continue

                by_date: Dict[str, list] = {}
                for bar_key in ("prev_ohlc", "live_ohlc"):
                    bar = _extract_ohlc_bar(entry.get(bar_key), today_cap)
                    if bar:
                        by_date[bar[0]] = bar

                if by_date:
                    sorted_bars = [by_date[d] for d in sorted(by_date)]
                    for orig_sym in matched_syms:
                        results[orig_sym] = [list(b) for b in sorted_bars]
        except Exception:
            continue

    return results


def fetch_historical_daily(
    symbol: str,
    days: int = 1860,
    symbol_map: Optional[Dict[str, str]] = None,
    cache_dir: Optional[str] = None,
) -> Tuple[Optional[List[list]], Optional[str]]:
    """
    Fetches multi-year daily OHLCV history via GET /v3/historical-candle.
    Returns (candles_ascending, err_kind) where err_kind is None / 'transient' / 'perm'.
    """
    if not is_enabled():
        return None, "transient"
    if not ensure_instruments_loaded(cache_dir=cache_dir):
        return None, "transient"

    ikey = resolve_instrument_key(symbol, symbol_map=symbol_map)
    if not ikey:
        return None, "perm"

    tok = get_analytics_token()
    if not tok:
        return None, "transient"

    global _last_hist_req_ts

    utc_now = dt.datetime.now(dt.timezone.utc)
    ist_today = (utc_now + dt.timedelta(hours=5, minutes=30)).date()
    from_date = (ist_today - dt.timedelta(days=max(60, days))).isoformat()
    to_date = ist_today.isoformat()

    with _hist_rate_lock:
        now_m = time.monotonic()
        next_slot = max(now_m, _last_hist_req_ts + _HIST_MIN_INTERVAL_SEC)
        _last_hist_req_ts = next_slot
    wait_s = next_slot - now_m
    if wait_s > 0:
        time.sleep(wait_s)

    url = f"{UPSTOX_V3_HIST_URL}/{quote(ikey, safe='')}/days/1/{to_date}/{from_date}"
    try:
        resp = _get_session().get(
            url,
            headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
            timeout=8,
        )
        if resp.status_code == 401:
            _mark_token_invalid(tok, "HTTP 401 on historical-candle")
            return None, "transient"
        if resp.status_code == 429 or resp.status_code >= 500:
            return None, "transient"
        if resp.status_code in (400, 404):
            return None, "perm"
        if resp.status_code != 200:
            return None, "transient"

        payload = resp.json()
        raw_candles = (payload.get("data") or {}).get("candles") if isinstance(payload, dict) else None
        if not raw_candles:
            return None, "perm"

        by_date: Dict[str, list] = {}
        for row in raw_candles:
            if not row or len(row) < 6:
                continue
            d_str = str(row[0])[:10]
            try:
                o = float(row[1])
                h = float(row[2])
                l = float(row[3])
                c = float(row[4])
                v = int(float(row[5] or 0))
            except (TypeError, ValueError):
                continue
            if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
                continue
            by_date[d_str] = [d_str, round(o, 2), round(h, 2), round(l, 2), round(c, 2), v]

        if not by_date:
            return None, "perm"

        daily = [by_date[d] for d in sorted(by_date)]
        return daily, None
    except Exception:
        return None, "transient"
