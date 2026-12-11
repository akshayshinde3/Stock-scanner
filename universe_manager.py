"""
universe_manager.py — NSE Universe, Market-Cap, SEBI Rank & Deduplication Manager
=================================================================================
Discovers the full NSE equity universe, fetches & caches market capitalization
(in INR Crore) via Yahoo Finance v7 bulk quotes (with NSE fallback), classifies
stocks by SEBI/AMFI full market-cap rank:
  - Rank 1–100   : Large-Cap
  - Rank 101–250 : Mid-Cap
  - Rank 251+    : Small-Cap

Enforces strict section priority & NSE canonical-symbol deduplication:
  1. Nifty 500   (preserved unchanged from nifty500.txt)
  2. Mid-Cap     (non-Nifty 500, SEBI rank 101–250, MCap > ₹1,000 Cr, Avg Vol > 1,00,000)
  3. Small-Cap   (non-Nifty 500 & non-Mid-Cap, SEBI rank 251+, MCap > ₹1,000 Cr, Avg Vol > 1,00,000)
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import gc
import gzip
import io
import json
import os
import random
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

from patterns.config import (
    MIN_ELIGIBLE_AVG_DAILY_VOL,
    MIN_ELIGIBLE_MARKET_CAP_CR,
    SEBI_LARGECAP_MAX_RANK,
    SEBI_MIDCAP_MAX_RANK,
)
from patterns.geometry import compute_avg_daily_volume

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
PERSISTENT_DIR = "/data" if os.path.isdir("/data") else DATA_DIR
META_CACHE_GZ_FILE = os.path.join(PERSISTENT_DIR, "universe_meta_cache.json.gz")
META_FALLBACK_GZ_FILE = os.path.join(DATA_DIR, "universe_meta_cache.json.gz")

META_REFRESH_TTL_SEC = 12 * 3600.0  # Refresh NSE master + market caps every 12h
META_RETRY_COOLDOWN_SEC = 300.0     # Retry failed metadata fetch after 5m

# Safe mathematical pre-screen for background OHLCV download queue:
# With ~63 trading days in 3M, sum_20D <= sum_3M ~= 63 * avg_3M, so if avg_3M < 25k
# (and 10D < 40k), 20D avg cannot reach 1,00,000 shares/day. Unknown (None) always passes.
_PREFILTER_MIN_3M_VOL = 25_000.0
_PREFILTER_MIN_10D_VOL = 40_000.0

# Canonical NSE ticker renames / Yahoo Finance ticker aliases
SYMBOL_MAP: Dict[str, str] = {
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
    "SUVENPHAR": "COHANCE",
    "CENTURYTEX": "ABREL",
    "HBLPOWER": "HBLENGINE",
    "SWANENERGY": "SWANCORP",
    "PEL": "PIRAMALFIN",
    "EIHHOTEL": "EIHOTEL",
}

BASE_COMPANY_NAMES: Dict[str, str] = {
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
    "MCX": "Multi Commodity Exchange of India Ltd.",
    "CHOICEIN": "Choice International Ltd.",
    "GVT&D": "GE Vernova T&D India Ltd.",
    "POWERINDIA": "Hitachi Energy India Ltd.",
    "NETWEB": "Netweb Technologies India Ltd.",
    "EMAMILTD": "Emami Ltd.",
    "NUVOCO": "Nuvoco Vistas Corporation Ltd.",
    "BLS": "BLS International Services Ltd.",
    "CENTRALBK": "Central Bank of India",
    "ENRIN": "Siemens Energy India Ltd.",
    "EIHOTEL": "EIH Ltd.",
    "HBLENGINE": "HBL Engineering Ltd.",
    "SWANCORP": "Swan Corp Ltd.",
    "PIRAMALFIN": "Piramal Finance Ltd.",
}

_NIFTY50_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "BHARTIARTL", "SBIN", "INFY", "ITC",
    "HINDUNILVR", "LT", "BAJFINANCE", "HCLTECH", "MARUTI", "SUNPHARMA", "ADANIENT",
    "TATAMOTORS", "KOTAKBANK", "TITAN", "ONGC", "NTPC", "AXISBANK", "POWERGRID",
    "COALINDIA", "TATASTEEL", "BAJAJFINSV", "M&M", "ADANIPORTS", "ULTRACEMCO",
    "ASIANPAINT", "GRASIM", "JSWSTEEL", "TECHM", "HINDALCO", "CIPLA", "DRREDDY",
    "NESTLEIND", "TATACONSUM", "WIPRO", "INDUSINDBK", "APOLLOHOSP", "EICHERMOT",
    "SBILIFE", "HDFCLIFE", "BAJAJ-AUTO", "TRENT", "BEL", "SHRIRAMFIN", "JIOFIN",
    "ZOMATO", "INDIGO",
]

_NIFTY_NEXT50_SYMBOLS = [
    "HAL", "VEDL", "DLF", "SIEMENS", "IOC", "BPCL", "GAIL", "PFC", "RECLTD", "IRFC",
    "CHOLAFIN", "TVSMOTOR", "MOTHERSON", "HEROMOTOCO", "BRITANNIA", "DIVISLAB",
    "PNB", "CANBK", "BANKBARODA", "HAVELLS", "PIDILITIND", "GODREJCP", "DABUR",
    "MARICO", "AMBUJACEM", "JINDALSTEL", "TORNTPHARM", "SHREECEM", "VBL",
    "ADANIGREEN", "ADANIPOWER", "ADANIENSOL", "ABB", "BAJAJHLDNG", "BOSCHLTD",
    "CGPOWER", "DMART", "ICICIGI", "ICICIPRULI", "LTIM", "LICI", "LODHA", "NAUKRI",
    "NHPC", "OFSS", "POLYCAB", "TATAPOWER", "TORNTPOWER", "UNITDSPR", "ZYDUSLIFE",
]

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def load_symbol_file(filename: str) -> List[str]:
    """Loads unique uppercase stock symbols from a text file in DATA_DIR."""
    filepath = os.path.join(DATA_DIR, filename)
    if not os.path.exists(filepath):
        return []
    symbols: List[str] = []
    seen: Set[str] = set()
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip().upper()
            if line and not line.startswith("#") and line not in seen:
                seen.add(line)
                symbols.append(line)
    return symbols


def canonical_symbol(symbol: str) -> str:
    """Returns canonical NSE symbol identifier (resolving .NS/.BO suffixes & SYMBOL_MAP aliases)."""
    sym = (symbol or "").strip().upper()
    if sym.endswith(".NS") or sym.endswith(".BO"):
        sym = sym.rsplit(".", 1)[0]
    return SYMBOL_MAP.get(sym, sym)


def normalize_index_param(index_param: str) -> str:
    """Normalizes UI/API universe names to internal keys ('nifty500', 'midcap', 'smallcap', etc.)."""
    val = (index_param or "nifty500").strip().lower()
    if val in ("midcap", "all_midcap", "all-midcap", "all mid-cap", "all mid-cap stocks"):
        return "midcap"
    if val in ("smallcap", "all_smallcap", "all-smallcap", "all small-cap", "all small-cap stocks"):
        return "smallcap"
    if val in ("nifty50", "nifty100", "nifty500"):
        return val
    return "nifty500"


# Preserved Nifty 500 / 100 / 50 constituent lists (never altered by Mid/Small-Cap enhancements)
UNIVERSE_NIFTY500: List[str] = load_symbol_file("nifty500.txt") or list(BASE_COMPANY_NAMES.keys())
_NIFTY500_RAW_SET: Set[str] = set(UNIVERSE_NIFTY500)
_NIFTY500_CANON_SET: Set[str] = {canonical_symbol(s) for s in UNIVERSE_NIFTY500} | _NIFTY500_RAW_SET

UNIVERSE_NIFTY50: List[str] = [s for s in _NIFTY50_SYMBOLS if s in _NIFTY500_RAW_SET] or UNIVERSE_NIFTY500[:50]
UNIVERSE_NIFTY100: List[str] = UNIVERSE_NIFTY50 + [
    s for s in _NIFTY_NEXT50_SYMBOLS if s in _NIFTY500_RAW_SET and s not in UNIVERSE_NIFTY50
]
if len(UNIVERSE_NIFTY100) < 100:
    _n100_set = set(UNIVERSE_NIFTY100)
    for _s in UNIVERSE_NIFTY500:
        if _s not in _n100_set:
            UNIVERSE_NIFTY100.append(_s)
            _n100_set.add(_s)
        if len(UNIVERSE_NIFTY100) >= 100:
            break

_SEED_MIDCAP_SYMBOLS: List[str] = load_symbol_file("niftymidcap.txt")
_SEED_SMALLCAP_SYMBOLS: List[str] = load_symbol_file("niftysmallcap.txt")

# ═══════════════════════════════════════════════════════════════════════════
# Shared In-Memory Metadata, Classification & Disk Cache State
# ═══════════════════════════════════════════════════════════════════════════
_meta_lock = threading.RLock()
_meta_refresh_lock = threading.Lock()
_meta_bg_active = False
_meta_last_updated_epoch: float = 0.0
_meta_last_attempt_epoch: float = 0.0
_meta_last_error: Optional[str] = None

# Keyed by canonical symbol:
#   {"symbol": str, "company": str, "market_cap_cr": float|None,
#    "yf_avg_vol": float|None, "sebi_rank": int|None, "cap_tier": str|None, "source": str}
_symbol_meta: Dict[str, Dict[str, Any]] = {}
_nse_master_symbols: List[str] = []

# Classified & deduplicated section lists (rebuilt whenever metadata changes)
_classified_midcap: List[str] = []
_classified_smallcap: List[str] = []
_midcap_canon_set: Set[str] = set()
_smallcap_canon_set: Set[str] = set()
_largecap_canon_set: Set[str] = set()
_all_tracked_symbols: List[str] = []


def _seed_initial_symbols() -> None:
    """Seeds symbol metadata with local files so lookups work prior to remote fetch."""
    with _meta_lock:
        for sym in UNIVERSE_NIFTY500 + _SEED_MIDCAP_SYMBOLS + _SEED_SMALLCAP_SYMBOLS:
            canon = canonical_symbol(sym)
            if canon not in _symbol_meta:
                _symbol_meta[canon] = {
                    "symbol": sym if sym in _NIFTY500_RAW_SET else canon,
                    "company": BASE_COMPANY_NAMES.get(sym) or BASE_COMPANY_NAMES.get(canon) or f"{canon} Ltd.",
                    "market_cap_cr": None,
                    "yf_avg_vol": None,
                    "yf_avg_vol_10d": None,
                    "sebi_rank": None,
                    "cap_tier": None,
                    "source": "seed",
                }
        rebuild_classifications()


def _passes_download_vol_prefilter(rec: Dict[str, Any]) -> bool:
    """
    Fast pre-filter avoiding 2-year OHLCV downloads for clearly illiquid micro-volume stocks
    whose Yahoo 3M (<25k) and 10D (<40k) volumes make 20D avg > 1,00,000 mathematically unreachable.
    Returns True whenever volume metadata is missing (tests / NSE-only fallback).
    """
    v3m = rec.get("yf_avg_vol")
    v10d = rec.get("yf_avg_vol_10d")
    if v3m is not None and float(v3m) < _PREFILTER_MIN_3M_VOL:
        if v10d is None or float(v10d) < _PREFILTER_MIN_10D_VOL:
            return False
    return True


def _vol_priority_key(rec: Dict[str, Any]) -> Tuple[int, float]:
    """Sort key putting >=1L liquid candidates & unknown test symbols before lower-volume ones."""
    v3m = rec.get("yf_avg_vol")
    v10d = rec.get("yf_avg_vol_10d")
    if v3m is None and v10d is None:
        return (0, 0.0)
    best = max(float(v3m or 0.0), float(v10d or 0.0))
    return (0 if best >= MIN_ELIGIBLE_AVG_DAILY_VOL else 1, -best)


def rebuild_classifications() -> None:
    """
    Ranks all known NSE symbols with valid market_cap_cr descending and partitions them
    by SEBI/AMFI rank rules, enforcing strict priority & canonical deduplication:
      1. Nifty 500  (exact UNIVERSE_NIFTY500)
      2. Mid-Cap    (SEBI rank 101–250, non-Nifty 500, MCap > ₹1,000 Cr)
      3. Small-Cap  (SEBI rank 251+, non-Nifty 500 & non-Mid-Cap, MCap > ₹1,000 Cr)
    Note: Full SEBI ranking runs across ALL known market-cap stocks first so ranks stay exact,
    then dead micro-volume stocks (<25k shares) are skipped before heavy OHLCV downloads.
    """
    global _classified_midcap, _classified_smallcap
    global _midcap_canon_set, _smallcap_canon_set, _largecap_canon_set, _all_tracked_symbols

    with _meta_lock:
        ranked_entries: List[Tuple[float, str]] = []
        for canon, rec in _symbol_meta.items():
            mcap = rec.get("market_cap_cr")
            if mcap is not None and mcap > 0:
                ranked_entries.append((float(mcap), canon))
            else:
                rec["sebi_rank"] = None
                rec["cap_tier"] = None

        ranked_entries.sort(key=lambda item: (-item[0], item[1]))

        largecap_canon: Set[str] = set()
        midcap_candidates: List[Tuple[float, str]] = []
        smallcap_candidates: List[Tuple[float, str]] = []

        for idx, (mcap_cr, canon) in enumerate(ranked_entries, start=1):
            rec = _symbol_meta[canon]
            rec["sebi_rank"] = idx
            if idx <= SEBI_LARGECAP_MAX_RANK:
                rec["cap_tier"] = "largecap"
                largecap_canon.add(canon)
            elif idx <= SEBI_MIDCAP_MAX_RANK:
                rec["cap_tier"] = "midcap"
                midcap_candidates.append((mcap_cr, canon))
            else:
                rec["cap_tier"] = "smallcap"
                smallcap_candidates.append((mcap_cr, canon))

        # Priority 1: Nifty 500 (exclusive ownership of all its symbols & canonical aliases)
        assigned_canon: Set[str] = set(_NIFTY500_CANON_SET)

        # Priority 2: All Mid-Cap Stocks (SEBI rank 101–250, MCap > ₹1,000 Cr, not in Nifty 500)
        midcap_ranked: List[Tuple[Tuple[int, float], str, str]] = []
        midcap_set: Set[str] = set()
        for mcap_cr, canon in midcap_candidates:
            rec = _symbol_meta[canon]
            if canon in assigned_canon or mcap_cr <= MIN_ELIGIBLE_MARKET_CAP_CR:
                continue
            disp_sym = rec.get("symbol") or canon
            if disp_sym in _NIFTY500_RAW_SET or canonical_symbol(disp_sym) in assigned_canon:
                continue
            assigned_canon.add(canon)
            if not _passes_download_vol_prefilter(rec):
                continue
            midcap_set.add(canon)
            midcap_ranked.append((_vol_priority_key(rec), disp_sym, canon))

        midcap_ranked.sort(key=lambda x: x[0])
        midcap_list = [x[1] for x in midcap_ranked]

        # Priority 3: All Small-Cap Stocks (SEBI rank 251+, MCap > ₹1,000 Cr, not in Nifty 500 or Mid-Cap)
        smallcap_ranked: List[Tuple[Tuple[int, float], str, str]] = []
        smallcap_set: Set[str] = set()
        for mcap_cr, canon in smallcap_candidates:
            rec = _symbol_meta[canon]
            if canon in assigned_canon or mcap_cr <= MIN_ELIGIBLE_MARKET_CAP_CR:
                continue
            disp_sym = rec.get("symbol") or canon
            if disp_sym in _NIFTY500_RAW_SET or canonical_symbol(disp_sym) in assigned_canon:
                continue
            assigned_canon.add(canon)
            if not _passes_download_vol_prefilter(rec):
                continue
            smallcap_set.add(canon)
            smallcap_ranked.append((_vol_priority_key(rec), disp_sym, canon))

        smallcap_ranked.sort(key=lambda x: x[0])
        smallcap_list = [x[1] for x in smallcap_ranked]

        _largecap_canon_set = largecap_canon
        _classified_midcap = midcap_list
        _classified_smallcap = smallcap_list
        _midcap_canon_set = midcap_set
        _smallcap_canon_set = smallcap_set

        # Combined tracked universe for candle caching: Nifty 500 + eligible Mid-Cap + eligible Small-Cap
        tracked: List[str] = []
        seen_tracked: Set[str] = set()
        for sym in UNIVERSE_NIFTY500 + midcap_list + smallcap_list:
            if sym not in seen_tracked:
                seen_tracked.add(sym)
                tracked.append(sym)
        _all_tracked_symbols = tracked


def load_metadata_cache() -> bool:
    """Loads persisted NSE metadata & market-cap cache from disk if available."""
    global _meta_last_updated_epoch
    target = None
    if os.path.exists(META_CACHE_GZ_FILE):
        target = META_CACHE_GZ_FILE
    elif os.path.exists(META_FALLBACK_GZ_FILE):
        target = META_FALLBACK_GZ_FILE

    if not target:
        return False

    try:
        with gzip.open(target, "rt", encoding="utf-8") as f:
            payload = json.load(f)
        records = payload.get("symbols", {})
        saved_epoch = float(payload.get("saved_at_epoch") or 0.0)
        master_list = payload.get("nse_master", [])
        with _meta_lock:
            for canon, rec in records.items():
                if not isinstance(rec, dict):
                    continue
                c_key = canonical_symbol(canon)
                _symbol_meta[c_key] = {
                    "symbol": str(rec.get("symbol") or c_key).upper(),
                    "company": str(rec.get("company") or f"{c_key} Ltd."),
                    "market_cap_cr": float(rec["market_cap_cr"]) if rec.get("market_cap_cr") is not None else None,
                    "yf_avg_vol": float(rec["yf_avg_vol"]) if rec.get("yf_avg_vol") is not None else None,
                    "yf_avg_vol_10d": float(rec["yf_avg_vol_10d"]) if rec.get("yf_avg_vol_10d") is not None else None,
                    "sebi_rank": int(rec["sebi_rank"]) if rec.get("sebi_rank") is not None else None,
                    "cap_tier": rec.get("cap_tier"),
                    "source": rec.get("source", "cache"),
                }
            if master_list:
                _nse_master_symbols[:] = [str(s).upper() for s in master_list if s]
            _meta_last_updated_epoch = saved_epoch
            rebuild_classifications()
        print(
            f"Loaded NSE metadata cache ({len(_symbol_meta)} symbols; "
            f"Mid-Cap={len(_classified_midcap)}, Small-Cap={len(_classified_smallcap)}) from {target}."
        )
        return True
    except Exception as exc:
        print(f"Warning: Could not load metadata cache ({exc})")
        return False


def save_metadata_cache() -> None:
    """Atomically saves universe metadata & market-cap cache to disk."""
    with _meta_lock:
        snapshot = {k: dict(v) for k, v in _symbol_meta.items()}
        master_snap = list(_nse_master_symbols)
        saved_epoch = _meta_last_updated_epoch or time.time()

    payload = {
        "schema_v": 1,
        "saved_at_epoch": saved_epoch,
        "nse_master": master_snap,
        "symbols": snapshot,
    }
    target_path = META_CACHE_GZ_FILE if os.path.isdir(PERSISTENT_DIR) else META_FALLBACK_GZ_FILE
    tmp_path = target_path + ".tmp"
    try:
        with gzip.open(tmp_path, "wt", compresslevel=1, encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        if os.path.exists(target_path):
            os.replace(tmp_path, target_path)
        else:
            os.rename(tmp_path, target_path)
    except Exception as exc:
        print(f"Warning: Could not save metadata cache ({exc})")
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        gc.collect()


def _new_nse_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": _BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/",
    })
    return s


def _fetch_nse_equity_list(session: requests.Session) -> Tuple[List[str], Dict[str, str]]:
    """
    Fetches all active regular NSE equity symbols & company names from official NSE EQUITY_L.csv,
    supplemented with NSE broad index endpoints if available.
    """
    discovered: List[str] = []
    seen: Set[str] = set()
    companies: Dict[str, str] = {}

    csv_urls = (
        "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
        "https://www.nseindia.com/content/equities/EQUITY_L.csv",
    )
    cookies_warmed = False

    for url in csv_urls:
        try:
            resp = session.get(url, timeout=12)
            if resp.status_code in (401, 403) and not cookies_warmed:
                session.get("https://www.nseindia.com", timeout=8)
                cookies_warmed = True
                resp = session.get(url, timeout=12)
            if resp.status_code == 200 and "SYMBOL" in resp.text[:300].upper():
                reader = csv.DictReader(io.StringIO(resp.text))
                for raw_row in reader:
                    row = {(k or "").strip().upper(): (v or "").strip() for k, v in raw_row.items()}
                    sym = row.get("SYMBOL", "").upper()
                    series = row.get("SERIES", "EQ").upper()
                    comp = row.get("NAME OF COMPANY", "")
                    if not sym or series not in ("EQ", "BE"):
                        continue
                    if sym not in seen:
                        seen.add(sym)
                        discovered.append(sym)
                    if comp and sym not in companies:
                        companies[sym] = comp
                if discovered:
                    break
        except Exception:
            continue

    # Supplemental NSE broad index discovery if CSV failed or missed latest constituent additions
    if len(discovered) < 400:
        try:
            if not cookies_warmed:
                session.get("https://www.nseindia.com", timeout=8)
                cookies_warmed = True
            for idx_name in ("NIFTY TOTAL MARKET", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250", "NIFTY MICROCAP 250"):
                r = session.get(
                    "https://www.nseindia.com/api/equity-stockIndices",
                    params={"index": idx_name},
                    timeout=10,
                )
                if r.status_code == 200:
                    data = r.json()
                    for item in data.get("data", []):
                        sym = str(item.get("symbol") or "").strip().upper()
                        if not sym or sym.startswith("NIFTY"):
                            continue
                        if sym not in seen:
                            seen.add(sym)
                            discovered.append(sym)
                        meta = item.get("meta") or {}
                        comp = str(meta.get("companyName") or "").strip()
                        if comp and sym not in companies:
                            companies[sym] = comp
        except Exception:
            pass

    return discovered, companies


def _init_yahoo_crumb_session() -> Tuple[Optional[requests.Session], Optional[str]]:
    """Initializes a pooled Yahoo Finance session with valid cookies and crumb token."""
    s = requests.Session()
    adapter = requests.adapters.HTTPAdapter(pool_connections=12, pool_maxsize=12, max_retries=1)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({
        "User-Agent": _BROWSER_UA,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
    })
    for seed_url in ("https://fc.yahoo.com", "https://finance.yahoo.com"):
        try:
            s.get(seed_url, allow_redirects=True, timeout=4)
            if s.cookies:
                break
        except Exception:
            continue

    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            r = s.get(f"https://{host}/v1/test/getcrumb", timeout=5)
            crumb = r.text.strip()
            if r.status_code == 200 and crumb and "<" not in crumb:
                return s, crumb
        except Exception:
            continue
    return None, None


def _fetch_yahoo_market_caps(
    symbols: List[str],
    batch_size: int = 100,
    max_workers: int = 5,
) -> Dict[str, Dict[str, Any]]:
    """
    Concurrently fetches marketCap (INR Crore), 3M/10D averageDailyVolume, and company names
    in batches of 100 using Yahoo Finance v7 quote endpoint with cookie+crumb auth and host failover.
    """
    results: Dict[str, Dict[str, Any]] = {}
    if not symbols:
        return results

    yf_session, crumb = _init_yahoo_crumb_session()
    if yf_session is None or not crumb:
        return results

    # Build unique .NS ticker list keyed by canonical symbol
    canon_list: List[str] = []
    seen_c: Set[str] = set()
    for sym in symbols:
        c = canonical_symbol(sym)
        if c and c not in seen_c:
            seen_c.add(c)
            canon_list.append(c)

    chunks = [canon_list[idx : idx + batch_size] for idx in range(0, len(canon_list), batch_size)]
    hosts = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
    crumb_lock = threading.Lock()
    state = {"session": yf_session, "crumb": crumb}

    def _fetch_chunk(batch_idx: int, chunk: List[str]) -> Dict[str, Dict[str, Any]]:
        chunk_out: Dict[str, Dict[str, Any]] = {}
        tickers = [f"{c}.NS" for c in chunk]
        payload = None

        for attempt in range(2):
            host = hosts[(batch_idx + attempt) % 2]
            with crumb_lock:
                cur_s = state["session"]
                cur_crumb = state["crumb"]
            try:
                resp = cur_s.get(
                    f"https://{host}/v7/finance/quote",
                    params={"symbols": ",".join(tickers), "crumb": cur_crumb},
                    timeout=8,
                )
                if resp.status_code == 200:
                    payload = resp.json()
                    break
                if resp.status_code in (401, 403):
                    with crumb_lock:
                        if state["crumb"] == cur_crumb:
                            new_s, new_crumb = _init_yahoo_crumb_session()
                            if new_s is not None and new_crumb:
                                state["session"] = new_s
                                state["crumb"] = new_crumb
                        continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(0.25 + random.uniform(0.05, 0.25))
                    continue
            except Exception:
                time.sleep(0.15)

        if not payload:
            return chunk_out

        for q in payload.get("quoteResponse", {}).get("result", []):
            raw_sym = str(q.get("symbol") or "").upper()
            if not raw_sym:
                continue
            canon = canonical_symbol(raw_sym)
            currency = str(q.get("currency") or "INR").upper()
            mcap_raw = q.get("marketCap")
            mcap_cr: Optional[float] = None
            if mcap_raw is not None and currency == "INR":
                try:
                    mcap_val = float(mcap_raw)
                    if mcap_val > 0:
                        mcap_cr = round(mcap_val / 1e7, 2)
                except (TypeError, ValueError):
                    mcap_cr = None

            def _to_pos_float(val) -> Optional[float]:
                if val is None:
                    return None
                try:
                    fv = float(val)
                    return fv if fv > 0 else None
                except (TypeError, ValueError):
                    return None

            v3m = _to_pos_float(q.get("averageDailyVolume3Month"))
            v10d = _to_pos_float(q.get("averageDailyVolume10Day"))
            yf_avg_vol = v3m if v3m is not None else v10d

            comp = str(q.get("longName") or q.get("shortName") or "").strip()
            chunk_out[canon] = {
                "market_cap_cr": mcap_cr,
                "yf_avg_vol": yf_avg_vol,
                "yf_avg_vol_10d": v10d,
                "company": comp,
            }
        return chunk_out

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futs = [executor.submit(_fetch_chunk, i, ch) for i, ch in enumerate(chunks)]
        for fut in as_completed(futs):
            try:
                results.update(fut.result())
            except Exception:
                pass

    return results


def _fetch_nse_quote_mcap_fallback(
    session: requests.Session,
    missing_symbols: List[str],
    max_requests: int = 24,
) -> Dict[str, float]:
    """
    Bounded concurrent fallback using NSE /api/quote-equity for high-priority non-Nifty-500
    symbols missing Yahoo marketCap, computing Market Cap (Cr) = lastPrice * issuedSize / 1e7.
    """
    out: Dict[str, float] = {}
    targets = [s for s in missing_symbols if s][:max_requests]
    if not targets:
        return out
    try:
        session.get("https://www.nseindia.com", timeout=5)
    except Exception:
        return out

    cookie_snap = session.cookies.get_dict()
    hdrs_snap = dict(session.headers)

    def _fetch_one(sym: str) -> Tuple[str, Optional[float]]:
        try:
            r = requests.get(
                "https://www.nseindia.com/api/quote-equity",
                params={"symbol": sym},
                headers=hdrs_snap,
                cookies=cookie_snap,
                timeout=4,
            )
            if r.status_code != 200:
                return sym, None
            data = r.json()
            issued = (data.get("securityInfo") or {}).get("issuedSize")
            price_info = data.get("priceInfo") or {}
            px = price_info.get("lastPrice") or price_info.get("previousClose")
            if issued and px:
                mcap_cr = round((float(issued) * float(px)) / 1e7, 2)
                if mcap_cr > 0:
                    return sym, mcap_cr
        except Exception:
            pass
        return sym, None

    with ThreadPoolExecutor(max_workers=4) as executor:
        for sym, mcap_cr in executor.map(_fetch_one, targets):
            if mcap_cr is not None:
                out[canonical_symbol(sym)] = mcap_cr
    return out


def refresh_universe_metadata(force: bool = False) -> bool:
    """
    Fetches NSE equity master + bulk Yahoo market capitalizations (with NSE quote fallback),
    recomputes SEBI rank classifications & section deduplication, and persists cache.
    Returns True if metadata was updated.
    """
    global _meta_last_updated_epoch, _meta_last_attempt_epoch, _meta_last_error

    if not _meta_refresh_lock.acquire(blocking=False):
        return False

    try:
        now_ts = time.time()
        if not force:
            if _meta_last_updated_epoch > 0 and (now_ts - _meta_last_updated_epoch) < META_REFRESH_TTL_SEC:
                return False
            if _meta_last_attempt_epoch > 0 and (now_ts - _meta_last_attempt_epoch) < META_RETRY_COOLDOWN_SEC:
                return False

        _meta_last_attempt_epoch = now_ts
        nse_sess = _new_nse_session()
        nse_syms, nse_companies = _fetch_nse_equity_list(nse_sess)

        # Merge full candidate symbol pool: Nifty 500 first (preserves canonical display names), then NSE master & seed files
        with _meta_lock:
            pool_raw = list(UNIVERSE_NIFTY500) + list(nse_syms) + list(_SEED_MIDCAP_SYMBOLS) + list(_SEED_SMALLCAP_SYMBOLS)
            for k, rec in _symbol_meta.items():
                pool_raw.append(rec.get("symbol") or k)

        dedup_pool: List[str] = []
        seen_c: Set[str] = set()
        for s in pool_raw:
            c = canonical_symbol(s)
            if c and c not in seen_c:
                seen_c.add(c)
                dedup_pool.append(s if s in _NIFTY500_RAW_SET else c)

        yf_quotes = _fetch_yahoo_market_caps(dedup_pool)
        if not yf_quotes and not nse_syms:
            _meta_last_error = "Remote market-cap and NSE equity list fetch unavailable."
            return False

        # Fallback only for non-Nifty-500 priority seed symbols missing Yahoo marketCap (when Yahoo worked partially)
        missing_priority = [
            s for s in (_SEED_MIDCAP_SYMBOLS + _SEED_SMALLCAP_SYMBOLS)
            if canonical_symbol(s) not in _NIFTY500_CANON_SET
            and (canonical_symbol(s) not in yf_quotes or yf_quotes[canonical_symbol(s)].get("market_cap_cr") is None)
        ] if yf_quotes else []
        nse_mcap_fallback = _fetch_nse_quote_mcap_fallback(nse_sess, missing_priority) if missing_priority else {}

        with _meta_lock:
            if nse_syms:
                _nse_master_symbols[:] = nse_syms

            for s in dedup_pool:
                canon = canonical_symbol(s)
                existing = _symbol_meta.get(canon, {})
                yf_rec = yf_quotes.get(canon, {})
                comp = (
                    BASE_COMPANY_NAMES.get(s)
                    or BASE_COMPANY_NAMES.get(canon)
                    or nse_companies.get(s)
                    or nse_companies.get(canon)
                    or yf_rec.get("company")
                    or existing.get("company")
                    or f"{canon} Ltd."
                )
                mcap_cr = yf_rec.get("market_cap_cr")
                if mcap_cr is None:
                    mcap_cr = nse_mcap_fallback.get(canon)
                if mcap_cr is None:
                    mcap_cr = existing.get("market_cap_cr")

                yf_avg_vol = yf_rec.get("yf_avg_vol")
                if yf_avg_vol is None:
                    yf_avg_vol = existing.get("yf_avg_vol")
                yf_avg_vol_10d = yf_rec.get("yf_avg_vol_10d")
                if yf_avg_vol_10d is None:
                    yf_avg_vol_10d = existing.get("yf_avg_vol_10d")

                disp_sym = s if s in _NIFTY500_RAW_SET else (canon if canon in nse_companies else existing.get("symbol") or s)
                _symbol_meta[canon] = {
                    "symbol": disp_sym,
                    "company": comp,
                    "market_cap_cr": mcap_cr,
                    "yf_avg_vol": yf_avg_vol,
                    "yf_avg_vol_10d": yf_avg_vol_10d,
                    "sebi_rank": existing.get("sebi_rank"),
                    "cap_tier": existing.get("cap_tier"),
                    "source": "yahoo+nse" if yf_rec.get("market_cap_cr") is not None else (
                        "nse_quote" if canon in nse_mcap_fallback else existing.get("source", "seed")
                    ),
                }

            if yf_quotes or nse_mcap_fallback:
                _meta_last_updated_epoch = time.time()
                _meta_last_error = None
            else:
                _meta_last_error = "Market-cap quotes unavailable from Yahoo Finance."
            rebuild_classifications()

        if yf_quotes or nse_mcap_fallback:
            save_metadata_cache()
        print(
            f"NSE metadata refreshed ({len(_symbol_meta)} symbols; "
            f"Mid-Cap={len(_classified_midcap)}, Small-Cap={len(_classified_smallcap)})."
        )
        return bool(yf_quotes or nse_mcap_fallback)
    except Exception as exc:
        _meta_last_error = str(exc)
        print(f"Warning: Metadata refresh error: {exc}")
        return False
    finally:
        _meta_refresh_lock.release()


def ensure_metadata_warm(blocking: bool = False, on_complete: Optional[Any] = None) -> None:
    """Ensures NSE universe & market-cap metadata are populated (non-blocking by default)."""
    global _meta_bg_active
    now_ts = time.time()
    is_stale = (
        _meta_last_updated_epoch <= 0
        or (now_ts - _meta_last_updated_epoch) >= META_REFRESH_TTL_SEC
        or (len(_classified_midcap) == 0 and len(_classified_smallcap) == 0)
    )
    if not is_stale:
        return
    if _meta_last_attempt_epoch > 0 and (now_ts - _meta_last_attempt_epoch) < META_RETRY_COOLDOWN_SEC:
        return

    if blocking:
        updated = refresh_universe_metadata(force=False)
        if updated and on_complete:
            on_complete()
        return

    with _meta_lock:
        if _meta_bg_active:
            return
        _meta_bg_active = True

    def _worker():
        global _meta_bg_active
        updated = False
        try:
            updated = refresh_universe_metadata(force=False)
        finally:
            with _meta_lock:
                _meta_bg_active = False
        if updated and on_complete:
            on_complete()

    threading.Thread(target=_worker, daemon=True).start()


def get_universe(index_param: str) -> List[str]:
    """Returns the active symbol list for the requested scanner section/index."""
    norm = normalize_index_param(index_param)
    with _meta_lock:
        if norm == "nifty50":
            return list(UNIVERSE_NIFTY50)
        if norm == "nifty100":
            return list(UNIVERSE_NIFTY100)
        if norm == "midcap":
            return list(_classified_midcap)
        if norm == "smallcap":
            return list(_classified_smallcap)
        return list(UNIVERSE_NIFTY500)


def get_all_tracked_symbols() -> List[str]:
    """Returns deduplicated union of Nifty 500 + eligible Mid-Cap + eligible Small-Cap symbols."""
    with _meta_lock:
        return list(_all_tracked_symbols)


def get_symbol_section(symbol: str) -> str:
    """Returns canonical priority section ('nifty500', 'midcap', 'smallcap', or 'other')."""
    sym_u = (symbol or "").strip().upper()
    canon = canonical_symbol(sym_u)
    if sym_u in _NIFTY500_RAW_SET or canon in _NIFTY500_CANON_SET:
        return "nifty500"
    with _meta_lock:
        if canon in _midcap_canon_set:
            return "midcap"
        if canon in _smallcap_canon_set:
            return "smallcap"
    return "other"


def get_download_priority_key(symbol: str) -> Tuple[int, float]:
    """
    Orders background candle downloads so small high-impact universes complete first:
      0: Mid-Cap (smallest set, finishes in seconds)
      1: Nifty 500
      2: Small-Cap with >=1L avg volume (or unknown)
      3: Lower-volume Small-Cap candidates
    """
    canon = canonical_symbol(symbol)
    sec = get_symbol_section(symbol)
    if sec == "midcap":
        return (0, 0.0)
    if sec == "nifty500":
        return (1, 0.0)
    with _meta_lock:
        rec = _symbol_meta.get(canon) or {}
        v_tier, neg_v = _vol_priority_key(rec)
    return (2 + v_tier, neg_v)


def get_company_name(symbol: str) -> str:
    """Resolves human-readable company name from base map or cached NSE/Yahoo metadata."""
    sym = (symbol or "").strip().upper()
    if sym in BASE_COMPANY_NAMES:
        return BASE_COMPANY_NAMES[sym]
    canon = canonical_symbol(sym)
    if canon in BASE_COMPANY_NAMES:
        return BASE_COMPANY_NAMES[canon]
    with _meta_lock:
        rec = _symbol_meta.get(canon)
        if rec and rec.get("company"):
            return rec["company"]
    return f"{sym} Ltd."


def get_symbol_metadata(symbol: str) -> Dict[str, Any]:
    """Returns metadata dict (market_cap_cr, sebi_rank, cap_tier, company, yf_avg_vol) for a symbol."""
    canon = canonical_symbol(symbol)
    with _meta_lock:
        rec = _symbol_meta.get(canon)
        return dict(rec) if rec else {}


def get_market_cap_cr(symbol: str) -> Optional[float]:
    """Returns cached Market Capitalization in INR Crore for a symbol, or None if unavailable."""
    canon = canonical_symbol(symbol)
    with _meta_lock:
        rec = _symbol_meta.get(canon)
        if not rec:
            return None
        val = rec.get("market_cap_cr")
        return float(val) if val is not None else None


def passes_section_eligibility(
    symbol: str,
    index_param: str,
    daily_candles: Optional[list],
    seen_canon: Optional[Set[str]] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Enforces section priority, canonical-symbol deduplication, Market Cap > ₹1,000 Cr,
    and 20-day Average Daily Volume > 1,00,000 shares for Mid-Cap and Small-Cap sections.

    Nifty 500 ('nifty500', 'nifty100', 'nifty50') is preserved completely unchanged.
    """
    norm = normalize_index_param(index_param)
    sym_upper = (symbol or "").strip().upper()
    canon = canonical_symbol(sym_upper)

    if norm not in ("midcap", "smallcap"):
        if seen_canon is not None:
            if canon in seen_canon:
                return False, "Duplicate symbol."
            seen_canon.add(canon)
        return True, None

    # 1. Strict Priority Deduplication: Nifty 500 > Mid-Cap > Small-Cap
    if sym_upper in _NIFTY500_RAW_SET or canon in _NIFTY500_CANON_SET:
        return False, "Excluded: belongs to Nifty 500 (Priority 1)."

    with _meta_lock:
        if norm == "smallcap" and canon in _midcap_canon_set:
            return False, "Excluded: belongs to Mid-Cap (Priority 2)."
        rec = _symbol_meta.get(canon) or {}
        cap_tier = rec.get("cap_tier")
        mcap_cr = rec.get("market_cap_cr")

    if seen_canon is not None and canon in seen_canon:
        return False, "Excluded: duplicate canonical NSE symbol."

    if cap_tier != norm:
        return False, f"Excluded: SEBI classification '{cap_tier}' != '{norm}'."

    # 2. Strict Market Capitalization > ₹1,000 Crore
    if mcap_cr is None or float(mcap_cr) <= MIN_ELIGIBLE_MARKET_CAP_CR:
        return False, f"Excluded: Market Cap {mcap_cr} Cr <= ₹{MIN_ELIGIBLE_MARKET_CAP_CR:.0f} Cr minimum."

    # 3. Strict 20-day Average Daily Trading Volume > 1,00,000 shares
    avg_vol = compute_avg_daily_volume(daily_candles)
    if avg_vol <= MIN_ELIGIBLE_AVG_DAILY_VOL:
        return False, f"Excluded: Avg Daily Volume {avg_vol:.0f} <= {MIN_ELIGIBLE_AVG_DAILY_VOL:,} shares."

    if seen_canon is not None:
        seen_canon.add(canon)
    return True, None


def get_metadata_summary() -> Dict[str, Any]:
    """Returns diagnostic counts for /api/universe and /api/cache-status."""
    with _meta_lock:
        mcap_known = sum(1 for rec in _symbol_meta.values() if rec.get("market_cap_cr") is not None)
        total_known = len(_symbol_meta)
        return {
            "nifty500_count": len(UNIVERSE_NIFTY500),
            "midcap_count": len(_classified_midcap),
            "smallcap_count": len(_classified_smallcap),
            "total_nse_symbols": total_known,
            "mcap_known_count": mcap_known,
            "mcap_missing_count": total_known - mcap_known,
            "meta_ready": mcap_known > 0,
            "meta_bg_active": _meta_bg_active,
            "meta_last_error": _meta_last_error,
        }


def set_symbol_metadata_for_test(records: Dict[str, Dict[str, Any]], replace: bool = True) -> None:
    """Test helper to deterministically populate symbol market-cap metadata and rebuild ranks."""
    global _meta_last_updated_epoch
    with _meta_lock:
        if replace:
            _symbol_meta.clear()
        for sym, rec in records.items():
            sym_u = str(sym).strip().upper()
            canon = canonical_symbol(sym_u)
            mcap = rec.get("market_cap_cr")
            _symbol_meta[canon] = {
                "symbol": str(rec.get("symbol") or sym_u).upper(),
                "company": str(rec.get("company") or BASE_COMPANY_NAMES.get(canon) or f"{sym_u} Ltd."),
                "market_cap_cr": float(mcap) if mcap is not None else None,
                "yf_avg_vol": float(rec["yf_avg_vol"]) if rec.get("yf_avg_vol") is not None else None,
                "yf_avg_vol_10d": float(rec["yf_avg_vol_10d"]) if rec.get("yf_avg_vol_10d") is not None else None,
                "sebi_rank": None,
                "cap_tier": None,
                "source": "test",
            }
        _meta_last_updated_epoch = time.time()
        rebuild_classifications()


# Initialize from seed files + persisted disk cache on import
_seed_initial_symbols()
load_metadata_cache()
