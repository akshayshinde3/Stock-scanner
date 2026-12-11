"""
test_small_mid_cap_sections.py — Verification Tests for Curated 150 / 250 / 400 Sections
=========================================================================================
Verifies:
  1. Nifty 500 stocks & list remain 100% untouched (Priority 1)
  2. Curated Midcap 150 (Priority 2), Smallcap 250 (Priority 3), and MidSmallcap 400 lists only
  3. Priority & canonical NSE symbol deduplication (MRPL, SUVENPHAR/COHANCE, CENTURYTEX/ABREL, etc.)
  4. NO Market-Cap (> ₹1,000 Cr) or Avg-Volume (> 1,00,000 shares) rejection in Mid/Small/400
  5. Unchanged 44 MA & pattern strategy calculations
  6. Fast startup readiness (perm-failed 404 tolerance, download priority, section-scoped cache)
  7. Dashboard UI & Flask API endpoints for all 4 sections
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


def _build_44ma_qualifying_candles(avg_daily_vol: int, px_start: float = 350.0, num_bars: int = 80) -> tuple:
    """Builds daily & weekly candles that pass existing 44 MA & ₹2 Cr daily turnover rules."""
    dates = _build_weekday_dates(num_bars)
    daily = []
    for i in range(num_bars - 1):
        px = px_start + i * 0.50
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
    """Isolates universe metadata, candle caches, perm-failed set, and scan caches cleanly."""
    orig_meta = {k: dict(v) for k, v in universe_manager._symbol_meta.items()}
    orig_daily = dict(backend_app._daily_cache)
    orig_weekly = dict(backend_app._weekly_cache)
    orig_perm = set(backend_app._perm_failed_symbols)

    monkeypatch.setattr(backend_app, "ensure_universe_cached", lambda *args, **kwargs: None)
    monkeypatch.setattr(universe_manager, "ensure_metadata_warm", lambda *args, **kwargs: None)
    monkeypatch.setattr(universe_manager, "save_metadata_cache", lambda: None)
    monkeypatch.setattr(backend_app, "save_disk_cache", lambda: None)

    backend_app.clear_scan_caches()
    with backend_app._cache_lock:
        backend_app._daily_cache.clear()
        backend_app._weekly_cache.clear()
        backend_app._perm_failed_symbols.clear()

    yield

    backend_app.clear_scan_caches()
    with backend_app._cache_lock:
        backend_app._daily_cache.clear()
        backend_app._daily_cache.update(orig_daily)
        backend_app._weekly_cache.clear()
        backend_app._weekly_cache.update(orig_weekly)
        backend_app._perm_failed_symbols.clear()
        backend_app._perm_failed_symbols.update(orig_perm)
    universe_manager.set_symbol_metadata_for_test(orig_meta, replace=True)
    backend_app._sync_universe_globals()


def test_curated_universes_dedup_priority_and_nifty500_intact(isolated_scanner_env):
    n500_u = backend_app.get_universe("nifty500")
    mid_u = backend_app.get_universe("midcap")
    small_u = backend_app.get_universe("smallcap")
    ms400_u = backend_app.get_universe("midsmall400")

    # Nifty 500 preserved untouched
    assert n500_u == universe_manager.UNIVERSE_NIFTY500
    assert len(n500_u) == 501
    assert "RELIANCE" in n500_u
    assert "MRPL" in n500_u
    assert "COFORGE" in n500_u
    assert "SUVENPHAR" in n500_u

    # Non-Nifty-500 constituents from Midcap 150 & Smallcap 250 present
    assert "WAAREEENER" in mid_u
    assert "ANTHEM" in mid_u
    assert "ACMESOLAR" in small_u
    assert "AEGISVOPAK" in small_u

    # Priority 1: Nifty 500 & its canonical aliases NEVER appear in Midcap 150, Smallcap 250, or MidSmallcap 400
    n500_canon = universe_manager._NIFTY500_CANON_SET
    for lst in (mid_u, small_u, ms400_u):
        assert "MRPL" not in lst
        assert "COFORGE" not in lst
        assert "COHANCE" not in lst
        assert "ABREL" not in lst
        assert all(universe_manager.canonical_symbol(s) not in n500_canon for s in lst)

    # Disjointness across Priority 1, 2, and 3
    assert set(n500_u).isdisjoint(set(mid_u))
    assert set(n500_u).isdisjoint(set(small_u))
    assert set(mid_u).isdisjoint(set(small_u))

    # MidSmallcap 400 equals exact non-Nifty-500 union of Midcap 150 + Smallcap 250
    assert set(ms400_u) == set(mid_u) | set(small_u)
    assert len(ms400_u) == len({universe_manager.canonical_symbol(s) for s in ms400_u})

    # Curated company names resolved locally with zero network call
    assert universe_manager.get_company_name("MRPL") == "Mangalore Refinery & Petrochemicals Ltd."
    assert universe_manager.get_company_name("WAAREEENER") == "Waaree Energies Ltd."
    assert universe_manager.get_company_name("ACMESOLAR") == "ACME Solar Holdings Ltd."
    assert universe_manager.get_company_name("JYOTICNC") == "Jyoti CNC Automation Ltd."


def test_no_mcap_or_1l_volume_exclusion_in_mid_small_400(isolated_scanner_env):
    """
    Verifies Midcap 150, Smallcap 250, and MidSmallcap 400 do NOT reject stocks based on
    MCap <= 1000 Cr or Avg Daily Volume <= 1,00,000 shares (relying only on existing strategy rules).
    """
    mid_sym = backend_app.get_universe("midcap")[0]
    small_sym = backend_app.get_universe("smallcap")[0]

    # Set MCap below 1000 Cr (450 Cr) and 20D avg vol = 75,000 (< 1,00,000),
    # with price ~400 so 400 * 75,000 = ₹3 Cr daily turnover (>= ₹2 Cr existing liquidity rule)
    universe_manager.set_symbol_metadata_for_test({
        mid_sym: {"market_cap_cr": 450.0, "company": universe_manager.get_company_name(mid_sym)},
        small_sym: {"market_cap_cr": None, "company": universe_manager.get_company_name(small_sym)},
    }, replace=False)

    d_mid, w_mid = _build_44ma_qualifying_candles(avg_daily_vol=75_000, px_start=400.0)
    d_sml, w_sml = _build_44ma_qualifying_candles(avg_daily_vol=75_000, px_start=400.0)
    d_mrpl, w_mrpl = _build_44ma_qualifying_candles(avg_daily_vol=250_000, px_start=300.0)

    with backend_app._cache_lock:
        backend_app._daily_cache[mid_sym] = d_mid
        backend_app._weekly_cache[mid_sym] = w_mid
        backend_app._daily_cache[small_sym] = d_sml
        backend_app._weekly_cache[small_sym] = w_sml
        backend_app._daily_cache["MRPL"] = d_mrpl
        backend_app._weekly_cache["MRPL"] = w_mrpl

    # Even with MCap = 450 Cr or None and avg vol = 75,000, eligibility passes!
    ok_mid, _ = universe_manager.passes_section_eligibility(mid_sym, "midcap", d_mid)
    ok_small, _ = universe_manager.passes_section_eligibility(small_sym, "smallcap", d_sml)
    ok_400, _ = universe_manager.passes_section_eligibility(small_sym, "midsmall400", d_sml)
    assert ok_mid is True and ok_small is True and ok_400 is True

    # Nifty 500 symbol (MRPL / alias COHANCE) still rejected from Midcap / Smallcap / 400
    ok_mrpl_mid, _ = universe_manager.passes_section_eligibility("MRPL", "midcap", d_mrpl)
    ok_coh_small, _ = universe_manager.passes_section_eligibility("COHANCE", "smallcap", d_mrpl)
    ok_mrpl_400, _ = universe_manager.passes_section_eligibility("MRPL", "midsmall400", d_mrpl)
    assert ok_mrpl_mid is False and ok_coh_small is False and ok_mrpl_400 is False

    # Scan results include the qualifying 75k-vol/low-mcap Midcap & Smallcap stocks cleanly
    res_n500 = backend_app.run_scan_44ma("nifty500", bypass_scan_cache=True)
    res_mid = backend_app.run_scan_44ma("midcap", bypass_scan_cache=True)
    res_small = backend_app.run_scan_44ma("smallcap", bypass_scan_cache=True)
    res_400 = backend_app.run_scan_44ma("midsmall400", bypass_scan_cache=True)

    def _syms(res):
        return {it["symbol"] for b in ("both", "daily", "weekly") for it in res["results"][b]}

    assert "MRPL" in _syms(res_n500)
    assert mid_sym in _syms(res_mid)
    assert small_sym in _syms(res_small)
    assert mid_sym in _syms(res_400) and small_sym in _syms(res_400)
    assert "MRPL" not in _syms(res_mid)
    assert "MRPL" not in _syms(res_small)
    assert "MRPL" not in _syms(res_400)

    # Math preservation check
    for it in res_mid["results"]["both"] + res_mid["results"]["daily"] + res_mid["results"]["weekly"]:
        if it["symbol"] == mid_sym:
            direct = strategies.evaluate_44ma_stock(mid_sym, it["company"], d_mid, w_mid)
            assert it["cmp"] == direct["cmp"]
            assert it["ma44"] == direct["ma44"]
            assert it["distance_pct"] == direct["distance_pct"]
            assert it["avg_daily_volume"] == 75_000
            assert it["market_cap_cr"] == 450.0


def test_fast_loading_priority_perm_failure_readiness_and_ui(isolated_scanner_env):
    mid_sym = backend_app.get_universe("midcap")[0]
    small_sym = backend_app.get_universe("smallcap")[0]

    # Download priority places Midcap 150 (0) & Smallcap 250 (1) ahead of Nifty 500 deltas (2)
    assert universe_manager.get_download_priority_key(mid_sym)[0] == 0
    assert universe_manager.get_download_priority_key(small_sym)[0] == 1
    assert universe_manager.get_download_priority_key("RELIANCE")[0] == 2

    # Permanent 404 REIT/new-IPO failures do not leave small Midcap section permanently unready
    with backend_app._cache_lock:
        for s in backend_app.get_universe("midcap"):
            if s == mid_sym:
                backend_app._perm_failed_symbols.add(s)
            else:
                d_c, w_c = _build_44ma_qualifying_candles(250_000)
                backend_app._daily_cache[s] = d_c
                backend_app._weekly_cache[s] = w_c

    mid_stat = backend_app._build_cache_status_dict("midcap")
    assert mid_stat["meta_ready"] is True
    assert mid_stat["meta_bg_active"] is False
    assert mid_stat["ready"] is True
    assert mid_stat["bg_active"] is False

    # Flask routes & Dashboard HTML verification
    client = backend_app.app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True

    dash = client.get("/")
    assert dash.status_code == 200
    html = dash.get_data(as_text=True)
    assert "Nifty 500" in html
    assert "Midcap 150" in html
    assert "Smallcap 250" in html
    assert "MidSmallcap 400" in html
    assert "u-cnt-midsmall400" in html
    assert "All Mid-Cap Stocks" not in html
    assert '<option value="nifty50">' not in html
    assert '<option value="nifty100">' not in html

    u_resp = client.get("/api/universe").get_json()
    assert u_resp["meta_ready"] is True
    assert u_resp["nifty500_count"] == 501
    assert u_resp["midcap_count"] == len(backend_app.get_universe("midcap"))
    assert u_resp["smallcap_count"] == len(backend_app.get_universe("smallcap"))
    assert u_resp["midsmall400_count"] == len(backend_app.get_universe("midsmall400"))

    for idx_name in ("nifty500", "midcap", "smallcap", "midsmall400"):
        boot = client.get(f"/api/bootstrap?index={idx_name}&scope=all")
        assert boot.status_code == 200
        data = boot.get_json()
        assert data["index"] == idx_name
        assert "daily" in data and "weekly" in data and "ma44" in data
        assert "prev_strong_daily" in data["ma44"]
        assert "prev_strong_weekly" in data["ma44"]


def test_44ma_prev_strong_green_tab_and_api(isolated_scanner_env):
    """
    Verifies the 44 MA 'Prev Strong Green' tab catches previous-bar strong green closes
    above 44 MA (even when current bar is red or extended > +3% beyond regular band),
    while preserving regular 44 MA evaluation and rejecting weak/doji/below-MA previous bars.
    """
    mid_sym = backend_app.get_universe("midcap")[0]
    small_sym = backend_app.get_universe("smallcap")[0]
    dates = _build_weekday_dates(60)

    # Stock 1 (Midcap): 58 flat bars around 400, prev bar [-2] opens 398 <= MA44(~400) & closes strong green at 420 (+5.53% body),
    # current bar [-1] is a small red pause candle at 417 (+4.1% above MA44 -> outside normal +3% band!)
    prev_strong_candles = [
        [dates[i], 400.0, 402.0, 398.0, 400.0, 120_000] for i in range(58)
    ]
    prev_strong_candles.append([dates[58], 398.0, 421.0, 397.5, 420.0, 260_000])  # Strong green cross > 44 MA
    prev_strong_candles.append([dates[59], 420.0, 421.0, 415.0, 417.0, 140_000])  # Red pause today

    # Stock 2 (Smallcap): Previous bar is a weak doji / upper-wick candle (should be rejected)
    weak_doji_candles = [
        [dates[i], 400.0, 402.0, 398.0, 400.0, 120_000] for i in range(58)
    ]
    weak_doji_candles.append([dates[58], 405.0, 425.0, 403.0, 407.0, 150_000])    # Small body ratio 2/22 < 0.50
    weak_doji_candles.append([dates[59], 407.0, 410.0, 406.0, 409.0, 130_000])

    with backend_app._cache_lock:
        backend_app._daily_cache[mid_sym] = prev_strong_candles
        backend_app._weekly_cache[mid_sym] = resample_to_weekly(prev_strong_candles)
        backend_app._daily_cache[small_sym] = weak_doji_candles
        backend_app._weekly_cache[small_sym] = resample_to_weekly(weak_doji_candles)

    # Regular 44 MA does not match mid_sym (today is red and +4.1% > +3%), but Prev Strong Green catches it!
    res_mid = backend_app.run_scan_44ma("midcap", bypass_scan_cache=True)
    regular_syms = {it["symbol"] for b in ("both", "daily", "weekly") for it in res_mid["results"][b]}
    assert mid_sym not in regular_syms
    ps_daily = res_mid["results"]["prev_strong_daily"]
    assert len(ps_daily) == 1
    assert ps_daily[0]["symbol"] == mid_sym
    assert ps_daily[0]["status"] == "Prev Cross > 44 MA"
    assert ps_daily[0]["prev_body_pct"] > 5.0

    # Weak doji rejected from Prev Strong Green
    res_small = backend_app.run_scan_44ma("smallcap", bypass_scan_cache=True)
    assert all(it["symbol"] != small_sym for it in res_small["results"]["prev_strong_daily"])

    # UI HTML contains the new tab & label
    client = backend_app.app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
    html = client.get("/").get_data(as_text=True)
    assert "Prev Strong Green" in html
    assert "prev_strong" in html
