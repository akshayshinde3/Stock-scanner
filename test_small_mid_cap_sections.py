"""
test_small_mid_cap_sections.py — Verification Tests for All Mid-Cap & All Small-Cap Sections
============================================================================================
Verifies:
  1. Eligible Mid-Cap & Small-Cap inclusion outside Nifty 500
  2. Strict Market Capitalization > ₹1,000 Crore boundary
  3. Strict 20D Average Daily Trading Volume > 1,00,000 shares boundary
  4. Priority & Canonical NSE Symbol Deduplication (Nifty 500 > Mid-Cap > Small-Cap)
  5. Preservation of Nifty 500 results & existing trading strategy calculations
  6. Dashboard UI & Flask API endpoints
"""

import datetime as dt
import os

os.environ.setdefault("SITE_PASSWORD", "test_password_123")
os.environ.setdefault("APP_SECRET_KEY", "test_secret_key_123")

import pytest

import app as backend_app
import strategies
import universe_manager
from patterns.geometry import compute_avg_daily_volume, resample_to_weekly


def _build_weekday_dates(count: int, start: dt.date = dt.date(2025, 1, 1)) -> list:
    dates = []
    cur = start
    while len(dates) < count:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    return dates


def _build_44ma_qualifying_candles(avg_daily_vol: int, num_bars: int = 80) -> tuple:
    """Builds daily & weekly candle series that strictly pass 44 MA & ₹2Cr+ liquidity rules."""
    dates = _build_weekday_dates(num_bars)
    daily = []
    for i in range(num_bars - 1):
        px = 250.0 + i * 0.50
        daily.append([dates[i], round(px, 2), round(px + 1.2, 2), round(px - 0.8, 2), round(px + 0.3, 2), avg_daily_vol])

    closes = [c[4] for c in daily]
    highs = [c[2] for c in daily]
    raw_ma_c = sum(closes[-43:] + [closes[-1] + 0.4]) / 44.0
    raw_ma_h = sum(highs[-43:] + [highs[-1] + 1.2]) / 44.0

    last_open = round(raw_ma_c + 0.3, 2)
    last_low = round(min(raw_ma_h - 0.3, raw_ma_c - 0.1), 2)
    last_close = round(raw_ma_c + 0.9, 2)
    last_high = round(last_close + 0.6, 2)
    daily.append([dates[-1], last_open, last_high, last_low, last_close, avg_daily_vol])
    weekly = resample_to_weekly(daily)
    return daily, weekly


@pytest.fixture
def isolated_scanner_env(monkeypatch):
    """Isolates universe metadata, candle cache, and scan caches cleanly without network or disk side effects."""
    orig_meta = {k: dict(v) for k, v in universe_manager._symbol_meta.items()}
    orig_daily = dict(backend_app._daily_cache)
    orig_weekly = dict(backend_app._weekly_cache)

    monkeypatch.setattr(backend_app, "ensure_universe_cached", lambda *args, **kwargs: None)
    monkeypatch.setattr(universe_manager, "ensure_metadata_warm", lambda *args, **kwargs: None)
    monkeypatch.setattr(universe_manager, "save_metadata_cache", lambda: None)
    monkeypatch.setattr(backend_app, "save_disk_cache", lambda: None)

    backend_app.clear_scan_caches()
    with backend_app._cache_lock:
        backend_app._daily_cache.clear()
        backend_app._weekly_cache.clear()

    yield

    backend_app.clear_scan_caches()
    with backend_app._cache_lock:
        backend_app._daily_cache.clear()
        backend_app._daily_cache.update(orig_daily)
        backend_app._weekly_cache.clear()
        backend_app._weekly_cache.update(orig_weekly)
    universe_manager.set_symbol_metadata_for_test(orig_meta, replace=True)
    backend_app._sync_universe_globals()


def _build_realistic_ranked_metadata():
    """
    Constructs clean SEBI ranks where ranks 101..250 sit >= ₹20,000 Cr (plus a separate test
    for strict ₹1,000 Cr boundary inside Small-Cap & Mid-Cap).
    """
    records = {}
    n500 = list(universe_manager.UNIVERSE_NIFTY500)

    # Ranks 1..99: Nifty 500 Large-Cap, Rank 50: NON500_LARGECAP
    for i in range(99):
        sym = n500[i]
        mcap = 300_000.0 - i * 1_500.0
        if i == 49:
            records["NON500_LARGECAP"] = {"market_cap_cr": mcap + 500.0, "company": "Non-500 LargeCap Ltd."}
        records[sym] = {"market_cap_cr": mcap, "company": universe_manager.get_company_name(sym)}

    # Ranks 101..247: 147 Nifty 500 stocks including MRPL and SUVENPHAR
    mid_n500_pool = [s for s in n500[99:] if s not in ("MRPL", "SUVENPHAR")]
    n500_mids = ["MRPL", "SUVENPHAR"] + mid_n500_pool[:145]  # 147 symbols -> ranks 101..247
    for idx, sym in enumerate(n500_mids):
        records[sym] = {"market_cap_cr": 90_000.0 - idx * 400.0, "company": universe_manager.get_company_name(sym)}

    # Ranks 248..250: 3 non-Nifty-500 SEBI Mid-Caps
    records["MID_PASS"] = {"market_cap_cr": 25_000.0, "company": "Mid Pass Ltd."}
    records["MID_VOL_EXACT"] = {"market_cap_cr": 24_000.0, "company": "Mid Exact Vol Ltd."}
    records["MID_VOL_PASS"] = {"market_cap_cr": 23_000.0, "company": "Mid Vol Pass Ltd."}

    # Ranks 251+: remaining Nifty 500 + non-Nifty-500 Small-Caps
    used = set(records.keys())
    rem_n500 = [s for s in n500 if s not in used]
    cursor = 19_000.0
    for sym in rem_n500:
        # Include one Nifty 500 symbol below ₹1,000 Cr to verify Nifty 500 is NOT filtered by new rules
        if sym == rem_n500[-1]:
            records[sym] = {"market_cap_cr": 500.0, "company": universe_manager.get_company_name(sym)}
        else:
            records[sym] = {"market_cap_cr": cursor, "company": universe_manager.get_company_name(sym)}
            cursor = max(1_100.0, cursor - 40.0)

    records["SMALL_PASS"] = {"market_cap_cr": 3_500.0, "company": "Small Pass Ltd."}
    records["SMALL_VOL_EXACT"] = {"market_cap_cr": 3_200.0, "company": "Small Exact Vol Ltd."}
    records["SMALL_VOL_PASS"] = {"market_cap_cr": 3_100.0, "company": "Small Vol Pass Ltd."}
    records["SMALL_MCAP_PASS"] = {"market_cap_cr": 1_000.01, "company": "Small Mcap Pass Ltd."}
    records["SMALL_MCAP_BOUNDARY"] = {"market_cap_cr": 1_000.00, "company": "Small Mcap Boundary Ltd."}
    records["SMALL_MCAP_LOW"] = {"market_cap_cr": 750.00, "company": "Small Mcap Low Ltd."}
    records["SMALL_NO_MCAP"] = {"market_cap_cr": None, "company": "Small Missing Mcap Ltd."}
    return records


def test_compute_avg_daily_volume_helper():
    dates = _build_weekday_dates(25)
    candles = [[d, 100.0, 102.0, 99.0, 101.0, 125_000] for d in dates]
    assert compute_avg_daily_volume(candles) == pytest.approx(125_000.0)
    assert compute_avg_daily_volume([]) == 0.0


def test_sebi_classification_eligibility_and_dedup_priority(isolated_scanner_env):
    records = _build_realistic_ranked_metadata()
    universe_manager.set_symbol_metadata_for_test(records, replace=True)
    backend_app._sync_universe_globals()

    mid_u = backend_app.get_universe("midcap")
    small_u = backend_app.get_universe("smallcap")
    n500_u = backend_app.get_universe("nifty500")

    # 1. Nifty 500 priority: MRPL, SUVENPHAR, and canonical alias COHANCE never enter Mid-Cap or Small-Cap
    assert "MRPL" in n500_u
    assert "MRPL" not in mid_u and "MRPL" not in small_u
    assert "SUVENPHAR" in n500_u
    assert "COHANCE" not in mid_u and "COHANCE" not in small_u
    elig_cohance_mid, _ = universe_manager.passes_section_eligibility("COHANCE", "midcap", _build_44ma_qualifying_candles(250_000)[0])
    elig_cohance_small, _ = universe_manager.passes_section_eligibility("COHANCE", "smallcap", _build_44ma_qualifying_candles(250_000)[0])
    assert elig_cohance_mid is False and elig_cohance_small is False

    # 2. Large-Cap rank 1..100 never enters Mid-Cap or Small-Cap
    assert "NON500_LARGECAP" not in mid_u and "NON500_LARGECAP" not in small_u

    # 3. Mid-Cap includes rank 101..250 non-Nifty-500 with MCap > 1000 Cr
    assert set(mid_u) == {"MID_PASS", "MID_VOL_EXACT", "MID_VOL_PASS"}

    # 4. Small-Cap includes rank 251+ non-Nifty-500 with MCap strictly > 1000.0 Cr
    assert "SMALL_PASS" in small_u
    assert "SMALL_MCAP_PASS" in small_u
    assert "SMALL_MCAP_BOUNDARY" not in small_u  # == 1000.00 Cr excluded
    assert "SMALL_MCAP_LOW" not in small_u       # < 1000.00 Cr excluded
    assert "SMALL_NO_MCAP" not in small_u        # None excluded
    assert set(mid_u).isdisjoint(set(small_u))

    # 5. Populate candles & run 44 MA scan across all 3 sections
    n500_sample_sym = n500_u[-1]  # has MCap 500 Cr in fixture, but Nifty 500 must still include it!
    candle_vols = {
        "MRPL": 300_000,
        n500_sample_sym: 250_000,  # CMP ~140 * 250k = ₹3.5 Cr turnover (>= ₹2 Cr), vol >= 1L
        "MID_PASS": 250_000,
        "MID_VOL_EXACT": 100_000,  # strictly > 1,00,000 -> MUST be excluded!
        "MID_VOL_PASS": 100_001,   # strictly > 1,00,000 -> MUST pass!
        "SMALL_PASS": 250_000,
        "SMALL_VOL_EXACT": 100_000,
        "SMALL_VOL_PASS": 100_001,
        "SMALL_MCAP_PASS": 250_000,
        "SMALL_MCAP_BOUNDARY": 250_000,
    }
    with backend_app._cache_lock:
        for sym, vol in candle_vols.items():
            d_c, w_c = _build_44ma_qualifying_candles(vol)
            backend_app._daily_cache[sym] = d_c
            backend_app._weekly_cache[sym] = w_c

    res_n500 = backend_app.run_scan_44ma("nifty500", force_refresh=False, bypass_scan_cache=True)
    res_mid = backend_app.run_scan_44ma("midcap", force_refresh=False, bypass_scan_cache=True)
    res_small = backend_app.run_scan_44ma("smallcap", force_refresh=False, bypass_scan_cache=True)

    def _extract_syms(res):
        out = []
        for bucket in ("both", "daily", "weekly"):
            for item in res["results"][bucket]:
                out.append(item["symbol"])
        return out

    syms_n500 = set(_extract_syms(res_n500))
    syms_mid = set(_extract_syms(res_mid))
    syms_small = set(_extract_syms(res_small))

    # Nifty 500 results preserved (includes MRPL and low-mcap Nifty 500 symbol untouched)
    assert "MRPL" in syms_n500
    assert n500_sample_sym in syms_n500

    # Mid-Cap strict > 1,00,000 shares check & no Nifty 500 leak
    assert syms_mid == {"MID_PASS", "MID_VOL_PASS"}
    assert "MID_VOL_EXACT" not in syms_mid
    assert "MRPL" not in syms_mid

    # Small-Cap strict > 1,000 Cr & > 1,00,000 shares check & no Nifty 500 / Mid-Cap leak
    assert syms_small == {"SMALL_PASS", "SMALL_VOL_PASS", "SMALL_MCAP_PASS"}
    assert "SMALL_VOL_EXACT" not in syms_small
    assert "SMALL_MCAP_BOUNDARY" not in syms_small
    assert "MRPL" not in syms_small

    # Zero duplicate NSE symbols across all three sections
    assert syms_n500.isdisjoint(syms_mid)
    assert syms_n500.isdisjoint(syms_small)
    assert syms_mid.isdisjoint(syms_small)

    # Check emitted market_cap_cr and avg_daily_volume fields & verify 44 MA math preservation
    for item in res_mid["results"]["both"] + res_mid["results"]["daily"] + res_mid["results"]["weekly"]:
        assert item["market_cap_cr"] > 1000.0
        assert item["avg_daily_volume"] > 100_000
        d_c, w_c = backend_app.get_cached_candles(item["symbol"], fetch_if_missing=False)
        direct = strategies.evaluate_44ma_stock(item["symbol"], item["company"], d_c, w_c)
        assert item["cmp"] == direct["cmp"]
        assert item["ma44"] == direct["ma44"]
        assert item["distance_pct"] == direct["distance_pct"]
        assert item["status"] == direct["status"]


def test_midcap_strict_1000_cr_boundary(isolated_scanner_env):
    """Verifies a Mid-Cap ranked stock at exactly ₹1,000.00 Cr is rejected while ₹1,000.01 Cr passes."""
    n500 = list(universe_manager.UNIVERSE_NIFTY500)
    records = {n500[i]: {"market_cap_cr": 50_000.0 - i * 100.0} for i in range(245)}
    records["MID_EXACT_1000"] = {"market_cap_cr": 1000.00}
    records["MID_ABOVE_1000"] = {"market_cap_cr": 1000.01}

    universe_manager.set_symbol_metadata_for_test(records, replace=True)
    mid_u = backend_app.get_universe("midcap")
    assert "MID_ABOVE_1000" in mid_u
    assert "MID_EXACT_1000" not in mid_u


def test_flask_routes_and_dashboard_ui(isolated_scanner_env):
    records = _build_realistic_ranked_metadata()
    universe_manager.set_symbol_metadata_for_test(records, replace=True)
    backend_app._sync_universe_globals()

    with backend_app._cache_lock:
        for sym in ("MRPL", "MID_PASS", "SMALL_PASS"):
            d_c, w_c = _build_44ma_qualifying_candles(250_000)
            backend_app._daily_cache[sym] = d_c
            backend_app._weekly_cache[sym] = w_c

    client = backend_app.app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True

    # Dashboard HTML contains new sections & columns and removes old dropdown options
    dash = client.get("/")
    assert dash.status_code == 200
    html = dash.get_data(as_text=True)
    assert "All Mid-Cap Stocks" in html
    assert "All Small-Cap Stocks" in html
    assert '<option value="nifty50">' not in html
    assert '<option value="nifty100">' not in html
    assert '<option value="midcap">Midcap</option>' not in html
    assert '<option value="smallcap">Smallcap</option>' not in html
    assert "market_cap_cr" in html
    assert "avg_daily_volume" in html

    # Bootstrap & Universe API checks across all 3 sections
    u_resp = client.get("/api/universe").get_json()
    assert u_resp["nifty500_count"] == len(universe_manager.UNIVERSE_NIFTY500)
    assert u_resp["midcap_count"] == 3
    assert u_resp["smallcap_count"] >= 3

    for idx_name in ("nifty500", "midcap", "smallcap"):
        boot = client.get(f"/api/bootstrap?index={idx_name}&scope=all")
        assert boot.status_code == 200
        data = boot.get_json()
        assert data["index"] == idx_name
        assert "daily" in data and "weekly" in data and "ma44" in data


def test_pattern_scanner_dedup_and_eligibility(isolated_scanner_env, monkeypatch):
    """Verifies pattern scanners enforce priority deduplication and > ₹1,000 Cr & > 1,00,000 avg vol."""
    records = _build_realistic_ranked_metadata()
    universe_manager.set_symbol_metadata_for_test(records, replace=True)
    backend_app._sync_universe_globals()

    candle_vols = {
        "MRPL": 250_000,
        "MID_PASS": 250_000,
        "MID_VOL_EXACT": 100_000,
        "SMALL_PASS": 250_000,
        "SMALL_VOL_EXACT": 100_000,
        "SMALL_MCAP_BOUNDARY": 250_000,
    }
    with backend_app._cache_lock:
        for sym, vol in candle_vols.items():
            d_c, w_c = _build_44ma_qualifying_candles(vol)
            backend_app._daily_cache[sym] = d_c
            backend_app._weekly_cache[sym] = w_c

    def _mock_symm(symbol, company, candles, timeframe="daily", skip_liquidity=False):
        return {
            "symbol": symbol,
            "company": company,
            "pattern": "Symmetrical Triangle",
            "status": "Confirmed Breakout",
            "cmp": float(candles[-1][4]),
            "resistance_level": float(candles[-1][4]) - 1.0,
            "distance_pct": 0.5,
            "abs_distance": 0.5,
            "confidence": 90,
            "vol_ratio": 1.6,
            "pattern_bars": 40,
            "touches": 5,
            "sparkline": [float(c[4]) for c in candles[-12:]],
        }

    monkeypatch.setattr(strategies, "detect_symmetrical_triangle", _mock_symm)
    monkeypatch.setattr(strategies, "detect_ascending_triangle", lambda *a, **kw: None)
    monkeypatch.setattr(strategies, "detect_falling_wedge", lambda *a, **kw: None)
    monkeypatch.setattr(strategies, "detect_downward_channel", lambda *a, **kw: None)
    monkeypatch.setattr(strategies, "detect_pole_and_flag", lambda *a, **kw: None)

    n500_res = backend_app.run_scan_triangles("nifty500", tf="daily")
    mid_res = backend_app.run_scan_triangles("midcap", tf="daily")
    small_res = backend_app.run_scan_triangles("smallcap", tf="daily")

    n500_syms = {x["symbol"] for x in n500_res["symmetrical"]}
    mid_syms = {x["symbol"] for x in mid_res["symmetrical"]}
    small_syms = {x["symbol"] for x in small_res["symmetrical"]}

    assert "MRPL" in n500_syms
    assert mid_syms == {"MID_PASS"}
    assert small_syms == {"SMALL_PASS"}
    assert n500_syms.isdisjoint(mid_syms)
    assert n500_syms.isdisjoint(small_syms)
    assert mid_syms.isdisjoint(small_syms)
    assert mid_res["symmetrical"][0]["market_cap_cr"] == 25_000.0
    assert mid_res["symmetrical"][0]["avg_daily_volume"] == 250_000


def test_loading_optimizations_prefilter_priority_and_section_status(isolated_scanner_env):
    """Verifies dead micro-volume prefilter, download priority order, and section-scoped cache telemetry."""
    records = _build_realistic_ranked_metadata()
    # Add high-volume Small-Cap, borderline Small-Cap, and mathematically dead <25k volume Small-Cap
    records["SMALL_LIQUID_FIRST"] = {"market_cap_cr": 4_000.0, "yf_avg_vol": 450_000.0, "yf_avg_vol_10d": 500_000.0}
    records["SMALL_BORDERLINE"] = {"market_cap_cr": 4_100.0, "yf_avg_vol": 35_000.0, "yf_avg_vol_10d": 35_000.0}
    records["SMALL_MICRO_VOL"] = {"market_cap_cr": 4_200.0, "yf_avg_vol": 12_000.0, "yf_avg_vol_10d": 15_000.0}

    universe_manager.set_symbol_metadata_for_test(records, replace=True)
    backend_app._sync_universe_globals()

    small_u = backend_app.get_universe("smallcap")
    assert "SMALL_LIQUID_FIRST" in small_u
    assert "SMALL_BORDERLINE" in small_u
    # Dead micro-volume (<25k 3M and <40k 10D) is pre-filtered before heavy OHLCV download
    assert "SMALL_MICRO_VOL" not in small_u
    # High-volume candidate is ordered strictly before borderline candidate
    assert small_u.index("SMALL_LIQUID_FIRST") < small_u.index("SMALL_BORDERLINE")

    # Download priority puts Mid-Cap (0) before Nifty 500 (1) and High-Vol Small-Cap (2) before Borderline Small-Cap (3)
    assert universe_manager.get_download_priority_key("MID_PASS")[0] == 0
    assert universe_manager.get_download_priority_key("MRPL")[0] == 1
    assert universe_manager.get_download_priority_key("SMALL_LIQUID_FIRST") < universe_manager.get_download_priority_key("SMALL_BORDERLINE")

    # Section-aware readiness: Mid-Cap stays ready=True & bg_active=False once Mid-Cap is cached even if global _bg_fetch_active=True
    with backend_app._cache_lock:
        for sym in backend_app.get_universe("midcap"):
            d_c, w_c = _build_44ma_qualifying_candles(250_000)
            backend_app._daily_cache[sym] = d_c
            backend_app._weekly_cache[sym] = w_c

    orig_bg = backend_app._bg_fetch_active
    try:
        backend_app._bg_fetch_active = True
        mid_stat = backend_app._build_cache_status_dict("midcap")
        small_stat = backend_app._build_cache_status_dict("smallcap")
        assert mid_stat["ready"] is True
        assert mid_stat["bg_active"] is False
        assert small_stat["ready"] is False
        assert small_stat["bg_active"] is True
    finally:
        backend_app._bg_fetch_active = orig_bg

    # Section-scoped scan invalidation does not wipe other sections
    backend_app._SCAN_TRIANGLES_CACHE["nifty500_daily"] = {"dummy": True}
    backend_app._SCAN_TRIANGLES_CACHE["smallcap_daily"] = {"dummy": True}
    backend_app.clear_scan_caches_for_sections(("smallcap",))
    assert "nifty500_daily" in backend_app._SCAN_TRIANGLES_CACHE
    assert "smallcap_daily" not in backend_app._SCAN_TRIANGLES_CACHE
