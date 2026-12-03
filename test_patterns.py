"""
test_patterns.py — Pytest Unit Tests for Chart Patterns & 44 MA Geometry
========================================================================
Tests:
  1. Body-Anchored Symmetrical Triangle (Coil Contraction, Volume Dry-up, Apex & Bear Rejection)
  2. Strong-Body Bull Pole & Flag (Daily & Weekly)
  3. Textbook U-Shaped Cup & Handle (Daily & Weekly, V-bottom & Deep-Handle Rejection)
  4. Weekly-Only Strong-Body Trendline Breakout (No Daily, Rejects Weak Wick Spikes)
  5. Random Walk Data (Must produce ZERO false signals)
  6. 44 MA Distance Band (-1.0% to +3.0% strictly enforced, no Rising/Green filters)
  7. 52-Week High & Uptrend Pause (Min 3 Bar)
"""

import datetime as dt
import numpy as np
import pytest
from patterns.geometry import (
    atr,
    confirmed_pivots,
    fit_line_through_pivots,
    touches_on_line,
    line_value,
    compute_tolerance,
    resample_to_4h,
)
from patterns.symmetrical_triangle import detect_symmetrical_triangle
from patterns.pole_and_flag import detect_pole_and_flag
from patterns.cup_and_handle import detect_cup_and_handle, get_cup_and_handle_debug
from patterns.trendline_breakout import detect_trendline_breakout, get_trendline_breakout_debug
from patterns.fib_pullback import detect_fib_pullback, get_fib_pullback_debug
from strategies import (
    is_in_44ma_band,
    get_status,
    calculate_ma44,
    calculate_ma44_high,
    is_ma44_rising_chartink,
    is_pullback_into_44_band,
    is_close_above_ma44,
    is_green_candle,
    analyze_44ma_timeframe,
    evaluate_44ma_stock,
    get_44ma_debug,
)
from patterns.liquidity import (
    passes_liquidity_filter,
    identify_liquidity_levels,
    detect_descending_trendline_liquidity,
    detect_bullish_liquidity_sweeps,
    detect_bullish_fvgs,
    detect_liquidity_setup,
)
from patterns.liquidity_signals import LiquiditySignalManager


def _generate_synthetic_candle(date_str, o, h, l, c, v):
    return [date_str, round(float(o), 2), round(float(h), 2), round(float(l), 2), round(float(c), 2), int(v)]


# ═══════════════════════════════════════════════════════════════════════════
# 1. CLEAN SYMMETRICAL TRIANGLE TEST
# ═══════════════════════════════════════════════════════════════════════════
def test_clean_symmetrical_triangle():
    """
    Constructs a clean symmetrical triangle:
      - 45 bars consolidation starting at x=0
      - Upper line descending from 110.0 to 102.0
      - Lower line ascending from 90.0 to 98.0
      - Base height = 20.0 (wide)
      - Contraction in last 1/3 range (>= 25% smaller)
      - Volume dry-up in last 1/3 (< 85% of first 1/3)
      - Apex around bar 55; Breakout at bar 42 (between 50% and 85% to apex)
      - Breakout bar with volume expansion
    """
    candles = []
    start_date = dt.date(2023, 1, 1)

    # 40 baseline bars
    p = 95.0
    for i in range(40):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        candles.append(_generate_synthetic_candle(d_str, p, p + 1.5, p - 1.5, p + 0.2, 120000))

    # 45 triangle bars
    # res(x) = 110.0 - 0.18 * x
    # sup(x) = 90.0 + 0.18 * x
    # Apex intersection: 110 - 0.18x = 90 + 0.18x => 0.36x = 20 => x_apex = 55.5
    # Progress at bar 42: 42 / 55.5 = 75.6% (within 50% to 85%)
    for i in range(42):
        d_str = (start_date + dt.timedelta(days=40 + i)).isoformat()
        upper = 110.0 - (0.18 * i)
        lower = 90.0 + (0.18 * i)

        # Volume drying up from 150k down to 70k
        vol = int(150000 - (i * 2000))

        if i in [2, 16, 28]:
            # Swing High touch
            h = upper
            l = lower + 3.0
            o = upper - 1.0
            c = upper - 0.4
        elif i in [6, 20, 32]:
            # Swing Low touch
            l = lower
            h = upper - 3.0
            o = lower + 0.5
            c = lower + 1.0
        else:
            mid = (upper + lower) / 2
            half_rng = max(1.0, (upper - lower) * 0.25)
            h = mid + half_rng
            l = mid - half_rng
            o = mid - 0.2
            c = mid + 0.2

        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, vol))

    # Breakout bar on bar 42
    upper_at_bo = 110.0 - (0.18 * 42) # ~102.44
    d_bo = (start_date + dt.timedelta(days=82)).isoformat()
    candles.append(_generate_synthetic_candle(d_bo, upper_at_bo - 0.2, upper_at_bo + 1.5, upper_at_bo - 0.5, upper_at_bo + 0.8, 250000))

    setup = detect_symmetrical_triangle("TEST_SYM", "Test Symmetrical Corp", candles, timeframe="daily")

    assert setup is not None, "Failed to detect clean symmetrical triangle"
    assert setup["pattern"] == "Symmetrical Triangle"
    assert setup["status"] == "Confirmed Breakout"
    assert setup["rr_ratio"] >= 2.5, f"R:R {setup['rr_ratio']} must be >= 2.5"
    assert len(setup["upper_touches"]) >= 2
    assert len(setup["lower_touches"]) >= 2


# ═══════════════════════════════════════════════════════════════════════════
# 3. CLEAN BULL POLE & FLAG TEST
# ═══════════════════════════════════════════════════════════════════════════
def test_clean_pole_and_flag():
    """
    Constructs a clean bull pole and flag:
      - 25 base bars around 100.0 with 80k avg volume
      - Pole: 8 bars surging from 100.0 to 118.0 (+18% > 12%), all green, 180k volume (> 1.3x)
      - Flag: 8 bars consolidating between 114.0 and 117.0 (retrace ~22% < 50%)
      - Flag volume: 60k (< 80% of pole volume)
      - Breakout bar above upper flag line with volume surge
    """
    candles = []
    start_date = dt.date(2023, 1, 1)

    # 25 base bars
    for i in range(25):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        candles.append(_generate_synthetic_candle(d_str, 99.5, 100.5, 99.0, 100.0, 80000))

    # Pole: 8 bars rising from 100.0 to 118.0
    p = 100.0
    for i in range(8):
        d_str = (start_date + dt.timedelta(days=25 + i)).isoformat()
        o = p
        p += 2.25
        c = p
        h = p + 0.4
        l = o - 0.2
        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, 180000))

    # Flag: 8 bars drifting slightly downwards from 118 to 115
    flag_p = 117.5
    for i in range(8):
        d_str = (start_date + dt.timedelta(days=33 + i)).isoformat()
        upper = 118.0 - (0.25 * i)
        lower = 116.0 - (0.25 * i)
        o = (upper + lower) / 2
        c = o - 0.3
        h = upper
        l = lower
        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, 60000))

    # Breakout bar on day 9
    upper_now = 118.0 - (0.25 * 8) # 116.0
    d_bo = (start_date + dt.timedelta(days=41)).isoformat()
    candles.append(_generate_synthetic_candle(d_bo, upper_now - 0.1, upper_now + 2.0, upper_now - 0.3, upper_now + 1.2, 200000))

    setup = detect_pole_and_flag("TEST_FLAG", "Test Flag Corp", candles, timeframe="daily")

    assert setup is not None, "Failed to detect clean pole and flag"
    assert setup["pattern"] == "Pole & Flag"
    assert setup["status"] == "Pole & Flag Breakout"
    assert setup["pole_rise_pct"] >= 12.0
    assert setup["rr_ratio"] >= 2.0


def test_pole_and_flag_strong_body_ignores_wicks():
    """Verify Pole & Flag draws channel lines across strong candle bodies rather than extreme wicks."""
    candles = []
    start_date = dt.date(2024, 1, 1)

    for i in range(25):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        candles.append(_generate_synthetic_candle(d_str, 99.5, 100.4, 99.0, 100.0, 80_000))

    p = 100.0
    for i in range(8):
        d_str = (start_date + dt.timedelta(days=25 + i)).isoformat()
        o = p
        p += 2.25
        candles.append(_generate_synthetic_candle(d_str, o, p + 0.3, o - 0.2, p, 180_000))

    # 8 Flag bars with strong bodies (~1.6pt tall) and tall wicks sticking +/-1.3pt beyond bodies
    for i in range(8):
        d_str = (start_date + dt.timedelta(days=33 + i)).isoformat()
        b_hi = 117.2 - (0.25 * i)
        b_lo = 115.6 - (0.25 * i)
        hi = b_hi + (1.3 if i in (1, 5) else 0.3)
        lo = b_lo - (1.3 if i in (2, 6) else 0.3)
        candles.append(_generate_synthetic_candle(d_str, b_hi, hi, lo, b_lo, 55_000))

    # Green breakout bar closing firmly above strong-body upper line (~115.2)
    d_bo = (start_date + dt.timedelta(days=41)).isoformat()
    candles.append(_generate_synthetic_candle(d_bo, 114.6, 118.4, 114.4, 117.8, 220_000))

    res = detect_pole_and_flag("FLAGBODY", "Flag Strong Body Ltd.", candles, timeframe="daily")
    assert res is not None
    assert res["status"] == "Pole & Flag Breakout"
    assert res["upper_line_points"][0]["value"] == pytest.approx(117.2, abs=0.25)
    assert res["lower_line_points"][0]["value"] == pytest.approx(115.6, abs=0.25)


# ═══════════════════════════════════════════════════════════════════════════
# 4. RANDOM WALK TEST (MUST PRODUCE ZERO SIGNALS)
# ═══════════════════════════════════════════════════════════════════════════
def test_random_walk_produces_zero_signals():
    """
    A 150-bar random walk with noise should NOT trigger any pattern breakout.
    """
    np.random.seed(42)
    start_date = dt.date(2023, 1, 1)

    price = 100.0
    candles = []
    for i in range(150):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        ret = np.random.normal(0, 0.015)
        price = price * (1.0 + ret)
        rng = price * np.random.uniform(0.008, 0.02)
        h = price + rng / 2
        l = price - rng / 2
        o = price - (ret * price * 0.5)
        c = price
        v = int(np.random.uniform(50000, 150000))
        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, v))

    sym = detect_symmetrical_triangle("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    flag = detect_pole_and_flag("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    cup = detect_cup_and_handle("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    tl_w = detect_trendline_breakout("RAND_WALK", "Random Walk Corp", candles, timeframe="weekly")

    assert sym is None, f"Symmetrical triangle falsely triggered on random walk: {sym}"
    assert flag is None, f"Pole & Flag falsely triggered on random walk: {flag}"
    assert cup is None, f"Cup & Handle falsely triggered on random walk: {cup}"
    assert tl_w is None, f"Weekly trendline breakout falsely triggered on random walk: {tl_w}"


# ═══════════════════════════════════════════════════════════════════════════
# 5. 44 MA SCANNER DISTANCE BAND TEST (-1.0% TO +3.0%)
# ═══════════════════════════════════════════════════════════════════════════
def test_44ma_strict_band():
    """
    Tests that:
      - Stocks outside -1.0% to +3.0% are strictly excluded.
      - A touch with Close > +3.0% or Close < -1.0% does NOT qualify.
      - Correct status badges are assigned.
    """
    # 1. Band verification
    assert is_in_44ma_band(-1.0) is True
    assert is_in_44ma_band(0.0) is True
    assert is_in_44ma_band(3.0) is True
    assert is_in_44ma_band(-1.01) is False
    assert is_in_44ma_band(3.01) is False
    assert is_in_44ma_band(5.0) is False

    # 2. Status badge logic
    # Touching (Low <= MA <= High, and inside band)
    status_touch = get_status(touch=True, close=101.0, ma44=100.0, dist_pct=1.0)
    assert status_touch == "Touching"

    # Touching but Close outside band (+4%) -> must be None (excluded!)
    status_touch_excluded = get_status(touch=True, close=104.0, ma44=100.0, dist_pct=4.0)
    assert status_touch_excluded is None

    # Above (0-3%)
    status_above = get_status(touch=False, close=102.5, ma44=100.0, dist_pct=2.5)
    assert status_above == "Above (0–3%)"

    # Near Below (-1-0%)
    status_below = get_status(touch=False, close=99.2, ma44=100.0, dist_pct=-0.8)
    assert status_below == "Near Below (−1–0%)"

    # Far Below (-2.5%) -> Excluded
    status_far_below = get_status(touch=False, close=97.5, ma44=100.0, dist_pct=-2.5)
    assert status_far_below is None


# ═══════════════════════════════════════════════════════════════════════════
# 6. CHARTINK "swing-trade-by-pmpatil" 5-RULE COMPLIANCE TEST
# ═══════════════════════════════════════════════════════════════════════════
def test_chartink_pmpatil_44ma_strategy():
    """
    Verifies all 5 rules from chartink.com/screener/swing-trade-by-pmpatil:
      Rule 1: 1 day ago SMA(Close, 44) < Daily SMA(Close, 44)
      Rule 2: 2 days ago SMA(Close, 44) < Daily SMA(Close, 44)
      Rule 3: Daily Low < Daily SMA(High, 44)
      Rule 4: Daily Close > Daily SMA(Close, 44)
      Rule 5: Daily Close > Daily Open (Green Candle)
    """
    # 1. Slope unit tests
    # Rising MA: [..., 100.0, 100.10, 100.25]
    r1, r2 = is_ma44_rising_chartink([99.8, 100.0, 100.10, 100.25])
    assert r1 is True and r2 is True

    # Falling MA today: [..., 100.0, 100.25, 100.10]
    r1_f, r2_f = is_ma44_rising_chartink([99.8, 100.0, 100.25, 100.10])
    assert r1_f is False

    # 2. Pullback into 44 High SMA band: Low < SMA(High, 44)
    assert is_pullback_into_44_band(cur_low=101.5, ma44_high=102.0) is True
    assert is_pullback_into_44_band(cur_low=102.5, ma44_high=102.0) is False

    # 3. Close above 44 Close SMA: Close > SMA(Close, 44)
    assert is_close_above_ma44(cur_close=100.5, ma44_close=100.0) is True
    assert is_close_above_ma44(cur_close=99.8, ma44_close=100.0) is False

    # 4. Green candle: Close > Open
    assert is_green_candle(open_price=100.0, close_price=101.2) is True
    assert is_green_candle(open_price=101.2, close_price=100.0) is False

    # 5. Full 60-bar synthetic uptrend + 44 MA pullback candle test
    start_date = dt.date(2023, 1, 1)
    candles = []
    base_price = 80.0
    for i in range(55):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        p = base_price + i * 0.4  # rising steadily
        candles.append(_generate_synthetic_candle(d_str, p, p + 1.0, p - 0.8, p + 0.3, 100000))

    # Bar 55 (Day -2): Close around 102
    candles.append(_generate_synthetic_candle("2023-03-01", 101.8, 103.0, 101.5, 102.2, 110000))
    # Bar 56 (Day -1): Close around 102.5
    candles.append(_generate_synthetic_candle("2023-03-02", 102.2, 103.2, 102.0, 102.6, 115000))

    # Calculate current MAs to place the test candle precisely
    closes = [c[4] for c in candles]
    highs = [c[2] for c in candles]
    ma_c = calculate_ma44(closes)[-1]
    ma_h = calculate_ma44_high(highs)[-1]

    # Bar 57 (Today): Pullback candle dipping below ma_h, closing above ma_c, green candle
    today_open = ma_c + 0.5
    today_low = ma_h - 0.4   # Low < SMA(High, 44)  -> Rule 3 passed!
    today_close = ma_c + 1.0  # Close > SMA(Close, 44) -> Rule 4 passed!
    today_high = ma_c + 1.8  # Close > Open -> Green candle (Rule 5 passed!)

    candles.append(_generate_synthetic_candle("2023-03-03", today_open, today_high, today_low, today_close, 150000))

    # Evaluate with analyze_44ma_timeframe
    res = analyze_44ma_timeframe(candles, strict_chartink=True)
    assert res is not None, "Chartink compliant candle failed to qualify"
    assert res["chartink_qualified"] is True
    assert res["ma44_rising"] is True
    assert res["pullback_in_band"] is True
    assert res["close_above_ma"] is True
    assert res["green_candle"] is True
    assert res["status"] in ["Touching", "Above (0–3%)", "Near Below (−1–0%)"]

    # Verify diagnostic debug tool reports all rules passed
    debug_info = get_44ma_debug("TEST_44MA", "Test 44MA Corp", candles, timeframe="daily")
    assert debug_info["qualified"] is True
    assert len(debug_info["reject_reasons"]) == 1
    assert "passed" in debug_info["reject_reasons"][0].lower()


# ═══════════════════════════════════════════════════════════════════════════
# 7. LIQUIDITY SCANNER TESTS (NSE FILTERS, FVG, SWEEP, TRENDLINE, 2-STAGE)
# ═══════════════════════════════════════════════════════════════════════════

def _build_weekday_dates(n: int, start: dt.date = dt.date(2024, 1, 1)) -> list:
    dates = []
    cur = start
    while len(dates) < n:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    return dates


def test_liquidity_universe_filters():
    """Verifies NSE liquidity filters: >= ₹50 price, >= ₹10 Cr 20D avg value, min bars, active volume."""
    dates = _build_weekday_dates(110)

    # 1. Penny stock < ₹50 rejected even with high share count
    penny = [_generate_synthetic_candle(d, 40.0, 41.0, 39.5, 40.5, 5_000_000) for d in dates]
    ok, _, reasons = passes_liquidity_filter(penny, timeframe="daily")
    assert ok is False and any("50" in r for r in reasons)

    # 2. Illiquid stock < ₹10 Cr 20D avg traded value rejected (₹100 * 500k = ₹5 Cr)
    illiquid = [_generate_synthetic_candle(d, 100.0, 102.0, 98.0, 100.0, 500_000) for d in dates]
    ok, metrics, reasons = passes_liquidity_filter(illiquid, timeframe="daily")
    assert ok is False and metrics["avg_traded_value_cr"] == pytest.approx(5.0, rel=0.05)
    assert any("10" in r for r in reasons)

    # 3. Insufficient history rejected
    short_hist = [_generate_synthetic_candle(d, 250.0, 255.0, 246.0, 252.0, 600_000) for d in dates[:60]]
    ok, _, reasons = passes_liquidity_filter(short_hist, timeframe="daily")
    assert ok is False and any("Insufficient" in r for r in reasons)

    # 4. Liquid NSE stock (₹250 * 600k = ₹15 Cr) passes cleanly
    liquid = [_generate_synthetic_candle(d, 250.0, 254.0, 247.0, 251.0, 600_000) for d in dates]
    ok, metrics, reasons = passes_liquidity_filter(liquid, timeframe="daily")
    assert ok is True and reasons == []
    assert metrics["avg_traded_value_cr"] >= 10.0


def test_liquidity_fvg_detection_and_fill_tracking():
    """Verifies bullish 3-candle FVG (C1 High < C3 Low) and Fresh / Partial / Full / Invalid states."""
    dates = _build_weekday_dates(10)
    # Base: C1 (idx 0) high=102, C2 (idx 1) impulse 102->109, C3 (idx 2) low=106 => FVG [102, 106]
    base = [
        _generate_synthetic_candle(dates[0], 100.0, 102.0, 99.5, 101.5, 600_000),
        _generate_synthetic_candle(dates[1], 102.0, 110.0, 101.8, 109.0, 900_000),
        _generate_synthetic_candle(dates[2], 108.5, 111.5, 106.0, 110.5, 700_000),
    ]
    # Fresh (price stays above 106)
    fresh_seq = base + [_generate_synthetic_candle(dates[3], 110.5, 112.0, 107.0, 111.0, 600_000)]
    fvgs_fresh = detect_bullish_fvgs(fresh_seq, atr_val=3.0)
    assert len(fvgs_fresh) == 1
    assert fvgs_fresh[0]["fvg_low"] == 102.0
    assert fvgs_fresh[0]["fvg_high"] == 106.0
    assert fvgs_fresh[0]["fill_status"] == "Fresh"
    assert fvgs_fresh[0]["retraced"] is False

    # Partially Filled + Bullish Reaction
    partial_seq = base + [
        _generate_synthetic_candle(dates[3], 110.0, 110.2, 104.2, 104.5, 550_000),
        _generate_synthetic_candle(dates[4], 104.5, 108.5, 104.0, 107.8, 800_000),
    ]
    fvgs_partial = detect_bullish_fvgs(partial_seq, atr_val=3.0)
    assert fvgs_partial[0]["fill_status"] == "Partially Filled"
    assert fvgs_partial[0]["retraced"] is True
    assert fvgs_partial[0]["reaction_confirmed"] is True

    # Invalidated (closed below fvg_low 102.0)
    inv_seq = base + [_generate_synthetic_candle(dates[3], 105.0, 105.5, 99.0, 99.5, 900_000)]
    fvgs_inv = detect_bullish_fvgs(inv_seq, atr_val=3.0)
    assert fvgs_inv[0]["invalidated"] is True
    assert fvgs_inv[0]["fill_status"] == "Invalidated"


def test_liquidity_sweep_reclaim_vs_bearish_breakdown():
    """Verifies SSL sweep + reclaim passes while sustained bearish breakdown is rejected."""
    dates = _build_weekday_dates(45)
    # Build EQL at 200.0 (pivots at bar 10 and bar 25)
    candles = []
    for i in range(40):
        c_p = 212.0
        if i in (10, 25):
            candles.append(_generate_synthetic_candle(dates[i], 204.0, 206.0, 200.0, 205.0, 600_000))
        elif i in (9, 11, 24, 26):
            candles.append(_generate_synthetic_candle(dates[i], 206.0, 209.0, 203.0, 207.0, 600_000))
        else:
            candles.append(_generate_synthetic_candle(dates[i], c_p - 1.0, c_p + 2.0, c_p - 2.0, c_p, 600_000))

    levels = identify_liquidity_levels(candles, lookback=45, atr_val=4.0)
    assert len(levels["eql"]) >= 1
    assert levels["eql"][0]["price"] == pytest.approx(200.0, abs=0.5)

    # Case 1: Clean wick sweep below 200.0 + immediate reclaim
    sweep_candles = list(candles) + [
        _generate_synthetic_candle(dates[40], 203.0, 204.0, 197.0, 201.8, 900_000),
    ]
    sweeps = detect_bullish_liquidity_sweeps(sweep_candles, levels["ssl"], atr_val=4.0)
    assert len(sweeps) >= 1
    assert sweeps[0]["reclaimed"] is True
    assert sweeps[0]["sweep_low"] == 197.0

    # Case 2: Bearish breakdown (closes below 200.0 and stays below for 4+ bars) -> MUST be rejected!
    bd_candles = list(candles) + [
        _generate_synthetic_candle(dates[40], 201.0, 201.5, 196.0, 197.0, 900_000),
        _generate_synthetic_candle(dates[41], 197.0, 198.0, 194.0, 195.0, 800_000),
        _generate_synthetic_candle(dates[42], 195.0, 196.0, 192.0, 193.0, 800_000),
        _generate_synthetic_candle(dates[43], 193.0, 194.0, 190.0, 191.0, 800_000),
    ]
    bd_sweeps = detect_bullish_liquidity_sweeps(bd_candles, levels["ssl"], atr_val=4.0)
    assert len(bd_sweeps) == 0


def test_descending_trendline_liquidity():
    """Verifies descending trendline detection with 3 touches and BSL highs."""
    dates = _build_weekday_dates(50)
    candles = []
    # Touch 1 at bar 5 (high=280), Touch 2 at bar 20 (high=265), Touch 3 at bar 35 (high=250) -> slope = -1.0/bar
    for i in range(45):
        tl = 285.0 - float(i)
        if i in (5, 20, 35):
            candles.append(_generate_synthetic_candle(dates[i], tl - 4.0, tl, tl - 6.0, tl - 2.0, 650_000))
        elif i in (4, 6, 19, 21, 34, 36):
            candles.append(_generate_synthetic_candle(dates[i], tl - 8.0, tl - 4.0, tl - 10.0, tl - 6.0, 600_000))
        else:
            candles.append(_generate_synthetic_candle(dates[i], tl - 12.0, tl - 8.0, tl - 15.0, tl - 10.0, 600_000))

    levels = identify_liquidity_levels(candles, lookback=50, atr_val=5.0)
    tl_info = detect_descending_trendline_liquidity(candles, levels["swing_highs"], atr_val=5.0)
    assert tl_info is not None
    assert tl_info["touches_count"] >= 3
    assert tl_info["slope_norm"] < 0
    assert len(tl_info["line_points"]) == 2


def test_liquidity_two_stage_presetup_and_confirmed_buy():
    """
    Tests full progression from Stage 1 PRE-SETUP BUY -> Stage 2 CONFIRMED BUY
    plus LiquiditySignalManager lifecycle tracking, deduplication, and invalidation.
    """
    dates = _build_weekday_dates(110)
    candles = []

    # Bars 0..89: Liquid ₹250 stock establishing EQH (BSL @ 290.0) and EQL (SSL @ 225.0)
    for i in range(90):
        d = dates[i]
        vol = 650_000  # ~₹15 Cr/day >= ₹10 Cr
        if i in (25, 45):
            # Equal Highs around 290.0
            h = 290.0 if i == 25 else 290.1
            candles.append(_generate_synthetic_candle(d, 282.0, h, 280.0, 286.0, vol))
        elif i in (23, 24, 26, 27, 43, 44, 46, 47):
            candles.append(_generate_synthetic_candle(d, 275.0, 281.0, 272.0, 277.0, vol))
        elif i in (35, 70):
            # Equal Lows around 225.0
            lo = 225.0 if i == 35 else 225.2
            candles.append(_generate_synthetic_candle(d, 229.0, 232.0, lo, 230.0, vol))
        elif i in (33, 34, 36, 37, 68, 69, 71, 72):
            candles.append(_generate_synthetic_candle(d, 233.0, 236.0, 229.5, 234.0, vol))
        elif i == 80:
            # Lower Swing High at 240.0 before the sweep leg (MSS reference!)
            candles.append(_generate_synthetic_candle(d, 236.0, 240.0, 235.0, 238.0, vol))
        elif i in (78, 79, 81, 82):
            candles.append(_generate_synthetic_candle(d, 233.0, 236.0, 231.0, 234.0, vol))
        elif 83 <= i <= 89:
            # Pullback approaching EQL 225.0
            px = 234.0 - (i - 83) * 0.9  # ends at 228.6 (+1.6% above 225.0)
            candles.append(_generate_synthetic_candle(d, px + 0.6, px + 1.4, px - 0.8, px, vol))
        else:
            candles.append(_generate_synthetic_candle(d, 246.0, 250.0, 243.0, 247.0, vol))

    mgr = LiquiditySignalManager(persist=False)

    # Stage 1A: Approaching Liquidity (bars 0..89)
    setup_approach = detect_liquidity_setup("LIQTEST", "Liquidity Test Ltd.", candles[:90], timeframe="daily")
    assert setup_approach is not None
    assert setup_approach["stage"] == "PRE-SETUP BUY"
    assert setup_approach["status"] in ("Approaching Liquidity", "Liquidity Identified")
    mgr.reconcile_scan("daily", [setup_approach], candle_map={"LIQTEST": candles[:90]})

    # Bar 90: SSL Sweep below 225.0 (wick to 221.0) & immediate reclaim to 226.5
    candles.append(_generate_synthetic_candle(dates[90], 228.0, 229.0, 221.0, 226.5, 950_000))
    setup_swept = detect_liquidity_setup("LIQTEST", "Liquidity Test Ltd.", candles[:91], timeframe="daily")
    assert setup_swept is not None
    assert setup_swept["stage"] == "PRE-SETUP BUY"
    assert setup_swept["status"] == "Liquidity Swept – Awaiting Confirmation"
    mgr.reconcile_scan("daily", [setup_swept], candle_map={"LIQTEST": candles[:91]})

    # Bars 91-93: Displacement + Bullish MSS (> 240.0) + Bullish FVG [231.0, 237.0]
    candles.append(_generate_synthetic_candle(dates[91], 226.5, 231.0, 226.0, 230.0, 800_000))
    candles.append(_generate_synthetic_candle(dates[92], 230.2, 241.5, 229.8, 240.8, 1_300_000))
    candles.append(_generate_synthetic_candle(dates[93], 240.8, 244.0, 237.0, 243.0, 900_000))

    setup_dev = detect_liquidity_setup("LIQTEST", "Liquidity Test Ltd.", candles[:94], timeframe="daily")
    assert setup_dev is not None
    assert setup_dev["stage"] == "PRE-SETUP BUY"
    assert setup_dev["status"] == "Bullish Setup Developing"
    assert setup_dev["fvg_status"] == "Fresh"
    assert setup_dev["fvg_low"] == 231.0
    assert setup_dev["fvg_high"] == 237.0
    mgr.reconcile_scan("daily", [setup_dev], candle_map={"LIQTEST": candles[:94]})

    # Bar 94: Retracement into FVG (red pullback candle) -> still Pre-Setup Developing
    candles.append(_generate_synthetic_candle(dates[94], 242.0, 242.5, 233.5, 234.2, 620_000))
    setup_retrace = detect_liquidity_setup("LIQTEST", "Liquidity Test Ltd.", candles[:95], timeframe="daily")
    assert setup_retrace is not None
    assert setup_retrace["stage"] == "PRE-SETUP BUY"
    assert setup_retrace["fvg_status"] == "Partially Filled"

    # Bar 95: Bullish Reaction Confirmation inside FVG -> Stage 2 CONFIRMED BUY!
    candles.append(_generate_synthetic_candle(dates[95], 234.5, 239.5, 233.8, 238.5, 1_100_000))
    setup_conf = detect_liquidity_setup("LIQTEST", "Liquidity Test Ltd.", candles[:96], timeframe="daily")
    assert setup_conf is not None
    assert setup_conf["stage"] == "CONFIRMED BUY"
    assert setup_conf["status"] == "Confirmed BUY"
    assert setup_conf["stop_loss"] < 221.0
    assert setup_conf["target"] >= 290.0
    assert setup_conf["rr_ratio"] >= 2.0
    assert setup_conf["fvg_status"] == "Partially Filled"

    # Lifecycle check: promoted in-place, zero duplicate records, deduplicated alerts
    res1 = mgr.reconcile_scan("daily", [setup_conf], candle_map={"LIQTEST": candles[:96]})
    assert len(res1["new_alerts"]) == 1
    assert setup_conf["promoted_from_presetup"] is True
    assert len(mgr.active_signals) == 1

    # Re-scanning same state must NOT create duplicate alerts or duplicate records
    res2 = mgr.reconcile_scan("daily", [setup_conf], candle_map={"LIQTEST": candles[:96]})
    assert len(res2["new_alerts"]) == 0
    assert len(mgr.active_signals) == 1

    # Invalidation on stop-loss break moves record cleanly into history
    candles.append(_generate_synthetic_candle(dates[96], 235.0, 235.5, 214.0, 215.0, 1_200_000))
    mgr.reconcile_scan("daily", [], candle_map={"LIQTEST": candles[:97]})
    assert len(mgr.active_signals) == 0
    assert len(mgr.history) == 1
    assert "Invalidated" in mgr.history[0]["outcome"]


def test_liquidity_random_walk_no_confirmed_false_positives():
    """Random walk data must NOT generate spurious Stage 2 CONFIRMED BUY signals."""
    np.random.seed(123)
    dates = _build_weekday_dates(140)
    price = 250.0
    candles = []
    for d in dates:
        ret = np.random.normal(0, 0.012)
        price = price * (1.0 + ret)
        rng = price * 0.012
        candles.append(_generate_synthetic_candle(d, price - 0.5, price + rng / 2, price - rng / 2, price, 600_000))

    setup = detect_liquidity_setup("RAND_LIQ", "Random Liquid Corp", candles, timeframe="daily")
    assert setup is None or setup["stage"] != "CONFIRMED BUY"


def test_liquidity_video_cisd_and_presweep_fvg_confluence():
    """
    Tests the two specific video patterns observed in the supplied video:
      1) Reaccumulation + EQL sweep + Down-Closed Candle Break (CISD) + Post-Sweep Bullish FVG
      2) Pre-existing +FVG sitting below EQL, swept directly into the +FVG and reclaimed
    """
    dates = _build_weekday_dates(105)
    vol = 650_000

    # Case 1: Down-Closed Candle CISD + Post-Sweep FVG
    c_cisd = []
    for i in range(87):
        d = dates[i]
        if i in (20, 40):
            c_cisd.append(_generate_synthetic_candle(d, 286.0, 295.0 if i == 20 else 295.1, 284.0, 288.0, vol))
        elif i in (18, 19, 21, 22, 38, 39, 41, 42):
            c_cisd.append(_generate_synthetic_candle(d, 278.0, 283.0, 276.0, 279.0, vol))
        elif i in (30, 65):
            c_cisd.append(_generate_synthetic_candle(d, 229.0, 232.0, 225.0 if i == 30 else 225.1, 230.0, vol))
        elif i in (28, 29, 31, 32, 63, 64, 66, 67):
            c_cisd.append(_generate_synthetic_candle(d, 233.0, 236.0, 230.0, 234.0, vol))
        elif 75 <= i <= 86:
            px = 248.0 - (i - 75) * 1.4  # smooth drift down to ~232.6, green close on 86 to isolate 3-bar sweep leg
            o_px = (px - 0.3) if i >= 85 else (px + 0.5)
            c_cisd.append(_generate_synthetic_candle(d, o_px, px + 1.2, px - 0.8, px, vol))
        else:
            c_cisd.append(_generate_synthetic_candle(d, 250.0, 253.0, 248.0, 251.0, vol))

    # Consecutive down-closed red candles sweeping EQL 225.0 (CISD level = 231.0)
    c_cisd.append(_generate_synthetic_candle(dates[87], 231.0, 231.5, 227.0, 228.0, vol))
    c_cisd.append(_generate_synthetic_candle(dates[88], 228.0, 228.5, 225.5, 226.0, vol))
    c_cisd.append(_generate_synthetic_candle(dates[89], 226.0, 226.5, 221.0, 223.5, 950_000))
    # Reclaim + Displacement above CISD (231.0) + Bullish FVG [229.0, 234.0]
    c_cisd.append(_generate_synthetic_candle(dates[90], 223.8, 229.0, 223.5, 228.5, 850_000))
    c_cisd.append(_generate_synthetic_candle(dates[91], 228.5, 238.5, 228.0, 237.5, 1_300_000))
    c_cisd.append(_generate_synthetic_candle(dates[92], 237.5, 241.0, 234.0, 239.5, 900_000))
    # Retracement + Bullish Reaction in FVG
    c_cisd.append(_generate_synthetic_candle(dates[93], 238.5, 239.0, 231.0, 231.5, 620_000))
    c_cisd.append(_generate_synthetic_candle(dates[94], 231.8, 236.5, 231.2, 235.5, 1_100_000))

    res_cisd = detect_liquidity_setup("CISDTEST", "CISD Test Ltd.", c_cisd, timeframe="daily")
    assert res_cisd is not None
    assert res_cisd["stage"] == "CONFIRMED BUY"
    assert res_cisd["mss_level"] == pytest.approx(231.0, abs=0.5)
    assert res_cisd["rr_ratio"] >= 2.0

    # Case 2: Pre-Existing +FVG [220.0, 224.0] below EQL 225.0, swept into FVG & reclaimed
    c_pre = []
    for i in range(90):
        d = dates[i]
        if i in (20, 40):
            c_pre.append(_generate_synthetic_candle(d, 284.0, 290.0 if i == 20 else 290.1, 282.0, 286.0, vol))
        elif i in (18, 19, 21, 22, 38, 39, 41, 42):
            c_pre.append(_generate_synthetic_candle(d, 275.0, 280.0, 273.0, 276.0, vol))
        elif i == 68:
            c_pre.append(_generate_synthetic_candle(d, 216.0, 220.0, 215.5, 219.5, vol))
        elif i == 69:
            c_pre.append(_generate_synthetic_candle(d, 219.8, 229.0, 219.5, 228.5, 1_100_000))
        elif i == 70:
            c_pre.append(_generate_synthetic_candle(d, 228.5, 231.0, 224.0, 229.0, vol))  # +FVG [220.0, 224.0]
        elif i in (74, 85):
            c_pre.append(_generate_synthetic_candle(d, 227.5, 229.0, 225.0 if i == 74 else 225.2, 228.0, vol))
        elif i in (72, 73, 75, 76, 83, 84, 86, 87):
            c_pre.append(_generate_synthetic_candle(d, 228.5, 230.0, 226.5, 228.8, vol))
        elif i == 80:
            c_pre.append(_generate_synthetic_candle(d, 229.0, 230.5, 228.0, 229.5, vol))
        elif i >= 71:
            c_pre.append(_generate_synthetic_candle(d, 228.0, 229.2, 226.5, 228.2, vol))
        else:
            c_pre.append(_generate_synthetic_candle(d, 235.0, 238.0, 233.0, 236.0, vol))

    # Sweep below EQL 225.0 directly into +FVG [220.0, 224.0], reclaim + displace above MSS 230.5
    c_pre.append(_generate_synthetic_candle(dates[90], 226.5, 227.0, 221.5, 225.8, 950_000))
    c_pre.append(_generate_synthetic_candle(dates[91], 226.0, 232.0, 225.5, 231.2, 1_200_000))

    res_pre = detect_liquidity_setup("PREFVGTEST", "Pre-FVG Confluence Ltd.", c_pre, timeframe="daily")
    assert res_pre is not None
    assert res_pre["stage"] == "CONFIRMED BUY"
    assert "Pre-Sweep FVG" in res_pre["entry_type"]
    assert res_pre["fvg_low"] == 220.0
    assert res_pre["fvg_high"] == 224.0


# ---------------------------------------------------------------------------
# Improved Symmetrical Triangle (Bullish BUY-Only) Tests
# ---------------------------------------------------------------------------

def _build_sym_triangle_candles(
    res_start: float,
    res_slope: float,
    sup_start: float,
    sup_slope: float,
    pat_len: int = 43,
    pre_bars: int = 40,
    pre_start_price: float = 78.0,
    pre_end_price: float = 105.5,
    high_pivots: tuple = (0, 15, 28),
    low_pivots: tuple = (4, 19, 32),
    timeframe: str = "daily",
    breakout_close_offset: float = 1.5,
    breakout_vol: float = 1_800_000,
    breakout_bearish_candle: bool = False,
) -> list:
    """Builds a monotonic prior-trend + clean zig-zag converging pattern with final bar at pat_len - 1."""
    step_days = 7 if timeframe == "weekly" else 1
    dates = _build_weekday_dates(pre_bars + pat_len + 10)
    if timeframe == "weekly":
        base_d = dt.date(2023, 1, 2)
        dates = [(base_d + dt.timedelta(days=step_days * i)).strftime("%Y-%m-%d") for i in range(pre_bars + pat_len + 10)]

    candles = []
    # Monotonic pre-trend so no spurious pivots appear before the coil
    for i in range(pre_bars):
        px = pre_start_price + ((pre_end_price - pre_start_price) * (i / max(1, pre_bars - 1)))
        o = round(px - 0.3, 2)
        c = round(px + 0.3, 2)
        candles.append(_generate_synthetic_candle(dates[i], o, round(c + 0.3, 2), round(o - 0.3, 2), c, 1_000_000))

    # Build ordered pivot anchors for monotonic piecewise-linear zig-zag
    anchors = []
    for x in high_pivots:
        anchors.append((x, "H", res_start + res_slope * x))
    for x in low_pivots:
        anchors.append((x, "L", sup_start + sup_slope * x))
    anchors.sort(key=lambda a: a[0])

    half_len = max(3, (pat_len - 2) // 2)
    early_half_range = 1.9
    late_half_range = 0.65

    def _center_at_anchor(kind: str, level: float, hr: float) -> float:
        return (level - hr) if kind == "H" else (level + hr)

    # End of coil (pat_len - 2) sits cleanly near upper line without touching/breaking it
    end_coil_x = pat_len - 2
    end_upper = res_start + res_slope * end_coil_x
    end_lower = sup_start + sup_slope * end_coil_x
    pre_bo_center = min(end_upper - late_half_range - 0.35, max(end_lower + late_half_range + 0.35, end_upper - 1.1))

    anchor_centers = []
    for idx_k, (ax, akind, alevel) in enumerate(anchors):
        hr = early_half_range if ax <= half_len else late_half_range
        anchor_centers.append((ax, akind, alevel, _center_at_anchor(akind, alevel, hr), hr))
    anchor_centers.append((end_coil_x, "M", pre_bo_center, pre_bo_center, late_half_range))

    for x in range(pat_len - 1):
        d = dates[pre_bars + x]
        hr = early_half_range if x <= half_len else late_half_range
        vol = 1_200_000 if x <= half_len else 350_000

        # Find bounding anchors
        seg_idx = 0
        while seg_idx + 1 < len(anchor_centers) and x > anchor_centers[seg_idx + 1][0]:
            seg_idx += 1
        x0, k0, lvl0, c0, hr0 = anchor_centers[seg_idx]
        if seg_idx + 1 < len(anchor_centers):
            x1, k1, lvl1, c1, hr1 = anchor_centers[seg_idx + 1]
            t = 0.0 if x1 == x0 else (x - x0) / float(x1 - x0)
            center = c0 + t * (c1 - c0)
            cur_hr = hr0 + t * (hr1 - hr0)
        else:
            center = c0
            cur_hr = hr0

        # Exact pivot extremum on pivot bars
        if x == x0 and k0 == "H":
            h = round(lvl0, 2)
            l = round(h - 2.0 * cur_hr, 2)
            o = round(l + 0.6, 2)
            c = round(h - 0.6, 2)
        elif x == x0 and k0 == "L":
            l = round(lvl0, 2)
            h = round(l + 2.0 * cur_hr, 2)
            o = round(h - 0.6, 2)
            c = round(l + 0.6, 2)
        else:
            h = round(center + cur_hr, 2)
            l = round(center - cur_hr, 2)
            o = round(center - cur_hr * 0.35, 2)
            c = round(center + cur_hr * 0.35, 2)

        # Keep non-pivot closes/extremes strictly inside channel
        u_x = res_start + res_slope * x
        l_x = sup_start + sup_slope * x
        if x != x0 or k0 == "M":
            h = min(h, round(u_x - 0.2, 2))
            l = max(l, round(l_x + 0.2, 2))
        c = min(max(c, round(l_x + 0.35, 2)), round(u_x - 0.35, 2))
        o = min(max(o, round(l_x + 0.35, 2)), round(u_x - 0.35, 2))
        candles.append(_generate_synthetic_candle(d, o, max(o, c, h), min(o, c, l), c, vol))

    # Final bar (pat_len - 1)
    bx = pat_len - 1
    bd = dates[pre_bars + bx]
    u_bo = res_start + res_slope * bx
    bo_close = round(u_bo + breakout_close_offset, 2)
    if breakout_bearish_candle:
        bo_open = round(bo_close + 1.5, 2)
        bo_high = round(bo_open + 0.3, 2)
        bo_low = round(bo_close - 0.3, 2)
    elif breakout_close_offset >= 0:
        bo_open = round(u_bo - 0.25, 2)
        bo_high = round(bo_close + 0.35, 2)
        bo_low = round(bo_open - 0.25, 2)
    else:
        bo_open = round(bo_close - 0.8, 2)
        bo_high = round(bo_close + 0.25, 2)
        bo_low = round(bo_open - 0.35, 2)
    candles.append(_generate_synthetic_candle(bd, bo_open, max(bo_open, bo_close, bo_high), min(bo_open, bo_close, bo_low), bo_close, breakout_vol))
    return candles


def test_symmetrical_triangle_rejects_wedges_and_asymmetric_apex():
    """Differentiate Symmetrical Triangles from Rising Wedges, Falling Wedges, Parallel Channels & asymmetric coils."""
    from patterns.symmetrical_triangle import get_symmetrical_triangle_debug

    # 1. Rising Wedge (both upper resistance and lower support slope upward)
    rising_wedge = _build_sym_triangle_candles(res_start=106.0, res_slope=+0.08, sup_start=90.0, sup_slope=+0.24)
    assert detect_symmetrical_triangle("RISINGW", "Rising Wedge Ltd.", rising_wedge, timeframe="daily") is None
    dbg_rw = get_symmetrical_triangle_debug("RISINGW", "Rising Wedge Ltd.", rising_wedge, timeframe="daily")
    assert dbg_rw["qualified"] is False
    assert len(dbg_rw["reject_reasons"]) >= 1

    # 2. Falling Wedge (both upper resistance and lower support slope downward)
    falling_wedge = _build_sym_triangle_candles(res_start=112.0, res_slope=-0.26, sup_start=96.0, sup_slope=-0.08)
    assert detect_symmetrical_triangle("FALLINGW", "Falling Wedge Ltd.", falling_wedge, timeframe="daily") is None
    dbg_fw = get_symmetrical_triangle_debug("FALLINGW", "Falling Wedge Ltd.", falling_wedge, timeframe="daily")
    assert dbg_fw["qualified"] is False

    # 3. Parallel Channel (neither converges meaningfully)
    parallel_ch = _build_sym_triangle_candles(res_start=109.0, res_slope=-0.10, sup_start=91.0, sup_slope=-0.10)
    assert detect_symmetrical_triangle("PARALLEL", "Parallel Channel Ltd.", parallel_ch, timeframe="daily") is None

    # 4. Asymmetric Wedge-like Apex (apex aligns far below midpoint: ratio ~ 0.125 < 0.18)
    asym_coil = _build_sym_triangle_candles(res_start=112.0, res_slope=-0.35, sup_start=90.0, sup_slope=+0.05)
    assert detect_symmetrical_triangle("ASYMCOIL", "Asymmetric Coil Ltd.", asym_coil, timeframe="daily") is None


def test_symmetrical_triangle_rejects_random_or_disjoint_touches():
    """Reject two-random-point illusions, disjoint swing clusters, and interior pivot breakouts."""
    # Case 1: Disjoint pivots (all swing highs in first half, all swing lows in second half)
    disjoint = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        high_pivots=(0, 5, 10),
        low_pivots=(22, 27, 32),
    )
    assert detect_symmetrical_triangle("DISJOINT", "Disjoint Touches Ltd.", disjoint, timeframe="daily") is None

    # Case 2: Clustered tight highs spanning < 25% of pattern width
    clustered = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        high_pivots=(0, 4, 8),
        low_pivots=(6, 18, 32),
    )
    assert detect_symmetrical_triangle("CLUSTER", "Clustered Pivots Ltd.", clustered, timeframe="daily") is None

    # Case 3: Inconsistent rogue high violating interior upper bound mid-pattern
    noisy = _build_sym_triangle_candles(res_start=110.0, res_slope=-0.18, sup_start=90.0, sup_slope=+0.18)
    d_noisy, o_noisy, _, l_noisy, c_noisy, v_noisy = noisy[40 + 23]
    noisy[40 + 23] = _generate_synthetic_candle(d_noisy, o_noisy, 114.5, l_noisy, c_noisy, v_noisy)
    assert detect_symmetrical_triangle("NOISYINT", "Noisy Interior Ltd.", noisy, timeframe="daily") is None


def test_symmetrical_triangle_bullish_only_and_invalidation():
    """Strict Bullish BUY-only: downside breakdown only invalidates; steep downtrend bear flags rejected."""
    # Case 1: Valid coil that breaks DOWN below ascending lower support on final candle
    breakdown = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=-1.0,
    )
    d_last = breakdown[-1][0]
    lower_at_end = 90.0 + 0.18 * 42
    breakdown[-1] = _generate_synthetic_candle(d_last, lower_at_end + 0.8, lower_at_end + 1.0, lower_at_end - 4.0, lower_at_end - 3.5, 2_200_000)
    res_down = detect_symmetrical_triangle("DOWNINV", "Breakdown Invalidate Ltd.", breakdown, timeframe="daily")
    assert res_down is None

    # Case 2: Short coil (< 35 bars) forming immediately after a steep crash (> 25% drop from pre_high)
    bear_collapse = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.28,
        sup_start=90.0,
        sup_slope=+0.28,
        pat_len=28,
        pre_bars=40,
        pre_start_price=160.0,
        pre_end_price=104.0,
        high_pivots=(0, 9, 18),
        low_pivots=(4, 13, 21),
    )
    res_bear = detect_symmetrical_triangle("BEARFLAG", "Bear Collapse Ltd.", bear_collapse, timeframe="daily")
    assert res_bear is None


def test_symmetrical_triangle_stages_and_retest_confirmation():
    """Verify Watch ('Forming'), Red-Breakout rejection, Confirmed Breakout, and strict Retest Entry rules."""
    from patterns.config import SYM_RETEST_LOOKBACK_MIN, SYM_RETEST_LOOKBACK_MAX, SYM_BREAKOUT_PRICE_BUFFER

    # Stage 1: Bullish Breakout Watch (Forming near upper resistance, NOT a BUY signal)
    watch_candles = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=-0.85,
        breakout_vol=400_000,
    )
    res_watch = detect_symmetrical_triangle("WATCHSYM", "Watch Stage Ltd.", watch_candles, timeframe="daily")
    assert res_watch is not None
    assert res_watch["status"] == "Forming"
    assert res_watch["development_stage"] == "Bullish Breakout Watch"
    assert res_watch["direction"] == "BULLISH_BUY_ONLY"

    # Stage 2: Bearish/red candle closing above resistance must NOT generate Confirmed Breakout
    red_bo = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=+1.5,
        breakout_vol=1_800_000,
        breakout_bearish_candle=True,
    )
    assert detect_symmetrical_triangle("REDBO", "Red Candle Breakout Ltd.", red_bo, timeframe="daily") is None

    # Stage 3: Valid Completed Bullish Candle Breakout
    bull_bo = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=+1.5,
        breakout_vol=1_800_000,
    )
    res_bo = detect_symmetrical_triangle("BULLBO", "Bullish Breakout Ltd.", bull_bo, timeframe="daily")
    assert res_bo is not None
    assert res_bo["status"] == "Confirmed Breakout"
    assert res_bo["development_stage"] == "Confirmed Bullish Breakout"
    assert res_bo["direction"] == "BULLISH_BUY_ONLY"

    # Stage 4: Retest scenarios (breakout at idx 42, then pullback r_offset bars)
    r_offset = min(max(3, SYM_RETEST_LOOKBACK_MIN), SYM_RETEST_LOOKBACK_MAX)
    prior_upper = 110.0 - 0.18 * 42
    bo_gain = max(2.6, prior_upper * (SYM_BREAKOUT_PRICE_BUFFER + 0.02))
    base_bo = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=bo_gain,
        breakout_vol=1_800_000,
    )
    last_bar_x = 42 + r_offset
    upper_at_retest_end = 110.0 - 0.18 * last_bar_x
    extra_dates = _build_weekday_dates(len(base_bo) + r_offset + 5)[-r_offset:]

    # Intermediate gentle pullback bars holding above former resistance
    pullback_mid = []
    for k in range(r_offset - 1):
        step_x = 43 + k
        u_k = 110.0 - 0.18 * step_x
        c_k = round(u_k + 0.9 - 0.25 * k, 2)
        pullback_mid.append(
            _generate_synthetic_candle(extra_dates[k], round(c_k + 0.35, 2), round(c_k + 0.55, 2), round(u_k + 0.25, 2), c_k, 450_000)
        )

    # 4A: Retest holding support cleanly + strong green reaction -> Retest Entry
    retest_valid = list(base_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(
            extra_dates[-1],
            round(upper_at_retest_end + 0.25, 2),
            round(upper_at_retest_end + 1.55, 2),
            round(upper_at_retest_end + 0.05, 2),
            round(upper_at_retest_end + 1.40, 2),
            600_000,
        )
    ]
    res_rt = detect_symmetrical_triangle("RETESTGOOD", "Retest Bounce Ltd.", retest_valid, timeframe="daily")
    assert res_rt is not None
    assert res_rt["status"] == "Retest Entry"
    assert res_rt["development_stage"] == "Bullish Breakout Retest"
    assert res_rt["direction"] == "BULLISH_BUY_ONLY"

    # 4B: Retest alone with weak red candle (no bullish rejection/continuation) -> rejected
    retest_weak = list(base_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(
            extra_dates[-1],
            round(upper_at_retest_end + 0.95, 2),
            round(upper_at_retest_end + 1.05, 2),
            round(upper_at_retest_end + 0.15, 2),
            round(upper_at_retest_end + 0.20, 2),
            600_000,
        )
    ]
    assert detect_symmetrical_triangle("RETESTWEAK", "Retest No Reaction Ltd.", retest_weak, timeframe="daily") is None

    # 4C: Failed retest plunging deep back inside triangle -> rejected
    retest_failed = list(base_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(
            extra_dates[-1],
            round(upper_at_retest_end + 0.4, 2),
            round(upper_at_retest_end + 1.2, 2),
            round(upper_at_retest_end - 4.0, 2),
            round(upper_at_retest_end + 1.0, 2),
            600_000,
        )
    ]
    assert detect_symmetrical_triangle("RETESTFAIL", "Failed Retest Ltd.", retest_failed, timeframe="daily") is None

    # 4D: Retest after low-volume breakout (no volume confirmation) -> rejected
    low_vol_bo = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=bo_gain,
        breakout_vol=220_000,
    )
    retest_low_vol = list(low_vol_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(
            extra_dates[-1],
            round(upper_at_retest_end + 0.25, 2),
            round(upper_at_retest_end + 1.55, 2),
            round(upper_at_retest_end + 0.05, 2),
            round(upper_at_retest_end + 1.40, 2),
            600_000,
        )
    ]
    assert detect_symmetrical_triangle("RETESTLV", "Low Vol Retest Ltd.", retest_low_vol, timeframe="daily") is None


def test_symmetrical_triangle_weekly_and_math_preservation():
    """Ensure Weekly Symmetrical Triangle detection works and preserves all existing mathematical formulas."""
    from patterns.config import SYM_MIN_WEEKLY_BARS, SYM_MAX_WEEKLY_BARS

    w_len = max(28, min(SYM_MAX_WEEKLY_BARS - 2, SYM_MIN_WEEKLY_BARS + 8))
    w_res_slope = -7.56 / max(1, w_len - 1)
    w_sup_slope = +7.56 / max(1, w_len - 1)
    w_h1 = max(7, int(round(w_len * 0.32)))
    w_h2 = max(w_h1 + 6, int(round(w_len * 0.64)))
    w_l0 = 4
    w_l1 = max(w_h1 + 3, int(round(w_len * 0.46)))
    w_l2 = min(w_len - 5, max(w_h2 + 3, int(round(w_len * 0.78))))

    weekly_candles = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=w_res_slope,
        sup_start=90.0,
        sup_slope=w_sup_slope,
        pat_len=w_len,
        pre_bars=25,
        pre_start_price=78.0,
        pre_end_price=106.0,
        high_pivots=(0, w_h1, w_h2),
        low_pivots=(w_l0, w_l1, w_l2),
        timeframe="weekly",
        breakout_close_offset=+1.1,
        breakout_vol=1_800_000,
    )
    res_w = detect_symmetrical_triangle("WEEKSYM", "Weekly Sym Triangle Ltd.", weekly_candles, timeframe="weekly")
    assert res_w is not None
    assert res_w["timeframe"] == "Weekly"
    assert res_w["status"] == "Confirmed Breakout"
    assert res_w["direction"] == "BULLISH_BUY_ONLY"

    # Verify preserved formulas: target = entry + base_height, rr_ratio = (target - entry) / (entry - stop_loss)
    expected_entry = round(float(weekly_candles[-1][4]), 2)
    assert res_w["buy_price"] == expected_entry
    assert res_w["stop_loss"] < res_w["buy_price"]
    assert res_w["target"] == pytest.approx(round(res_w["buy_price"] + res_w["base_height"], 2), abs=0.01)
    expected_rr = round((res_w["target"] - res_w["buy_price"]) / (res_w["buy_price"] - res_w["stop_loss"]), 2)
    assert res_w["rr_ratio"] == pytest.approx(expected_rr, abs=0.01)
    assert res_w["rr_ratio"] >= 2.0
    assert 72 <= res_w["confidence"] <= 98
    assert 0.18 <= res_w["apex_midpoint_ratio"] <= 0.82


def test_symmetrical_triangle_body_anchors_and_bear_bounce_rejection():
    """
    Verify Symmetrical Triangle draws strictly from candle bodies (ignoring wicks)
    and rejects falling-44-MA downtrend crash/V-bottom bear bounces.
    """
    # 1. Body-anchored trendlines vs prominent wicks
    wicky = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=+1.5,
        breakout_vol=1_800_000,
    )
    # _build_sym_triangle_candles places body high at (lvl0 - 0.6) and body low at (lvl0 + 0.6);
    # amplify wicks on pivot bars inside allowed spike envelope (+1.8 above body / -1.8 below body)
    first_h_idx = 40 + 0
    d0, o0, h0, l0, c0, v0 = wicky[first_h_idx]
    body_hi_0 = max(o0, c0)
    wicky[first_h_idx] = _generate_synthetic_candle(d0, o0, body_hi_0 + 1.8, l0, c0, v0)

    first_l_idx = 40 + 4
    dl, ol, hl, ll, cl, vl = wicky[first_l_idx]
    body_lo_0 = min(ol, cl)
    wicky[first_l_idx] = _generate_synthetic_candle(dl, ol, hl, body_lo_0 - 1.8, cl, vl)

    res_body = detect_symmetrical_triangle("SYMBODY", "Body Anchor Symm Ltd.", wicky, timeframe="daily")
    assert res_body is not None
    assert res_body["status"] == "Confirmed Breakout"
    # Upper and lower anchors must sit on candle body (~109.4 and ~91.32), NOT extreme wicks (~111.2 and ~89.52)
    assert res_body["upper_touches"][0]["price"] == pytest.approx(body_hi_0, abs=0.25)
    assert res_body["upper_line_points"][0]["value"] == pytest.approx(body_hi_0, abs=0.4)
    assert res_body["lower_touches"][0]["price"] == pytest.approx(body_lo_0, abs=0.25)
    assert res_body["lower_line_points"][0]["value"] == pytest.approx(body_lo_0, abs=0.4)

    # 2. Long downtrend crash + V-bottom bear bounce even when coil spans >= 38 bars -> MUST reject
    bear_bounce = _build_sym_triangle_candles(
        res_start=106.0,
        res_slope=-0.16,
        sup_start=86.0,
        sup_slope=+0.20,
        pat_len=43,
        pre_bars=45,
        pre_start_price=155.0,
        pre_end_price=92.0,
        breakout_close_offset=-0.5,
    )
    assert detect_symmetrical_triangle("BEARVBOT", "Bear Bounce VBottom Ltd.", bear_bounce, timeframe="daily") is None


def test_symmetrical_triangle_ignores_internal_minor_swings():
    """Real NSE consolidations often contain minor interior bounces; boundary selection still detects clean outer body structure."""
    sym_c = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        pat_len=43,
        breakout_close_offset=+1.5,
        breakout_vol=1_800_000,
    )
    # Force minor interior peak at x=10 (well inside upper body boundary; adjacent bars strictly lower)
    for ox, hi, lo in [(8, 99.0, 95.0), (9, 100.2, 96.2), (10, 101.5, 97.5), (11, 99.8, 95.8), (12, 99.4, 95.4)]:
        dx, _, _, _, _, vx = sym_c[40 + ox]
        sym_c[40 + ox] = _generate_synthetic_candle(dx, hi - 1.2, hi, lo, hi - 0.5, vx)

    res_sym = detect_symmetrical_triangle("SYMINT", "Symm Internal Swing Ltd.", sym_c, timeframe="daily")
    assert res_sym is not None
    assert res_sym["status"] == "Confirmed Breakout"
    assert res_sym["direction"] == "BULLISH_BUY_ONLY"


# ═══════════════════════════════════════════════════════════════════════════
# 8. 52-WEEK HIGH SCANNER TESTS (DAILY & WEEKLY)
# ═══════════════════════════════════════════════════════════════════════════
def test_high_52w_daily_and_weekly():
    """Verifies 52-Week High Breakout, Near 52W High (Forming), and below-band rejection."""
    from patterns.high_52w import detect_high_52w, get_high_52w_debug

    dates = _build_weekday_dates(160)
    base = []
    for i in range(159):
        if i == 80:
            base.append(_generate_synthetic_candle(dates[i], 192.0, 200.0, 188.0, 196.0, 150_000))
        else:
            px = 145.0 + (i * 0.3)
            base.append(_generate_synthetic_candle(dates[i], px - 1.0, px + 2.0, px - 2.0, px, 120_000))

    # Case 1: Daily 52W High Breakout (Close > prior 52W high 200.0)
    bo_daily = list(base) + [
        _generate_synthetic_candle(dates[159], 199.0, 206.0, 198.5, 205.0, 350_000)
    ]
    res_bo = detect_high_52w("H52BO", "52W Breakout Ltd.", bo_daily, timeframe="daily")
    assert res_bo is not None
    assert res_bo["status"] == "52W High Breakout"
    assert res_bo["is_confirmed"] is True
    assert res_bo["high_52w"] == 206.0
    assert res_bo["prior_52w_high"] == 200.0
    assert res_bo["distance_pct"] == pytest.approx(2.5, abs=0.05)
    assert len(res_bo["upper_line_points"]) == 2

    # Case 2: Near 52W High Forming (within 4% below 200.0)
    near_daily = list(base) + [
        _generate_synthetic_candle(dates[159], 194.0, 197.0, 193.5, 196.0, 180_000)
    ]
    res_near = detect_high_52w("H52NEAR", "52W Near Ltd.", near_daily, timeframe="daily")
    assert res_near is not None
    assert res_near["status"] == "Near 52W High"
    assert res_near["is_confirmed"] is False

    # Case 3: Too far below 52W High -> rejected
    far_daily = list(base) + [
        _generate_synthetic_candle(dates[159], 184.0, 186.0, 183.0, 185.0, 150_000)
    ]
    assert detect_high_52w("H52FAR", "52W Far Ltd.", far_daily, timeframe="daily") is None
    dbg = get_high_52w_debug("H52FAR", "52W Far Ltd.", far_daily, timeframe="daily")
    assert dbg["qualified"] is False
    assert len(dbg["reject_reasons"]) >= 1

    # Case 4: Weekly 52W High Breakout
    w_base_d = dt.date(2024, 1, 5)
    w_dates = [(w_base_d + dt.timedelta(days=7 * i)).isoformat() for i in range(40)]
    w_candles = []
    for i in range(39):
        if i == 20:
            w_candles.append(_generate_synthetic_candle(w_dates[i], 288.0, 300.0, 282.0, 294.0, 600_000))
        else:
            px = 230.0 + i * 1.5
            w_candles.append(_generate_synthetic_candle(w_dates[i], px - 2.0, px + 3.0, px - 3.0, px, 500_000))
    w_candles.append(_generate_synthetic_candle(w_dates[39], 298.0, 310.0, 297.0, 308.0, 900_000))
    res_w = detect_high_52w("H52WK", "Weekly 52W Ltd.", w_candles, timeframe="weekly")
    assert res_w is not None
    assert res_w["timeframe"] == "Weekly"
    assert res_w["status"] == "52W High Breakout"


# ═══════════════════════════════════════════════════════════════════════════
# 9. CUP & HANDLE SCANNER TESTS (DAILY & WEEKLY, TEXTBOOK U-SHAPE)
# ═══════════════════════════════════════════════════════════════════════════
def _build_cup_and_handle_candles(
    timeframe: str = "daily",
    v_shape: bool = False,
    deep_handle: bool = False,
    with_breakout: bool = False,
) -> list:
    is_w = (timeframe == "weekly")
    step_days = 7 if is_w else 1
    base_d = dt.date(2024, 1, 5)

    pre_bars = 16 if is_w else 35
    cup_bars = 16 if is_w else 34
    handle_bars = 4 if is_w else 7
    total_bars = pre_bars + cup_bars + handle_bars + 5
    dates = [(base_d + dt.timedelta(days=step_days * i)).isoformat() for i in range(total_bars)]

    candles = []
    # 1. Prior uptrend climbing monotonically from 70.0 to 100.0 (Left Rim)
    for i in range(pre_bars):
        px = 70.0 + (28.5 * i / max(1, pre_bars - 1))
        candles.append(_generate_synthetic_candle(dates[i], px - 0.5, px + 0.7, px - 0.8, px, 130_000))

    # Left Rim peak (confirmed body swing high at 100.0)
    left_rim_idx = pre_bars
    candles.append(_generate_synthetic_candle(dates[left_rim_idx], 98.8, 100.4, 98.4, 100.0, 160_000))

    # 2. Cup interior (k = 1 .. cup_bars - 1)
    mid_k = cup_bars / 2.0
    for k in range(1, cup_bars):
        d = dates[left_rim_idx + k]
        t = abs(k - mid_k) / mid_k
        if v_shape:
            # Sharp V-spike plunging rapidly to 80.0 right at center with minimal bottom rounding
            px = 80.0 + 20.0 * (t ** 0.35)
            vol = 150_000
        else:
            # Smooth U-shaped flat/rounded bowl (t^4 spends long time near floor 80.0)
            px = 80.0 + 20.0 * (t ** 4)
            vol = 135_000 if k < mid_k else 175_000
        candles.append(_generate_synthetic_candle(d, px - 0.35, px + 0.65, px - 0.65, px + 0.15, vol))

    # Right Rim peak (confirmed body swing high at 99.8, matching Left Rim)
    right_rim_idx = left_rim_idx + cup_bars
    candles.append(_generate_synthetic_candle(dates[right_rim_idx], 98.6, 100.2, 98.2, 99.8, 185_000))

    # 3. Shallow Handle pullback with volume contraction
    for h in range(1, handle_bars + 1):
        d = dates[right_rim_idx + h]
        if deep_handle:
            # Deep handle pulling below upper 38% of cup (< 92.4)
            px = 98.5 - (12.0 * h / handle_bars)
        else:
            # Gentle downward drift in upper 20% (98.8 -> 97.4 -> 98.0)
            px = 98.6 - 0.45 * min(h, 4) + (0.3 * max(0, h - 4))
        candles.append(_generate_synthetic_candle(d, px + 0.25, px + 0.55, px - 0.55, px, 82_000))

    # 4. Optional high-volume Breakout bar above 100.0 rim
    if with_breakout:
        d_bo = dates[right_rim_idx + handle_bars + 1]
        candles.append(_generate_synthetic_candle(d_bo, 98.9, 103.2, 98.7, 102.6, 320_000))

    return candles


def test_cup_and_handle_daily_and_weekly():
    """Verifies U-shaped Daily & Weekly Cup & Handle detection and V-bottom / deep-handle rejections."""
    # 1. Daily Forming Cup & Handle
    d_form = _build_cup_and_handle_candles(timeframe="daily", with_breakout=False)
    res_form = detect_cup_and_handle("CUPFORM", "Cup Forming Ltd.", d_form, timeframe="daily")
    assert res_form is not None
    assert res_form["pattern"] == "Cup & Handle"
    assert res_form["status"] == "Cup & Handle Forming"
    assert res_form["is_confirmed"] is False
    assert res_form["rim_level"] == pytest.approx(100.0, abs=0.5)
    assert 10.0 <= res_form["cup_depth_pct"] <= 36.0
    assert res_form["handle_depth_pct"] <= 12.0
    assert len(res_form["upper_line_points"]) == 2
    assert len(res_form["lower_line_points"]) >= 5  # Multi-point U-curve points preserved

    # 2. Daily Confirmed Cup & Handle Breakout
    d_bo = _build_cup_and_handle_candles(timeframe="daily", with_breakout=True)
    res_bo = detect_cup_and_handle("CUPBO", "Cup Breakout Ltd.", d_bo, timeframe="daily")
    assert res_bo is not None
    assert res_bo["status"] == "Cup & Handle Breakout"
    assert res_bo["is_confirmed"] is True
    assert res_bo["vol_ratio"] >= 1.35

    # 3. Sharp V-Bottom MUST be rejected (not a rounded U cup)
    d_v = _build_cup_and_handle_candles(timeframe="daily", v_shape=True, with_breakout=False)
    assert detect_cup_and_handle("CUPVSHP", "Sharp V Bottom Ltd.", d_v, timeframe="daily") is None
    dbg_v = get_cup_and_handle_debug("CUPVSHP", "Sharp V Bottom Ltd.", d_v, timeframe="daily")
    assert dbg_v["qualified"] is False
    assert len(dbg_v["reject_reasons"]) >= 1

    # 4. Deep Handle plunging into lower half of cup MUST be rejected
    d_deep = _build_cup_and_handle_candles(timeframe="daily", deep_handle=True, with_breakout=False)
    assert detect_cup_and_handle("CUPDEEP", "Deep Handle Ltd.", d_deep, timeframe="daily") is None

    # 5. Weekly Cup & Handle Breakout
    w_bo = _build_cup_and_handle_candles(timeframe="weekly", with_breakout=True)
    res_w = detect_cup_and_handle("CUPWK", "Weekly Cup Ltd.", w_bo, timeframe="weekly")
    assert res_w is not None
    assert res_w["timeframe"] == "Weekly"
    assert res_w["status"] == "Cup & Handle Breakout"
    assert res_w["is_confirmed"] is True


def test_44ma_without_rising_and_green_filters():
    """Verifies 44 MA evaluation works without requiring Rising MA or Green Candle filters."""
    dates = _build_weekday_dates(60)
    # Flat/slightly drifting stock with a red candle inside [-1%, +3%] of 44 MA
    candles = []
    for i in range(59):
        px = 110.0 - (i * 0.05)
        candles.append(_generate_synthetic_candle(dates[i], px + 0.3, px + 1.0, px - 1.0, px, 250_000))
    # Final candle is red (close < open) and slightly above MA44 (~108.5)
    candles.append(_generate_synthetic_candle(dates[59], 109.8, 110.2, 108.2, 108.9, 250_000))

    res_no_filter = evaluate_44ma_stock(
        "MA44NOFLT",
        "44MA Unfiltered Ltd.",
        daily_candles=candles,
        weekly_candles=None,
        min_weekly_vol=100_000,
        rising_only=False,
        green_only=False,
    )
    assert res_no_filter is not None
    assert res_no_filter["timeframe"] == "Daily"
    assert -1.0 <= res_no_filter["distance_pct"] <= 3.0


# ═══════════════════════════════════════════════════════════════════════════
# 10. UPTREND PAUSE SCANNER TESTS (DAILY & WEEKLY, STRICT UPTREND FILTER)
# ═══════════════════════════════════════════════════════════════════════════
def test_uptrend_pause_daily_and_weekly_strict():
    """
    Verifies Uptrend Pause detection on Daily & Weekly:
      - Passes established uptrend + 2-3 consecutive Doji/small-body narrow pause bars
      - Strictly rejects sideways, bearish, downtrending, and wide-bar stocks
    """
    from patterns.uptrend_pause import detect_uptrend_pause, get_uptrend_pause_debug

    dates = _build_weekday_dates(80)

    # 1. Daily Established Uptrend (67 bars climbing 100 -> 153.3)
    up_base = []
    for i in range(67):
        px = 100.0 + i * 0.80
        up_base.append(_generate_synthetic_candle(dates[i], px - 0.5, px + 1.1, px - 1.1, px + 0.5, 200_000))

    # 1A. 3-Bar Narrow Doji Pause
    pause_3 = up_base + [
        _generate_synthetic_candle(dates[67], 153.3, 154.5, 152.4, 153.4, 140_000),
        _generate_synthetic_candle(dates[68], 153.5, 154.6, 152.3, 153.2, 120_000),
        _generate_synthetic_candle(dates[69], 153.2, 154.4, 152.2, 153.3, 110_000),
    ]
    res_d3 = detect_uptrend_pause("UP3D", "Uptrend 3-Bar Pause Ltd.", pause_3, timeframe="daily")
    assert res_d3 is not None
    assert res_d3["pause_bars"] == 3
    assert res_d3["doji_count"] == 3
    assert res_d3["pause_range_pct"] <= 4.0
    assert res_d3["trend_gain_pct"] >= 10.0

    # 1B. 2-Bar and 1-Bar Pauses MUST NOT qualify (minimum 3 bars required)
    pause_2 = up_base + [
        _generate_synthetic_candle(dates[67], 153.3, 154.5, 152.5, 153.4, 130_000),
        _generate_synthetic_candle(dates[68], 153.4, 154.3, 152.6, 153.8, 120_000),
    ]
    assert detect_uptrend_pause("UP2D", "Uptrend 2-Bar Pause Ltd.", pause_2, timeframe="daily") is None

    pause_1 = up_base + [
        _generate_synthetic_candle(dates[67], 153.3, 154.5, 152.5, 153.4, 130_000),
    ]
    assert detect_uptrend_pause("UP1D", "Uptrend 1-Bar Pause Ltd.", pause_1, timeframe="daily") is None

    # 2. Strict Rejections: Sideways, Downtrending, and Wide Directional Bars
    # 2A. Sideways stock with 3 Dojis -> MUST reject
    sideways = []
    for i in range(67):
        osc = 1.2 if (i % 2 == 0) else -1.2
        px = 150.0 + osc
        sideways.append(_generate_synthetic_candle(dates[i], px - 0.5, px + 1.0, px - 1.0, px + 0.3, 200_000))
    sideways += [
        _generate_synthetic_candle(dates[67], 150.2, 151.1, 149.4, 150.3, 120_000),
        _generate_synthetic_candle(dates[68], 150.3, 151.2, 149.5, 150.2, 115_000),
        _generate_synthetic_candle(dates[69], 150.2, 151.0, 149.3, 150.1, 110_000),
    ]
    assert detect_uptrend_pause("SIDEWAYS", "Sideways Stock Ltd.", sideways, timeframe="daily") is None
    dbg_sw = get_uptrend_pause_debug("SIDEWAYS", "Sideways Stock Ltd.", sideways, timeframe="daily")
    assert dbg_sw["qualified"] is False

    # 2B. Bearish / Downtrending stock with 3 Dojis -> MUST reject
    downtrend = []
    for i in range(67):
        px = 210.0 - i * 0.90
        downtrend.append(_generate_synthetic_candle(dates[i], px + 0.5, px + 1.1, px - 1.1, px - 0.5, 200_000))
    downtrend += [
        _generate_synthetic_candle(dates[67], 150.0, 151.0, 149.0, 150.1, 120_000),
        _generate_synthetic_candle(dates[68], 150.1, 150.9, 149.1, 150.0, 115_000),
        _generate_synthetic_candle(dates[69], 150.0, 150.8, 149.2, 150.1, 110_000),
    ]
    assert detect_uptrend_pause("BEAR", "Downtrend Stock Ltd.", downtrend, timeframe="daily") is None

    # 2C. Wide directional candles instead of narrow pause -> MUST reject
    wide_bars = up_base + [
        _generate_synthetic_candle(dates[67], 153.3, 159.5, 153.0, 159.0, 300_000),
        _generate_synthetic_candle(dates[68], 159.0, 166.0, 158.5, 165.0, 320_000),
        _generate_synthetic_candle(dates[69], 165.0, 172.0, 164.5, 171.0, 350_000),
    ]
    assert detect_uptrend_pause("WIDE", "Wide Candle Ltd.", wide_bars, timeframe="daily") is None

    # 3. Weekly Strategy (Same Logic on Weekly Timeframe)
    w_start = dt.date(2024, 1, 5)
    w_dates = [(w_start + dt.timedelta(days=7 * i)).isoformat() for i in range(55)]
    w_up = []
    for i in range(47):
        px = 100.0 + i * 1.80
        w_up.append(_generate_synthetic_candle(w_dates[i], px - 1.0, px + 2.2, px - 2.2, px + 1.0, 500_000))

    w_pause = w_up + [
        _generate_synthetic_candle(w_dates[47], 183.8, 186.2, 182.2, 184.0, 380_000),
        _generate_synthetic_candle(w_dates[48], 184.1, 186.5, 182.4, 183.7, 350_000),
        _generate_synthetic_candle(w_dates[49], 183.8, 186.0, 182.0, 183.9, 340_000),
    ]
    res_w = detect_uptrend_pause("UPW3", "Weekly Uptrend Pause Ltd.", w_pause, timeframe="weekly")
    assert res_w is not None
    assert res_w["timeframe"] == "Weekly"
    assert res_w["pause_bars"] == 3
    assert res_w["doji_count"] == 3

    # Weekly 2-bar pause MUST NOT qualify (< 3 bars)
    w_pause_2 = w_up + w_pause[47:49]
    assert detect_uptrend_pause("UPW2", "Weekly 2-Bar Pause Ltd.", w_pause_2, timeframe="weekly") is None

    # Weekly downtrend -> MUST reject
    w_down = []
    for i in range(47):
        px = 220.0 - i * 1.80
        w_down.append(_generate_synthetic_candle(w_dates[i], px + 1.0, px + 2.2, px - 2.2, px - 1.0, 500_000))
    w_down += [
        _generate_synthetic_candle(w_dates[47], 136.0, 138.0, 134.5, 136.2, 350_000),
        _generate_synthetic_candle(w_dates[48], 136.2, 138.2, 134.6, 136.0, 340_000),
        _generate_synthetic_candle(w_dates[49], 136.0, 137.8, 134.4, 136.1, 330_000),
    ]
    assert detect_uptrend_pause("DOWNW", "Weekly Downtrend Ltd.", w_down, timeframe="weekly") is None


# ═══════════════════════════════════════════════════════════════════════════
# 11. WEEKLY-ONLY TRENDLINE BREAKOUT TESTS (STRONG BODY ANCHORS, NO DAILY)
# ═══════════════════════════════════════════════════════════════════════════
def test_trendline_breakout_weekly_only_strong_body():
    """
    Verifies Weekly-Only Descending Trendline Breakout:
      - Strictly excludes Daily timeframe (returns None + diagnostic)
      - Draws descending trendline strictly across strong candle bodies (ignoring tall wicks)
      - Detects both Near Trendline (Forming) and Confirmed Breakout
      - Rejects weak/pin-bar wick spikes that lack strong candle bodies
    """
    w_start = dt.date(2024, 1, 5)
    w_dates = [(w_start + dt.timedelta(days=7 * i)).isoformat() for i in range(85)]

    def _tl(idx: int) -> float:
        return 400.0 - 1.5 * idx

    candles = []
    # Initial climb leading into first strong-body peak at idx=15 (tl(15) = 377.5)
    for i in range(15):
        px = 310.0 + i * 4.2
        candles.append(_generate_synthetic_candle(w_dates[i], px - 4.0, px + 3.0, px - 6.0, px, 450_000))

    # Build bars 15..77 along tl(i) = 400 - 1.5*i with strong-body peaks at 15, 38, 60 (plus tall upper wicks!)
    anchors = {15: _tl(15) + 14.5, 38: _tl(38) + 10.0, 60: _tl(60) + 8.0}
    valleys = [(15, 38, 26.5, 11.5), (38, 60, 49.0, 11.0), (60, 78, 68.5, 8.5)]

    for i in range(15, 78):
        if i in anchors:
            b_hi = _tl(i)
            b_lo = b_hi - 14.0
            candles.append(_generate_synthetic_candle(w_dates[i], b_lo, anchors[i], b_lo - 2.0, b_hi, 520_000))
        else:
            # Smooth bowl staying cleanly below trendline, climbing into bar 77 near trendline
            offset_drop = 15.0
            for s_i, e_i, mid_v, half_w in valleys:
                if s_i < i < e_i:
                    v = abs(i - mid_v) / half_w
                    offset_drop = 26.0 * (1.0 - min(1.0, v * v)) + 5.0
                    break
            c_val = _tl(i) - offset_drop
            candles.append(_generate_synthetic_candle(w_dates[i], c_val - 3.5, c_val + 2.5, c_val - 5.5, c_val, 420_000))

    # Set bar 77 (near trendline 284.5): green bar coiling within 2.5% below descending line
    candles[77] = _generate_synthetic_candle(w_dates[77], 273.0, 280.0, 271.5, 278.5, 450_000)

    # 1. Daily timeframe MUST be rejected (Weekly only)
    assert detect_trendline_breakout("TL_DAILY", "Daily Reject Ltd.", candles, timeframe="daily") is None
    dbg_daily = get_trendline_breakout_debug("TL_DAILY", "Daily Reject Ltd.", candles, timeframe="daily")
    assert dbg_daily["qualified"] is False
    assert any("weekly" in r.lower() for r in dbg_daily["reject_reasons"])

    # 2. Weekly Forming Watchlist (Near Trendline Breakout)
    res_form = detect_trendline_breakout("TLFORM", "Weekly TL Forming Ltd.", candles, timeframe="weekly")
    assert res_form is not None
    assert res_form["timeframe"] == "Weekly"
    assert res_form["status"] == "Near Trendline"
    assert res_form["is_confirmed"] is False
    assert res_form["touches"] == 3
    # Must anchor strictly to strong body 377.5, NOT wick high 392.0!
    assert res_form["upper_line_points"][0]["value"] == pytest.approx(377.5, abs=0.5)
    assert res_form["upper_touches"][0]["price"] == pytest.approx(377.5, abs=0.5)

    # 3. Weekly Confirmed Breakout on bar 78 (tl(78) = 283.0)
    bo_candles = list(candles) + [
        _generate_synthetic_candle(w_dates[78], 278.5, 298.0, 277.0, 295.0, 900_000)
    ]
    res_bo = detect_trendline_breakout("TLBO", "Weekly TL Breakout Ltd.", bo_candles, timeframe="weekly")
    assert res_bo is not None
    assert res_bo["timeframe"] == "Weekly"
    assert res_bo["status"] == "Trendline Breakout"
    assert res_bo["is_confirmed"] is True
    assert res_bo["touches"] == 3
    assert res_bo["upper_line_points"][0]["value"] == pytest.approx(377.5, abs=0.5)
    assert len(res_bo["markers"]) == 1

    # 4. Weak pin-bar / thin-doji wick spikes at all anchor peaks (no strong bodies) -> MUST reject
    weak_candles = list(bo_candles)
    for idx in (15, 38, 60):
        b_hi = _tl(idx)
        weak_candles[idx] = _generate_synthetic_candle(w_dates[idx], b_hi - 0.8, b_hi + 22.0, b_hi - 18.0, b_hi, 520_000)
    assert detect_trendline_breakout("TLWEAK", "Weak Wick Anchor Ltd.", weak_candles, timeframe="weekly") is None


# ═══════════════════════════════════════════════════════════════════════════
# 12. 1H & 4H INTRADAY LIQUIDITY SCANNER TESTS
# ═══════════════════════════════════════════════════════════════════════════

def _build_nse_intraday_timestamps(num_days: int, slots: tuple, start: dt.date = dt.date(2024, 1, 1)) -> list:
    timestamps = []
    for d in _build_weekday_dates(num_days, start=start):
        for hhmm in slots:
            timestamps.append(f"{d} {hhmm}")
    return timestamps


def _aggregate_daily_from_intraday(intraday_candles: list) -> list:
    daily = []
    cur_day = None
    o = h = l = c = v = 0.0
    for row in intraday_candles:
        day_str = str(row[0])[:10]
        if day_str != cur_day:
            if cur_day is not None:
                daily.append([cur_day, o, h, l, c, v])
            cur_day = day_str
            o, h, l, c, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
        else:
            h = max(h, float(row[2]))
            l = min(l, float(row[3]))
            c = float(row[4])
            v += float(row[5])
    if cur_day is not None:
        daily.append([cur_day, o, h, l, c, v])
    return daily


def _build_96bar_liquidity_sequence(timestamps: list, bar_vol: float, sweep_vol: float, fvg_vol: float) -> list:
    """Builds the 96-bar EQL-sweep -> Displacement+MSS+FVG -> Confirmed BUY sequence over given timestamps."""
    candles = []
    for i in range(90):
        t = timestamps[i]
        if i in (25, 45):
            h = 290.0 if i == 25 else 290.1
            candles.append(_generate_synthetic_candle(t, 282.0, h, 280.0, 286.0, bar_vol))
        elif i in (23, 24, 26, 27, 43, 44, 46, 47):
            candles.append(_generate_synthetic_candle(t, 275.0, 281.0, 272.0, 277.0, bar_vol))
        elif i in (35, 70):
            lo = 225.0 if i == 35 else 225.2
            candles.append(_generate_synthetic_candle(t, 229.0, 232.0, lo, 230.0, bar_vol))
        elif i in (33, 34, 36, 37, 68, 69, 71, 72):
            candles.append(_generate_synthetic_candle(t, 233.0, 236.0, 229.5, 234.0, bar_vol))
        elif i == 80:
            candles.append(_generate_synthetic_candle(t, 236.0, 240.0, 235.0, 238.0, bar_vol))
        elif i in (78, 79, 81, 82):
            candles.append(_generate_synthetic_candle(t, 233.0, 236.0, 231.0, 234.0, bar_vol))
        elif 83 <= i <= 89:
            px = 234.0 - (i - 83) * 0.9
            candles.append(_generate_synthetic_candle(t, px + 0.6, px + 1.4, px - 0.8, px, bar_vol))
        else:
            candles.append(_generate_synthetic_candle(t, 246.0, 250.0, 243.0, 247.0, bar_vol))

    # Bar 90: SSL sweep below 225.0 and reclaim
    candles.append(_generate_synthetic_candle(timestamps[90], 228.0, 229.0, 221.0, 226.5, sweep_vol))
    # Bars 91-93: Displacement + Bullish MSS (> 240.0) + FVG [231.0, 237.0]
    candles.append(_generate_synthetic_candle(timestamps[91], 226.5, 231.0, 226.0, 230.0, bar_vol * 1.2))
    candles.append(_generate_synthetic_candle(timestamps[92], 230.2, 241.5, 229.8, 240.8, fvg_vol))
    candles.append(_generate_synthetic_candle(timestamps[93], 240.8, 244.0, 237.0, 243.0, bar_vol * 1.3))
    # Bar 94: Retrace into FVG
    candles.append(_generate_synthetic_candle(timestamps[94], 242.0, 242.5, 233.5, 234.2, bar_vol))
    # Bar 95: Bullish confirmation inside FVG
    candles.append(_generate_synthetic_candle(timestamps[95], 234.5, 239.5, 233.8, 238.5, fvg_vol))
    return candles


def test_liquidity_1h_and_4h_intraday():
    """
    Verifies NSE 1H -> 4H session resampling plus 1H and 4H Liquidity Scanner detection,
    intraday timestamp preservation ("YYYY-MM-DD HH:MM"), and HTF context labels.
    """
    # 1. Verify resample_to_4h splits NSE session into [09:15..12:15] and [13:15..15:15]
    sample_1h = [
        ["2024-01-02 09:15", 100.0, 104.0, 99.0, 102.0, 10_000],
        ["2024-01-02 10:15", 102.0, 106.0, 101.0, 103.5, 12_000],
        ["2024-01-02 11:15", 103.5, 105.0, 100.5, 104.0, 8_000],
        ["2024-01-02 12:15", 104.0, 107.0, 103.0, 105.5, 11_000],
        ["2024-01-02 13:15", 105.5, 109.0, 104.5, 108.0, 15_000],
        ["2024-01-02 14:15", 108.0, 110.5, 107.0, 109.0, 9_000],
        ["2024-01-02 15:15", 109.0, 111.0, 108.0, 110.2, 16_000],
    ]
    sample_4h = resample_to_4h(sample_1h)
    assert len(sample_4h) == 2
    assert sample_4h[0] == ["2024-01-02 09:15", 100.0, 107.0, 99.0, 105.5, 41_000.0]
    assert sample_4h[1] == ["2024-01-02 13:15", 105.5, 111.0, 104.5, 110.2, 40_000.0]

    # 2. 1H Liquidity Setup with 4H HTF confluence (24 NSE trading days -> 168 hourly bars)
    nse_1h_slots = ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15")
    ts_1h = _build_nse_intraday_timestamps(24, nse_1h_slots)
    prefix_1h = [
        _generate_synthetic_candle(t, 246.0, 249.5, 243.5, 247.0, 120_000)
        for t in ts_1h[:72]
    ]
    seq_1h = _build_96bar_liquidity_sequence(ts_1h[72:168], bar_vol=120_000, sweep_vol=220_000, fvg_vol=280_000)
    h1_candles = prefix_1h + seq_1h
    h4_htf_from_1h = resample_to_4h(h1_candles)
    daily_filter_1h = _aggregate_daily_from_intraday(h1_candles)

    setup_1h = detect_liquidity_setup(
        "LIQ1H",
        "Hourly Liquidity Ltd.",
        h1_candles,
        htf_candles=h4_htf_from_1h,
        timeframe="1h",
        daily_candles_for_filter=daily_filter_1h,
    )
    assert setup_1h is not None
    assert setup_1h["timeframe"] == "1H"
    assert setup_1h["stage"] == "CONFIRMED BUY"
    assert setup_1h["status"] == "Confirmed BUY"
    assert len(setup_1h["sweep_date"]) == 16 and ":" in setup_1h["sweep_date"]
    assert len(setup_1h["reclaim_date"]) == 16 and ":" in setup_1h["reclaim_date"]
    assert len(setup_1h["mss_date"]) == 16 and ":" in setup_1h["mss_date"]
    assert len(setup_1h["fvg_date"]) == 16 and ":" in setup_1h["fvg_date"]
    assert all(len(str(m["time"])) == 16 and ":" in str(m["time"]) for m in setup_1h["markers"])
    assert setup_1h["htf_timeframe"] == "4H"
    assert "4H Range" in setup_1h["htf_context"]

    ok_1h, _, _ = passes_liquidity_filter(h1_candles, timeframe="1h")
    assert ok_1h is True

    mgr = LiquiditySignalManager(persist=False)
    rec = mgr.reconcile_scan("1h", [setup_1h], candle_map={"LIQ1H": h1_candles})
    assert len(rec["new_alerts"]) == 1
    assert len(mgr.active_signals) == 1
    assert list(mgr.active_signals.values())[0]["timeframe"] == "1H"

    # 3. 4H Liquidity Setup with Daily HTF confluence (53 NSE days -> 106 4H bars)
    nse_4h_slots = ("09:15", "13:15")
    ts_4h = _build_nse_intraday_timestamps(53, nse_4h_slots)
    prefix_4h = [
        _generate_synthetic_candle(t, 246.0, 249.5, 243.5, 247.0, 350_000)
        for t in ts_4h[:10]
    ]
    seq_4h = _build_96bar_liquidity_sequence(ts_4h[10:106], bar_vol=350_000, sweep_vol=550_000, fvg_vol=750_000)
    h4_candles = prefix_4h + seq_4h
    daily_htf_from_4h = _aggregate_daily_from_intraday(h4_candles)

    setup_4h = detect_liquidity_setup(
        "LIQ4H",
        "FourHour Liquidity Ltd.",
        h4_candles,
        htf_candles=daily_htf_from_4h,
        timeframe="4h",
        daily_candles_for_filter=daily_htf_from_4h,
    )
    assert setup_4h is not None
    assert setup_4h["timeframe"] == "4H"
    assert setup_4h["stage"] == "CONFIRMED BUY"
    assert len(setup_4h["sweep_date"]) == 16 and ":" in setup_4h["sweep_date"]
    assert len(setup_4h["reclaim_date"]) == 16 and ":" in setup_4h["reclaim_date"]
    assert len(setup_4h["mss_date"]) == 16 and ":" in setup_4h["mss_date"]
    assert len(setup_4h["fvg_date"]) == 16 and ":" in setup_4h["fvg_date"]
    assert all(len(str(m["time"])) == 16 and ":" in str(m["time"]) for m in setup_4h["markers"])
    assert setup_4h["htf_timeframe"] == "Daily"
    assert "Daily Range" in setup_4h["htf_context"]

    ok_4h, _, _ = passes_liquidity_filter(h4_candles, timeframe="4h")
    assert ok_4h is True


# ═══════════════════════════════════════════════════════════════════════════
# 13. BULLISH DAILY + FIB 50%–61.8% PULLBACK + 1H GREEN CLOSE TESTS
# ═══════════════════════════════════════════════════════════════════════════
def test_fib_pullback_bullish_daily_1h_green():
    """
    Verifies Daily Uptrend + Bullish D-1 Candle (Engulfing / Harami / Strong Green) ->
    Next-Day Fib 50%–61.8% zone pullback + COMPLETED 1H GREEN candle only.
    Strictly rejects missing 1H green close, shallow non-50% pullbacks, red D-1, and downtrends.
    """
    dates = _build_weekday_dates(75)

    # Daily Uptrend base: bars 0..67 rising 100.0 -> 156.95
    up_base = []
    for i in range(68):
        px = 100.0 + i * 0.85
        up_base.append(_generate_synthetic_candle(dates[i], px - 0.4, px + 0.9, px - 0.9, px + 0.4, 250_000))

    # 1. Bullish Engulfing on D-1 (bar 69):
    # D-2 red [155.5..158.0], D-1 green [154.5..165.0] => Fib 50% = 159.75, Fib 61.8% = 158.51
    eng_daily = up_base + [
        _generate_synthetic_candle(dates[68], 158.0, 159.0, 155.0, 155.5, 240_000),
        _generate_synthetic_candle(dates[69], 155.0, 165.0, 154.5, 164.0, 420_000),
    ]
    d0 = dates[70]
    h1_only_red = [
        _generate_synthetic_candle(f"{dates[69]} 09:15", 155.0, 158.5, 154.5, 158.0, 60_000),
        _generate_synthetic_candle(f"{dates[69]} 15:15", 161.0, 165.0, 160.8, 164.0, 80_000),
        _generate_synthetic_candle(f"{d0} 09:15", 163.5, 164.0, 160.8, 161.0, 55_000),
        _generate_synthetic_candle(f"{d0} 10:15", 161.0, 161.2, 158.8, 159.1, 65_000),  # Red inside Fib!
    ]
    # Red 1H bars inside Fib zone must NOT qualify ("1 hour closing green candle only")
    assert detect_fib_pullback("FIB_RED1H", "Red 1H Test Ltd.", eng_daily, h1_only_red) is None

    # Closed 1H GREEN candle forms in Fib 50%-61.8% pocket [158.51, 159.75] -> QUALIFIES
    h1_eng_pass = h1_only_red + [
        _generate_synthetic_candle(f"{d0} 11:15", 159.0, 161.4, 158.7, 161.0, 95_000),
    ]
    res_eng = detect_fib_pullback("FIB_ENG", "Fib Engulfing Ltd.", eng_daily, h1_eng_pass)
    assert res_eng is not None
    assert res_eng["daily_pattern"] == "Bullish Engulfing"
    assert res_eng["timeframe"] == "1H"
    assert res_eng["fib_50"] == pytest.approx(159.75, abs=0.05)
    assert res_eng["fib_618"] == pytest.approx(158.51, abs=0.05)
    assert res_eng["trigger_time"] == f"{d0} 11:15"
    assert res_eng["trigger_close"] > res_eng["trigger_open"]

    # Shallow pullback never reaching 50% Fib (Day Low 161.2 > 159.75) -> MUST REJECT
    h1_shallow = [
        _generate_synthetic_candle(f"{dates[69]} 15:15", 161.0, 165.0, 160.8, 164.0, 80_000),
        _generate_synthetic_candle(f"{d0} 09:15", 162.5, 163.2, 161.2, 162.9, 60_000),
        _generate_synthetic_candle(f"{d0} 10:15", 162.9, 164.2, 162.4, 164.0, 75_000),
    ]
    assert detect_fib_pullback("FIB_SHALLOW", "Shallow Pullback Ltd.", eng_daily, h1_shallow) is None

    # 2. Bullish Harami on D-1 (bar 69): inside D-2 red bar [156.0..164.5]
    # D-1 [157.0..162.5] => Fib 50% = 159.75, Fib 61.8% = 159.10
    harami_daily = up_base + [
        _generate_synthetic_candle(dates[68], 164.0, 164.5, 156.0, 156.5, 300_000),
        _generate_synthetic_candle(dates[69], 157.5, 162.5, 157.0, 162.0, 320_000),
    ]
    h1_harami = [
        _generate_synthetic_candle(f"{dates[69]} 15:15", 160.0, 162.5, 159.5, 162.0, 70_000),
        _generate_synthetic_candle(f"{d0} 09:15", 161.5, 161.8, 159.3, 159.5, 55_000),
        _generate_synthetic_candle(f"{d0} 10:15", 159.3, 160.8, 159.1, 160.5, 85_000),
    ]
    res_harami = detect_fib_pullback("FIB_HAR", "Fib Harami Ltd.", harami_daily, h1_harami)
    assert res_harami is not None
    assert res_harami["daily_pattern"] == "Bullish Harami"

    # 3. Standalone Strong Green Candle on D-1 (bar 69)
    # D-1 [157.2..164.5] => Fib 50% = 160.85, Fib 61.8% = 159.99
    sg_daily = up_base + [
        _generate_synthetic_candle(dates[68], 156.5, 158.2, 156.0, 157.8, 220_000),
        _generate_synthetic_candle(dates[69], 157.8, 164.5, 157.2, 164.0, 410_000),
    ]
    h1_sg = [
        _generate_synthetic_candle(f"{dates[69]} 15:15", 161.0, 164.5, 160.5, 164.0, 75_000),
        _generate_synthetic_candle(f"{d0} 09:15", 163.0, 163.5, 160.2, 160.6, 65_000),
        _generate_synthetic_candle(f"{d0} 10:15", 160.3, 162.0, 160.0, 161.8, 90_000),
    ]
    res_sg = detect_fib_pullback("FIB_SG", "Fib Strong Green Ltd.", sg_daily, h1_sg)
    assert res_sg is not None
    assert res_sg["daily_pattern"] == "Strong Green Candle"

    # 4. Daily Downtrend MUST be rejected even with green candle + Fib 1H bounce
    down_base = []
    for i in range(68):
        px = 230.0 - i * 0.90
        down_base.append(_generate_synthetic_candle(dates[i], px + 0.5, px + 1.0, px - 1.0, px - 0.5, 250_000))
    down_daily = down_base + [
        _generate_synthetic_candle(dates[68], 168.0, 169.0, 164.0, 164.5, 250_000),
        _generate_synthetic_candle(dates[69], 164.0, 174.0, 163.5, 173.0, 400_000),
    ]
    h1_down = [
        _generate_synthetic_candle(f"{dates[69]} 15:15", 170.0, 174.0, 169.0, 173.0, 70_000),
        _generate_synthetic_candle(f"{d0} 09:15", 172.0, 172.2, 167.8, 169.8, 80_000),
    ]
    assert detect_fib_pullback("FIB_DOWN", "Downtrend Reject Ltd.", down_daily, h1_down) is None
    dbg_down = get_fib_pullback_debug("FIB_DOWN", "Downtrend Reject Ltd.", down_daily, h1_down)
    assert dbg_down["qualified"] is False
    assert any("uptrend" in r.lower() for r in dbg_down["reject_reasons"])


# ═══════════════════════════════════════════════════════════════════════════
# 14. FAILED / FALSE BREAKOUT & INVALID POLE-FLAG REJECTION TESTS
# ═══════════════════════════════════════════════════════════════════════════
def test_failed_and_false_breakout_rejections():
    """
    Verifies failed breakouts and invalid Pole & Flag shapes are strictly removed:
      - Rising/upward-sloping Pole & Flag channel (ASAHIINDIA-style) -> None
      - Failed Pole & Flag breakout (broke out yesterday, reversed red back inside today) -> None
      - Prior failed breakout close inside Flag forming zone (LEMONTREE-style) -> None
      - Falling-44-SMA dead-cat bounce / collapsing wedge flag (AMBER-style) -> None
      - Symmetrical Triangle, Cup & Handle, 52W High, and Weekly Trendline failed breakouts -> None
    """
    dates = _build_weekday_dates(90)

    # Helper: clean 25-bar flat base + 8-bar bull pole (100 -> 118)
    base_and_pole = []
    for i in range(25):
        base_and_pole.append(_generate_synthetic_candle(dates[i], 99.5, 100.4, 99.0, 100.0, 80_000))
    p = 100.0
    for i in range(8):
        o = p
        p += 2.25
        base_and_pole.append(_generate_synthetic_candle(dates[25 + i], o, p + 0.3, o - 0.2, p, 180_000))

    # 1. Pole & Flag: Rising / upward-sloping channel (must NOT qualify)
    rising_flag = list(base_and_pole)
    for i in range(7):
        u_px = 117.5 + 0.35 * i
        l_px = 115.8 + 0.35 * i
        rising_flag.append(_generate_synthetic_candle(dates[33 + i], l_px + 0.1, u_px + 0.2, l_px - 0.2, u_px - 0.1, 60_000))
    assert detect_pole_and_flag("FLAG_UPCH", "Rising Channel Ltd.", rising_flag, timeframe="daily") is None

    # 2A. Pole & Flag: Bar -2 broke out above flag, bar -1 FAILED back inside/below -> must remove!
    valid_flag = list(base_and_pole)
    for i in range(8):
        u_px = 117.2 - 0.25 * i
        l_px = 115.6 - 0.25 * i
        valid_flag.append(_generate_synthetic_candle(dates[33 + i], u_px, u_px + 0.3, l_px - 0.3, l_px, 55_000))
    u_bo = 117.2 - 0.25 * 8  # 115.2
    bo_bar = _generate_synthetic_candle(dates[41], u_bo - 0.2, u_bo + 2.8, u_bo - 0.3, u_bo + 2.2, 230_000)
    failed_followup = _generate_synthetic_candle(dates[42], u_bo + 2.0, u_bo + 2.1, u_bo - 1.5, u_bo - 1.0, 210_000)
    assert detect_pole_and_flag("FLAG_FAILBO", "Failed Flag BO Ltd.", valid_flag + [bo_bar, failed_followup], timeframe="daily") is None

    # 2B. Pole & Flag: Mid-flag candle closed above upper flag line then pulled back red (failed breakout)
    mid_fail_flag = list(base_and_pole)
    for i in range(7):
        u_px = 117.2 - 0.25 * i
        l_px = 115.6 - 0.25 * i
        if i == 4:
            # Bull-trap candle closing cleanly above upper line before red close at bar 6
            mid_fail_flag.append(_generate_synthetic_candle(dates[33 + i], u_px - 0.5, u_px + 1.9, u_px - 0.7, u_px + 1.5, 95_000))
        elif i == 6:
            mid_fail_flag.append(_generate_synthetic_candle(dates[33 + i], u_px - 0.1, u_px + 0.2, l_px - 0.3, l_px + 0.1, 60_000))
        else:
            mid_fail_flag.append(_generate_synthetic_candle(dates[33 + i], u_px, u_px + 0.3, l_px - 0.3, l_px, 55_000))
    assert detect_pole_and_flag("FLAG_MIDFAIL", "Mid Flag Trap Ltd.", mid_fail_flag, timeframe="daily") is None

    # 3A. Pole & Flag: Collapsing triangular wedge pinch inside flag -> must reject
    pinch_flag = list(base_and_pole)
    for i in range(7):
        u_px = 117.8 - 0.35 * i
        l_px = 114.2 + 0.12 * i  # Converging wedge width shrinks > 80%
        pinch_flag.append(_generate_synthetic_candle(dates[33 + i], u_px, u_px + 0.2, l_px - 0.2, l_px, 55_000))
    assert detect_pole_and_flag("FLAG_PINCH", "Wedge Pinch Ltd.", pinch_flag, timeframe="daily") is None

    # 3B. Pole & Flag: Falling 44 SMA bear-market bounce -> must reject
    down_60 = []
    for i in range(60):
        px = 180.0 - i * 0.90  # 180 -> 126.9 downtrend
        down_60.append(_generate_synthetic_candle(dates[i], px + 0.5, px + 1.2, px - 1.2, px - 0.5, 90_000))
    bounce_px = 127.0
    for i in range(6):
        o = bounce_px
        bounce_px += 2.6  # +12.3% dead-cat bounce, 44 SMA still falling!
        down_60.append(_generate_synthetic_candle(dates[60 + i], o, bounce_px + 0.4, o - 0.3, bounce_px, 190_000))
    for i in range(6):
        u_px = bounce_px - 0.25 * i
        l_px = u_px - 1.5
        down_60.append(_generate_synthetic_candle(dates[66 + i], u_px, u_px + 0.3, l_px - 0.3, l_px, 55_000))
    assert detect_pole_and_flag("FLAG_BEAR", "Bear Bounce Flag Ltd.", down_60, timeframe="daily") is None

    # 4. Symmetrical Triangle: Bar -2 broke out, bar -1 reversed back below upper line -> must reject
    sym_bo = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=+2.0,
        breakout_vol=1_800_000,
    )
    sym_upper_next = 110.0 - 0.18 * 43
    sym_bo.append(
        _generate_synthetic_candle(dates[84], sym_upper_next + 1.8, sym_upper_next + 2.0, sym_upper_next - 1.5, sym_upper_next - 1.0, 950_000)
    )
    assert detect_symmetrical_triangle("SYM_FAILBO", "Failed Symm BO Ltd.", sym_bo, timeframe="daily") is None

    # 5. Cup & Handle: Bar -2 broke rim, bar -1 failed back below rim -> must reject
    cup_bo = _build_cup_and_handle_candles(timeframe="daily", with_breakout=True)
    cup_bo.append(_generate_synthetic_candle(dates[85], 102.0, 102.3, 98.2, 98.6, 260_000))
    assert detect_cup_and_handle("CUP_FAILBO", "Failed Cup BO Ltd.", cup_bo, timeframe="daily") is None

    # 6. 52W High: Intraday spike above 52W high that closed RED below 52W high -> must reject
    from patterns.high_52w import detect_high_52w
    d160 = _build_weekday_dates(160)
    h52_base = []
    for i in range(159):
        if i == 80:
            h52_base.append(_generate_synthetic_candle(d160[i], 192.0, 200.0, 188.0, 196.0, 150_000))
        else:
            px = 145.0 + (i * 0.3)
            h52_base.append(_generate_synthetic_candle(d160[i], px - 1.0, px + 2.0, px - 2.0, px, 120_000))
    h52_fail = list(h52_base) + [
        _generate_synthetic_candle(d160[159], 200.5, 202.0, 198.0, 199.2, 300_000)
    ]
    assert detect_high_52w("H52_FAIL", "Failed 52W Spike Ltd.", h52_fail, timeframe="daily") is None


# ═══════════════════════════════════════════════════════════════════════════
# 15. TRENDLINE BREAKOUT: 3–4 TOUCHES, FLOATING LINE & CRASH REJECTION TESTS
# ═══════════════════════════════════════════════════════════════════════════
def test_trendline_breakout_requires_3_to_4_touches():
    """
    Verifies Weekly Trendline Breakout strict touch & geometry rules:
      - Rejects 2-touch lines (KIMS-style)
      - Rejects clustered left touches leaving a long floating tail (BEL-style)
      - Rejects lower bounce lines inside a steep macro crash (ITC-style)
      - Detects clean 4-touch strong-body descending Weekly Trendline Breakout
    """
    w_start = dt.date(2024, 1, 5)
    w_dates = [(w_start + dt.timedelta(days=7 * i)).isoformat() for i in range(92)]

    def _tl4(idx: int) -> float:
        return 420.0 - 1.3 * idx

    def _build_weekly_with_touches(touch_indices: tuple, bo_idx: int, crash_prefix: bool = False) -> list:
        c = []
        for i in range(15):
            if crash_prefix:
                # Crash from 560 -> 405 before touch 15 (390)
                px = 560.0 - i * 11.0
                c.append(_generate_synthetic_candle(w_dates[i], px + 6.0, px + 8.0, px - 6.0, px, 500_000))
            else:
                px = 330.0 + i * 4.5
                c.append(_generate_synthetic_candle(w_dates[i], px - 4.0, px + 3.0, px - 6.0, px, 450_000))

        t_set = set(touch_indices)
        for i in range(15, bo_idx):
            if i in t_set:
                b_hi = _tl4(i)
                b_lo = b_hi - 14.0
                c.append(_generate_synthetic_candle(w_dates[i], b_lo, b_hi + 2.5, b_lo - 2.0, b_hi, 520_000))
            else:
                # Dip smoothly well below trendline between touches (making distinct waves)
                dist_touch = min(abs(i - t) for t in touch_indices)
                drop = min(28.0, 7.0 + dist_touch * 2.4)
                val = _tl4(i) - drop
                c.append(_generate_synthetic_candle(w_dates[i], val - 3.0, val + 2.0, val - 5.0, val, 420_000))

        bo_line = _tl4(bo_idx)
        c.append(_generate_synthetic_candle(w_dates[bo_idx], bo_line - 6.0, bo_line + 14.0, bo_line - 7.0, bo_line + 11.0, 920_000))
        return c

    # 1. Only 2 touches (KIMS-style) -> MUST reject
    two_touch = _build_weekly_with_touches((15, 45), bo_idx=70)
    assert detect_trendline_breakout("TL_2TOUCH", "Two Touch Ltd.", two_touch, timeframe="weekly") is None

    # 2. 3 clustered left touches followed by 41-week empty floating tail (BEL-style) -> MUST reject
    clustered_left = _build_weekly_with_touches((15, 22, 29), bo_idx=72)
    assert detect_trendline_breakout("TL_FLOAT", "Floating Tail Ltd.", clustered_left, timeframe="weekly") is None

    # 3. Mid-crash lower bounce trendline starting >25% below macro high (ITC-style) -> MUST reject
    mid_crash = _build_weekly_with_touches((15, 35, 55, 75), bo_idx=82, crash_prefix=True)
    assert detect_trendline_breakout("TL_CRASH", "Crash Bounce Ltd.", mid_crash, timeframe="weekly") is None

    # 4. Clean 4-touch well-distributed strong-body Weekly Trendline Breakout -> MUST pass
    four_touch = _build_weekly_with_touches((15, 35, 55, 75), bo_idx=82, crash_prefix=False)
    res_4 = detect_trendline_breakout("TL_4TOUCH", "Four Touch Ltd.", four_touch, timeframe="weekly")
    assert res_4 is not None
    assert res_4["status"] == "Trendline Breakout"
    assert res_4["touches"] == 4
    assert res_4["timeframe"] == "Weekly"










