"""
upstox_client.py — Upstox API v3 High-Speed Live & Historical Client
====================================================================
Uses Upstox's long-lived (1-year, read-only, zero daily OAuth) Analytics Token:
  - Live Batch 1D OHLCV quotes (GET /v3/market-quote/ohlc) up to 500 symbols per HTTP call,
    dispatched concurrently across chunks for sub-second (<1s) live market refresh with zero cache.
  - Historical daily candles (GET /v3/historical-candle/.../days/1/to/from) with rolling-window
    burst pacing (up to 25 req/s, <=460 req/61s) to stay safely under Upstox limits.
  - NSE instrument master map (NSE.json.gz -> compact in-RAM symbol map).
"""

import io
import os
import re
import gzip
import json
import time
import base64
import threading
import datetime as dt
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote
from typing import Dict, List, Optional, Tuple, Any
import requests

UPSTOX_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
UPSTOX_V3_OHLC_URL = "https://api.upstox.com/v3/market-quote/ohlc"
UPSTOX_V3_HIST_URL = "https://api.upstox.com/v3/historical-candle"
NIFTY50_INDEX_KEY = "NSE_INDEX|Nifty 50"

MAX_BATCH_INSTRUMENTS = 500  # Upstox v3 market-quote allows up to 500 instrument keys per request
_INSTRUMENTS_TTL_SEC = 86400.0  # Refresh instrument master once every 24h

_inst_lock = threading.Lock()
_inst_download_lock = threading.Lock()
_eq_key_map: Dict[str, str] = {}
_eq_type_map: Dict[str, str] = {}
_eq_name_map: Dict[str, str] = {}
_index_nifty_key: str = NIFTY50_INDEX_KEY
_instruments_loaded_at: float = 0.0

_auth_lock = threading.Lock()
_invalid_token_seen: Optional[str] = None
_token_error_logged: bool = False

_stats_lock = threading.Lock()
_stats = {
    "batch_ohlc_calls": 0,
    "batch_ohlc_symbols": 0,
    "hist_calls": 0,
    "hist_hits": 0,
    "rate_limit_429": 0,
    "last_error": None,
}

_hist_rate_lock = threading.Lock()
_hist_req_times_1s: deque = deque()
_hist_req_times_1m: deque = deque()
_HIST_MIN_INTERVAL_SEC = 0.0225  # Smooth ~44.4 req/s pacing prevents Upstox edge burst 429s
_HIST_MAX_PER_SEC = 46
_HIST_MAX_PER_MIN = 496
_HIST_MIN_WINDOW_SEC = 60.2
_next_hist_dispatch_at: float = 0.0
_hist_cooldown_until: float = 0.0
_hist_backoff_sec: float = 0.65

_thread_local = threading.local()


_TOKEN_ENV_KEYS = (
    "UPSTOX_ANALYTICS_TOKEN",
    "UPSTOX_ACCESS_TOKEN",
    "UPSTOX_API_TOKEN",
    "UPSTOX_TOKEN",
    "UPSTOX_AUTH_TOKEN",
)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def _clean_token_value(raw: str) -> str:
    """Normalizes pasted tokens: strips whitespace, enclosing quotes, and accidental 'Bearer ' prefix."""
    tok = (raw or "").strip()
    while len(tok) >= 2 and ((tok[0] == '"' and tok[-1] == '"') or (tok[0] == "'" and tok[-1] == "'")):
        tok = tok[1:-1].strip()
    while tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    while len(tok) >= 2 and ((tok[0] == '"' and tok[-1] == '"') or (tok[0] == "'" and tok[-1] == "'")):
        tok = tok[1:-1].strip()
    return tok.strip()


def _find_configured_token() -> Tuple[str, Optional[str]]:
    """Returns (cleaned_token, env_var_name) checking canonical & common Upstox token env keys."""
    for key in _TOKEN_ENV_KEYS:
        val = _clean_token_value(os.environ.get(key) or "")
        if val:
            return val, key
    # Handle accidental leading/trailing whitespace or lowercase env key names on hosting dashboards
    wanted = {k: k for k in _TOKEN_ENV_KEYS}
    for env_k, env_v in os.environ.items():
        norm_k = str(env_k or "").strip().upper()
        if norm_k in wanted:
            val = _clean_token_value(env_v or "")
            if val:
                return val, env_k
    return "", None


def get_analytics_token() -> str:
    """Returns configured Upstox Analytics (or manual access) token, cleaned safely."""
    tok, _ = _find_configured_token()
    return tok


def _inspect_token_shape(tok: str) -> Dict[str, Any]:
    """Safely inspects JWT expiry/format locally without exposing secret characters."""
    if not tok:
        return {"looks_like_jwt": False, "looks_like_uuid": False, "expired": None, "expires_at_ist": None}
    looks_like_uuid = bool(_UUID_RE.match(tok))
    parts = tok.split(".")
    if len(parts) != 3 or not all(parts):
        return {
            "looks_like_jwt": False,
            "looks_like_uuid": looks_like_uuid,
            "expired": None,
            "expires_at_ist": None,
        }
    try:
        b64 = parts[1] + ("=" * ((4 - len(parts[1]) % 4) % 4))
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("JWT payload not object")
        exp_ts = payload.get("exp")
        if exp_ts is not None:
            exp_f = float(exp_ts)
            exp_ist = (
                dt.datetime.fromtimestamp(exp_f, tz=dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)
            ).strftime("%Y-%m-%d %H:%M IST")
            return {
                "looks_like_jwt": True,
                "looks_like_uuid": False,
                "expired": time.time() >= exp_f,
                "expires_at_ist": exp_ist,
            }
        return {"looks_like_jwt": True, "looks_like_uuid": False, "expired": False, "expires_at_ist": None}
    except Exception:
        return {"looks_like_jwt": False, "looks_like_uuid": looks_like_uuid, "expired": None, "expires_at_ist": None}


def is_enabled() -> bool:
    """True when an Upstox token is configured, structurally valid/unexpired, and not rejected with 401."""
    tok = get_analytics_token()
    if not tok:
        return False
    meta = _inspect_token_shape(tok)
    if meta["looks_like_uuid"] or meta["expired"] is True:
        return False
    with _auth_lock:
        return _invalid_token_seen != tok


def _extract_upstox_error(resp, default_msg: str) -> str:
    """Extracts concise Upstox error detail from HTTP JSON body when available."""
    try:
        body = resp.json()
        if isinstance(body, dict):
            errs = body.get("errors")
            if isinstance(errs, list) and errs:
                first = errs[0]
                if isinstance(first, dict):
                    msg = first.get("message") or first.get("errorCode")
                    if msg:
                        return f"{default_msg}: {msg}"
            msg = body.get("message") or body.get("error")
            if msg:
                return f"{default_msg}: {msg}"
    except Exception:
        pass
    return default_msg


def probe_token() -> Tuple[bool, str]:
    """Performs a single lightweight OHLC check to validate the configured token against Upstox API v3."""
    global _invalid_token_seen, _token_error_logged
    tok, env_key = _find_configured_token()
    if not tok:
        return False, "Token not found in environment."
    meta = _inspect_token_shape(tok)
    if meta["looks_like_uuid"]:
        return False, f"{env_key or 'UPSTOX_ANALYTICS_TOKEN'} contains an API Key UUID instead of a JWT Access/Analytics Token."
    if meta["expired"] is True:
        return False, f"Token in {env_key or 'UPSTOX_ANALYTICS_TOKEN'} expired on {meta['expires_at_ist']}."

    try:
        resp = _get_session().get(
            UPSTOX_V3_OHLC_URL,
            params={"instrument_key": NIFTY50_INDEX_KEY, "interval": "1d"},
            headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
            timeout=6,
        )
        try:
            code = resp.status_code
            err_msg = _extract_upstox_error(resp, f"HTTP {code} on Upstox quote probe") if code != 200 else ""
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()

        if code == 200:
            with _auth_lock:
                if _invalid_token_seen == tok:
                    _invalid_token_seen = None
                _token_error_logged = False
            with _stats_lock:
                _stats["last_error"] = None
            return True, "OK"
        if code == 401:
            _mark_token_invalid(tok, err_msg)
            return False, err_msg
        return False, err_msg or f"HTTP {code} during Upstox verification."
    except Exception as exc:
        return False, f"Network error verifying Upstox token: {exc}"


def get_token_diagnostics(reprobe_if_invalid: bool = False) -> Dict[str, Any]:
    """Returns safe non-secret token diagnostics + actionable fix instructions."""
    tok, env_key = _find_configured_token()
    meta = _inspect_token_shape(tok)
    api_key_set = bool((os.environ.get("UPSTOX_API_KEY") or "").strip())

    if reprobe_if_invalid and tok and not meta["looks_like_uuid"] and meta["expired"] is not True:
        with _auth_lock:
            was_invalid = (_invalid_token_seen == tok)
        if was_invalid:
            probe_token()

    with _auth_lock:
        invalid_seen = bool(tok and _invalid_token_seen == tok)
    with _stats_lock:
        last_err = _stats.get("last_error")

    enabled = is_enabled()
    if enabled:
        msg = f"Upstox token active ({env_key or 'UPSTOX_ANALYTICS_TOKEN'}" + (
            f", expires {meta['expires_at_ist']})" if meta.get("expires_at_ist") else ")"
        )
    elif not tok:
        if api_key_set:
            msg = (
                "Found UPSTOX_API_KEY, but UPSTOX_ANALYTICS_TOKEN is missing on Render. "
                "Generate the Analytics Token in Upstox Developer Apps -> Analytics tab, set UPSTOX_ANALYTICS_TOKEN in Render Environment, "
                "and click Save, rebuild, and deploy."
            )
        else:
            msg = (
                "UPSTOX_ANALYTICS_TOKEN is not present in the running Render container. "
                "Check the variable name is UPSTOX_ANALYTICS_TOKEN in Render Environment, click 'Save, rebuild, and deploy', "
                "wait for 'Your service is live', and refresh."
            )
    elif meta["looks_like_uuid"]:
        msg = (
            f"{env_key or 'UPSTOX_ANALYTICS_TOKEN'} contains a 36-char API Key (UUID) instead of a token. "
            "Open Upstox Developer Apps -> 'Analytics' tab (or Algo Trading -> 'Generate' Access Token), copy the long 'eyJ...' token, "
            "update UPSTOX_ANALYTICS_TOKEN on Render, and redeploy."
        )
    elif meta["expired"] is True:
        msg = (
            f"Upstox token in {env_key or 'UPSTOX_ANALYTICS_TOKEN'} expired at {meta['expires_at_ist']}. "
            "Daily Algo Trading tokens expire at 03:30 AM IST — generate a 1-year token under Upstox Developer Apps -> 'Analytics' tab "
            "and update UPSTOX_ANALYTICS_TOKEN on Render."
        )
    else:
        detail = f" ({last_err})" if last_err else ""
        msg = (
            f"Upstox rejected {env_key or 'UPSTOX_ANALYTICS_TOKEN'} with HTTP 401{detail}. "
            "Verify you copied the live 'eyJ...' token from Upstox Apps -> 'Analytics' tab (not API Secret and not Sandbox), "
            "update UPSTOX_ANALYTICS_TOKEN on Render, and redeploy."
        )

    return {
        "enabled": enabled,
        "configured": bool(tok),
        "env_var": env_key,
        "token_length": len(tok),
        "looks_like_jwt": meta["looks_like_jwt"],
        "looks_like_uuid": meta["looks_like_uuid"],
        "expired": meta["expired"],
        "expires_at_ist": meta["expires_at_ist"],
        "rejected_401": invalid_seen,
        "last_error": last_err,
        "message": msg,
    }


def _mark_token_invalid(tok: str, reason: str = "") -> None:
    global _invalid_token_seen, _token_error_logged
    with _auth_lock:
        _invalid_token_seen = tok
        if not _token_error_logged:
            print(f"Upstox Analytics token disabled ({reason or '401 Unauthorized'}); update UPSTOX_ANALYTICS_TOKEN.")
            _token_error_logged = True
    with _stats_lock:
        _stats["last_error"] = reason or "401 Unauthorized"


def _inc_stat(key: str, delta: int = 1, last_error: Optional[str] = None) -> None:
    with _stats_lock:
        _stats[key] = _stats.get(key, 0) + delta
        if last_error is not None:
            _stats["last_error"] = last_error


def get_stats() -> Dict[str, Any]:
    """Returns live Upstox client telemetry for /api/cache-status verification."""
    with _inst_lock:
        inst_cnt = len(_eq_key_map)
    with _stats_lock:
        snap = dict(_stats)
    snap["instruments_count"] = inst_cnt
    snap["enabled"] = is_enabled()
    return snap


def _get_session() -> requests.Session:
    sess = getattr(_thread_local, "upstox_session", None)
    if sess is None:
        sess = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=1)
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


class _IterByteStream:
    """Adapts a requests.iter_content chunk iterator into a buffered read() stream for gzip."""

    def __init__(self, chunk_iter):
        self._iter = iter(chunk_iter)
        self._buf = bytearray()

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            parts = [bytes(self._buf)]
            self._buf.clear()
            for ch in self._iter:
                if ch:
                    parts.append(ch)
            return b"".join(parts)

        while len(self._buf) < n:
            try:
                ch = next(self._iter)
                if ch:
                    self._buf.extend(ch)
            except StopIteration:
                break
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out


class _PeekByteStream:
    """Lightweight prefix-preserving byte stream to auto-detect gzip vs plain JSON."""

    def __init__(self, stream, prefix: bytes):
        self._stream = stream
        self._prefix = prefix

    def read(self, n: int = -1) -> bytes:
        if self._prefix:
            if n is None or n < 0:
                rest = self._stream.read()
                out = self._prefix + rest
                self._prefix = b""
                return out
            take = self._prefix[:n]
            self._prefix = self._prefix[n:]
            if len(take) < n:
                return take + self._stream.read(n - len(take))
            return take
        return self._stream.read() if (n is None or n < 0) else self._stream.read(n)


_NON_CASH_SUFFIXES = ("-RE", "-SG", "-GS", "-BL", "-SM", "-ST", "BEES", "ETF", "IETF")
_NON_CASH_NAME_KEYWORDS = (
    "ETF", "EXCHANGE TRADED", "MUTUAL FUND", "SOVEREIGN GOLD",
    "GOVERNMENT OF INDIA", "G-SEC", "TREASURY BILL", "INDEX FUND",
)


def _format_nse_company_name(raw_name: Any) -> str:
    txt = re.sub(r"\s+", " ", str(raw_name or "").strip())
    if not txt:
        return ""
    if txt.isupper():
        titled = txt.title()
        titled = re.sub(r"\b(Ltd|Pvt|Ind|Corp|Mfg|Co|Hsg|Fin)\b", lambda m: m.group(1), titled)
        titled = titled.replace(" Limited", " Ltd.")
        return titled
    return txt


def _ingest_instrument_item(
    item: Any,
    eq_map: Dict[str, str],
    eq_priority: Dict[str, int],
    nifty_key: str,
    eq_types: Optional[Dict[str, str]] = None,
    eq_names: Optional[Dict[str, str]] = None,
) -> str:
    if not isinstance(item, dict):
        return nifty_key
    seg = item.get("segment")
    ikey = item.get("instrument_key")
    if not ikey:
        return nifty_key

    if seg == "NSE_EQ":
        tsym = str(item.get("trading_symbol") or item.get("symbol") or "").strip().upper()
        if not tsym:
            return nifty_key
        itype = str(item.get("instrument_type") or "").strip().upper()
        prio = 2 if itype == "EQ" else (1 if itype in ("BE", "SM") else 0)
        if tsym not in eq_map or prio > eq_priority.get(tsym, -1):
            eq_map[tsym] = str(ikey)
            eq_priority[tsym] = prio
            if eq_types is not None and itype:
                eq_types[tsym] = itype
            if eq_names is not None:
                cname = _format_nse_company_name(item.get("name"))
                if cname:
                    eq_names[tsym] = cname
    elif seg == "NSE_INDEX":
        name_u = str(item.get("name") or item.get("trading_symbol") or "").strip().upper()
        if name_u == "NIFTY 50":
            return str(ikey)
    return nifty_key


def _parse_instruments_stream_full(
    byte_stream,
) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str], str]:
    """
    Streaming parser extracting compact symbol -> instrument_key/type/name maps in <4 MB RAM
    instead of decompressing the full ~100 MB NSE.json master into memory at once.
    Supports Upstox's full JSON array plus our compact_v1 / compact_v2 gzipped caches.
    """
    magic = byte_stream.read(2)
    if not magic:
        return {}, {}, {}, NIFTY50_INDEX_KEY
    full_stream = _PeekByteStream(byte_stream, magic)
    raw_reader = gzip.GzipFile(fileobj=full_stream) if magic == b"\x1f\x8b" else full_stream
    text_stream = io.TextIOWrapper(raw_reader, encoding="utf-8", errors="replace")

    eq_map: Dict[str, str] = {}
    eq_types: Dict[str, str] = {}
    eq_names: Dict[str, str] = {}
    eq_priority: Dict[str, int] = {}
    nifty_key = NIFTY50_INDEX_KEY
    decoder = json.JSONDecoder()
    buf = ""
    pos = 0
    started_array = False

    try:
        while True:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos >= len(buf):
                more = text_stream.read(65536)
                buf = more
                pos = 0
                if not buf:
                    break
                continue

            if not started_array:
                ch = buf[pos]
                if ch == "{":
                    rest = buf[pos:] + text_stream.read()
                    compact = json.loads(rest)
                    if isinstance(compact, dict) and isinstance(compact.get("eq"), dict):
                        parsed_eq = {str(k).upper(): str(v) for k, v in compact["eq"].items() if k and v}
                        raw_t = compact.get("types")
                        parsed_t = {str(k).upper(): str(v).upper() for k, v in raw_t.items() if k and v} if isinstance(raw_t, dict) else {}
                        raw_n = compact.get("names")
                        parsed_n = {str(k).upper(): str(v) for k, v in raw_n.items() if k and v} if isinstance(raw_n, dict) else {}
                        parsed_nifty = str(compact.get("nifty") or NIFTY50_INDEX_KEY)
                        return parsed_eq, parsed_t, parsed_n, parsed_nifty
                    return eq_map, eq_types, eq_names, nifty_key
                if ch == "[":
                    started_array = True
                    pos += 1
                    continue
                break

            if buf[pos] == "]":
                break

            if (len(buf) - pos) < 8192:
                more = text_stream.read(65536)
                if more:
                    buf = buf[pos:] + more
                    pos = 0

            try:
                item, next_pos = decoder.raw_decode(buf, pos)
                pos = next_pos
                nifty_key = _ingest_instrument_item(
                    item, eq_map, eq_priority, nifty_key, eq_types=eq_types, eq_names=eq_names
                )
                if pos > 32768:
                    buf = buf[pos:]
                    pos = 0
            except json.JSONDecodeError:
                more = text_stream.read(65536)
                if not more:
                    break
                buf = buf[pos:] + more
                pos = 0
    finally:
        try:
            text_stream.detach()
        except Exception:
            pass
        if isinstance(raw_reader, gzip.GzipFile):
            try:
                raw_reader.close()
            except Exception:
                pass

    return eq_map, eq_types, eq_names, nifty_key


def _parse_instruments_stream(byte_stream) -> Tuple[Dict[str, str], str]:
    """Compatibility wrapper returning (symbol -> instrument_key map, nifty50_key)."""
    eq_map, _, _, nifty_key = _parse_instruments_stream_full(byte_stream)
    return eq_map, nifty_key


def _parse_instruments_payload(raw_bytes: bytes) -> Tuple[Dict[str, str], str]:
    """Extracts compact symbol -> instrument_key mapping for NSE equities + Nifty 50."""
    return _parse_instruments_stream(io.BytesIO(raw_bytes))


def ensure_instruments_loaded(cache_dir: Optional[str] = None, force: bool = False) -> bool:
    """
    Loads Upstox NSE instrument mapping into compact memory from disk cache (<24h)
    or streams NSE.json.gz in 64 KB chunks via single-flight locking (<4 MB peak RAM).
    """
    global _eq_key_map, _eq_type_map, _eq_name_map, _index_nifty_key, _instruments_loaded_at

    now_ts = time.time()
    with _inst_lock:
        if not force and _eq_key_map and (now_ts - _instruments_loaded_at) < _INSTRUMENTS_TTL_SEC:
            return True

    with _inst_download_lock:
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
                        eq_map, eq_types, eq_names, nifty_k = _parse_instruments_stream_full(f)
                    if eq_map and eq_types:
                        with _inst_lock:
                            _eq_key_map = eq_map
                            _eq_type_map = eq_types
                            _eq_name_map = eq_names
                            _index_nifty_key = nifty_k
                            _instruments_loaded_at = now_ts
                        return True
            except Exception as exc:
                print(f"Upstox instrument disk cache warning: {exc}")

        try:
            resp = _get_session().get(UPSTOX_INSTRUMENTS_URL, timeout=25, stream=True)
            if resp.status_code == 200:
                try:
                    eq_map, eq_types, eq_names, nifty_k = _parse_instruments_stream_full(
                        _IterByteStream(resp.iter_content(chunk_size=262144))
                    )
                finally:
                    resp.close()
                if eq_map:
                    with _inst_lock:
                        _eq_key_map = eq_map
                        _eq_type_map = eq_types
                        _eq_name_map = eq_names
                        _index_nifty_key = nifty_k
                        _instruments_loaded_at = time.time()
                    print(f"Upstox NSE instrument master loaded ({len(eq_map)} equity keys).")
                    if disk_path:
                        try:
                            tmp_path = f"{disk_path}.tmp"
                            compact_payload = json.dumps(
                                {
                                    "schema": "compact_v2",
                                    "eq": eq_map,
                                    "types": eq_types,
                                    "names": eq_names,
                                    "nifty": nifty_k,
                                },
                                separators=(",", ":"),
                            ).encode("utf-8")
                            with gzip.open(tmp_path, "wb", compresslevel=1) as wf:
                                wf.write(compact_payload)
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
                    eq_map, eq_types, eq_names, nifty_k = _parse_instruments_stream_full(f)
                if eq_map:
                    with _inst_lock:
                        _eq_key_map = eq_map
                        _eq_type_map = eq_types
                        _eq_name_map = eq_names
                        _index_nifty_key = nifty_k
                        _instruments_loaded_at = time.time()
                    print(f"Upstox NSE instrument master loaded ({len(eq_map)} equity keys).")
                    return True
            except Exception:
                pass
        return False


def get_nse_eq_candidates() -> List[str]:
    """
    Returns clean NSE mainboard cash-segment Equity tickers (`instrument_type == 'EQ'`,
    excluding bonds, sovereign gold bonds, rights entitlements, and obvious index ETFs).
    """
    with _inst_lock:
        keys = list(_eq_key_map.keys())
        types_snap = dict(_eq_type_map)
        names_snap = dict(_eq_name_map)

    candidates: List[str] = []
    has_types = bool(types_snap)
    for sym in sorted(keys):
        if has_types and types_snap.get(sym) != "EQ":
            continue
        if not sym or not sym[0].isalpha() or len(sym) > 16:
            continue
        if sym.endswith(_NON_CASH_SUFFIXES):
            continue
        cname_u = (names_snap.get(sym) or "").upper()
        if cname_u and any(kw in cname_u for kw in _NON_CASH_NAME_KEYWORDS):
            continue
        candidates.append(sym)
    return candidates


def get_instrument_company_name(symbol: str) -> Optional[str]:
    """Returns clean NSE equity company name from Upstox instrument master if loaded."""
    sym_u = (symbol or "").strip().upper()
    if sym_u.endswith(".NS"):
        sym_u = sym_u[:-3]
    with _inst_lock:
        return _eq_name_map.get(sym_u)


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
    Fetches previous & live daily OHLCV bars concurrently in batches of up to 500
    instruments via GET /v3/market-quote/ohlc?interval=1d (completes in <1s, zero cache).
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

    today_cap = _current_ist_date_str()
    headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    chunks = [
        unique_keys[start : start + MAX_BATCH_INSTRUMENTS]
        for start in range(0, len(unique_keys), MAX_BATCH_INSTRUMENTS)
    ]

    def _fetch_chunk(batch_keys: List[str]) -> Tuple[Dict[str, List[list]], int]:
        chunk_out: Dict[str, List[list]] = {}
        hit_cnt = 0
        if not is_enabled():
            return chunk_out, 0
        sess = _get_session()
        try:
            _inc_stat("batch_ohlc_calls", 1)
            resp = sess.get(
                UPSTOX_V3_OHLC_URL,
                params={"instrument_key": ",".join(batch_keys), "interval": "1d"},
                headers=headers,
                timeout=5,
            )
            try:
                status_code = resp.status_code
                payload = resp.json() if status_code == 200 else None
                err_401 = _extract_upstox_error(resp, "HTTP 401 on OHLC quote") if status_code == 401 else None
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()

            if status_code == 401:
                _mark_token_invalid(tok, err_401 or "HTTP 401 on OHLC quote")
                return chunk_out, 0
            if status_code == 429:
                _inc_stat("rate_limit_429", 1, last_error="HTTP 429 on OHLC quote")
                time.sleep(0.35)
                return chunk_out, 0
            if status_code != 200 or payload is None:
                _inc_stat("batch_ohlc_calls", 0, last_error=f"HTTP {status_code} on OHLC quote")
                return chunk_out, 0

            data_map = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data_map, dict):
                return chunk_out, 0

            for resp_k, entry in data_map.items():
                if not isinstance(entry, dict):
                    continue
                inst_tok = entry.get("instrument_token") or entry.get("instrument_key")
                matched_syms = key_to_syms.get(inst_tok) or key_to_syms.get(resp_k)
                if not matched_syms and isinstance(resp_k, str) and ":" in resp_k:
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
                        chunk_out[orig_sym] = [list(b) for b in sorted_bars]
                        hit_cnt += 1
        except Exception as exc:
            _inc_stat("batch_ohlc_calls", 0, last_error=str(exc))
        return chunk_out, hit_cnt

    results: Dict[str, List[list]] = {}
    total_hits = 0
    if len(chunks) == 1:
        results, total_hits = _fetch_chunk(chunks[0])
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            for fut in as_completed(pool.submit(_fetch_chunk, ch) for ch in chunks):
                try:
                    c_res, c_hits = fut.result()
                    results.update(c_res)
                    total_hits += c_hits
                except Exception:
                    pass

    if total_hits > 0:
        _inc_stat("batch_ohlc_symbols", total_hits)
    return results


def _record_hist_429_backoff() -> float:
    """Applies a shared exponential cooldown across all worker threads on HTTP 429."""
    global _hist_cooldown_until, _hist_backoff_sec, _next_hist_dispatch_at
    with _hist_rate_lock:
        now_m = time.monotonic()
        pause = _hist_backoff_sec
        _hist_cooldown_until = max(_hist_cooldown_until, now_m + pause)
        _next_hist_dispatch_at = max(_next_hist_dispatch_at, _hist_cooldown_until)
        _hist_backoff_sec = min(4.0, max(0.65, _hist_backoff_sec * 1.5))
        return pause


def _record_hist_ok() -> None:
    global _hist_backoff_sec
    with _hist_rate_lock:
        if _hist_backoff_sec > 0.65:
            _hist_backoff_sec = max(0.65, _hist_backoff_sec * 0.8)


def _acquire_hist_rate_slot() -> None:
    """Smooth monotonic token-bucket pacer staying cleanly under Upstox limits (50/s, 500/m) without 429 storms."""
    global _next_hist_dispatch_at
    while True:
        wait_s = 0.0
        with _hist_rate_lock:
            now_m = time.monotonic()
            if now_m < _hist_cooldown_until:
                wait_s = (_hist_cooldown_until - now_m) + 0.02
            else:
                while _hist_req_times_1s and (now_m - _hist_req_times_1s[0]) >= 1.02:
                    _hist_req_times_1s.popleft()
                while _hist_req_times_1m and (now_m - _hist_req_times_1m[0]) >= _HIST_MIN_WINDOW_SEC:
                    _hist_req_times_1m.popleft()

                if len(_hist_req_times_1m) >= _HIST_MAX_PER_MIN:
                    wait_s = max(0.02, _HIST_MIN_WINDOW_SEC - (now_m - _hist_req_times_1m[0]))
                elif len(_hist_req_times_1s) >= _HIST_MAX_PER_SEC:
                    wait_s = max(0.01, 1.02 - (now_m - _hist_req_times_1s[0]))
                elif now_m + 0.0005 < _next_hist_dispatch_at:
                    wait_s = _next_hist_dispatch_at - now_m
                else:
                    _hist_req_times_1s.append(now_m)
                    _hist_req_times_1m.append(now_m)
                    _next_hist_dispatch_at = max(now_m, _next_hist_dispatch_at) + _HIST_MIN_INTERVAL_SEC
                    return
        time.sleep(min(wait_s, 1.5))


def fetch_historical_daily(
    symbol: str,
    days: int = 850,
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

    utc_now = dt.datetime.now(dt.timezone.utc)
    ist_today = (utc_now + dt.timedelta(hours=5, minutes=30)).date()
    from_date = (ist_today - dt.timedelta(days=max(60, days))).isoformat()
    to_date = ist_today.isoformat()
    url = f"{UPSTOX_V3_HIST_URL}/{quote(ikey, safe='')}/days/1/{to_date}/{from_date}"

    for attempt in range(2):
        _acquire_hist_rate_slot()
        try:
            _inc_stat("hist_calls", 1)
            resp = _get_session().get(
                url,
                headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
                timeout=4.5,
            )
            try:
                status_code = resp.status_code
                payload = resp.json() if status_code == 200 else None
                err_401 = _extract_upstox_error(resp, "HTTP 401 on historical-candle") if status_code == 401 else None
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()

            if status_code == 401:
                _mark_token_invalid(tok, err_401 or "HTTP 401 on historical-candle")
                return None, "transient"
            if status_code == 429:
                _inc_stat("rate_limit_429", 1, last_error="HTTP 429 on historical-candle")
                _record_hist_429_backoff()
                if attempt == 0:
                    continue
                return None, "transient"
            if status_code >= 500:
                _inc_stat("hist_calls", 0, last_error=f"HTTP {status_code} on historical-candle")
                return None, "transient"
            if status_code in (400, 404):
                return None, "perm"
            if status_code != 200 or payload is None:
                return None, "transient"

            raw_candles = (payload.get("data") or {}).get("candles") if isinstance(payload, dict) else None
            if not raw_candles:
                return None, "perm"
            _record_hist_ok()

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
            _inc_stat("hist_hits", 1)
            return daily, None
        except Exception as exc:
            _inc_stat("hist_calls", 0, last_error=str(exc))
            if attempt == 0:
                continue
            return None, "transient"

    return None, "transient"
