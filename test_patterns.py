"""
test_patterns.py — Pytest Unit Tests for Chart Patterns & 44 MA Geometry
========================================================================
Tests:
  1. Clean Ascending Triangle (Breakout & Retest, R:R >= 3.0)
  2. Clean Symmetrical Triangle (Coil Contraction, Volume Dry-up, Apex check)
  3. Clean Bull Pole & Flag (Daily & Weekly)
  4. Random Walk Data (Must produce ZERO false signals)
  5. 44 MA Distance Band (-1.0% to +3.0% strictly enforced)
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
)
from patterns.ascending_triangle import detect_ascending_triangle
from patterns.symmetrical_triangle import detect_symmetrical_triangle
from patterns.pole_and_flag import detect_pole_and_flag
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
# 1. CLEAN ASCENDING TRIANGLE TEST
# ═══════════════════════════════════════════════════════════════════════════
def test_clean_ascending_triangle():
    """
    Constructs a textbook ascending triangle:
      - 50 prior bars establishing an uptrend
      - Resistance flat at 100.0 (touches at 100.0, 99.9, 100.1)
      - Rising support from 90.0 -> 94.0 -> 97.0
      - Triangle height = 100.0 - 90.0 = 10.0 (10% of price)
      - Breakout candle closing at 100.4 (> 100.2) with 2x volume
      - Apex converges within 1-15 bars
    """
    candles = []
    start_date = dt.date(2023, 1, 1)

    # 1. Prior trend (50 bars rising from 70 to 95)
    price = 70.0
    for i in range(50):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        price += 0.5
        candles.append(_generate_synthetic_candle(d_str, price - 0.2, price + 0.4, price - 0.5, price, 100000))

    # 2. Ascending Triangle Consolidation (45 bars)
    # Target shape:
    # Highs peak near 100.0 at bar 5, 20, 35
    # Lows rise: bar 0 at 90.0, bar 15 at 93.5, bar 30 at 96.5, bar 40 at 98.0
    # Resistance = 100.0, Support slope approx +0.20/bar
    pat_start = 50
    for i in range(45):
        d_str = (start_date + dt.timedelta(days=50 + i)).isoformat()
        day_in_pat = i

        # Calculate rising support and flat resistance bounds
        sup_lvl = 90.0 + (day_in_pat * 0.20)
        res_lvl = 100.0

        if day_in_pat in [5, 20, 35]:
            # Swing High touch near 100.0
            h = 100.0
            c = 99.6
            l = sup_lvl + 2.0
            o = 98.5
            v = 110000
        elif day_in_pat in [0, 14, 28, 38]:
            # Swing Low touch near rising support
            l = sup_lvl
            o = sup_lvl + 1.0
            c = sup_lvl + 1.5
            h = sup_lvl + 3.0
            v = 80000
        else:
            mid = (sup_lvl + res_lvl) / 2
            o = mid - 0.5
            c = mid + 0.5
            h = mid + 1.5
            l = mid - 1.5
            v = 90000

        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, v))

    # 3. Breakout bar on final day (day 45)
    d_breakout = (start_date + dt.timedelta(days=95)).isoformat()
    candles.append(_generate_synthetic_candle(d_breakout, 99.8, 101.2, 99.5, 100.5, 250000))

    setup = detect_ascending_triangle("TEST_ASC", "Test Ascending Corp", candles, timeframe="daily")

    assert setup is not None, "Failed to detect clean ascending triangle"
    assert setup["pattern"] == "Ascending Triangle"
    assert setup["status"] in ["Confirmed Breakout", "Retest Entry"]
    assert setup["resistance_level"] == pytest.approx(100.0, rel=0.015)
    assert setup["triangle_height"] >= 3.0
    assert setup["rr_ratio"] >= 3.0, f"R:R {setup['rr_ratio']} must be >= 3.0"
    assert len(setup["upper_touches"]) >= 2
    assert len(setup["lower_touches"]) >= 2


# ═══════════════════════════════════════════════════════════════════════════
# 2. CLEAN SYMMETRICAL TRIANGLE TEST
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

    asc = detect_ascending_triangle("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    sym = detect_symmetrical_triangle("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    flag = detect_pole_and_flag("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")

    assert asc is None, f"Ascending triangle falsely triggered on random walk: {asc}"
    assert sym is None, f"Symmetrical triangle falsely triggered on random walk: {sym}"
    assert flag is None, f"Pole & Flag falsely triggered on random walk: {flag}"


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


# ---------------------------------------------------------------------------
# Improved Ascending Triangle (Bullish BUY-Only) Tests
# ---------------------------------------------------------------------------

def _build_asc_triangle_candles(
    res_start: float = 100.0,
    res_slope: float = 0.0,
    sup_start: float = 86.0,
    sup_slope: float = 0.28,
    pat_len: int = 43,
    pre_bars: int = 40,
    pre_start_price: float = 70.0,
    pre_end_price: float = 91.0,
    high_pivots: tuple = (4, 18, 32),
    low_pivots: tuple = (0, 11, 25, 36),
    timeframe: str = "daily",
    breakout_close_offset: float = 0.65,
    breakout_vol: float = 220_000,
    breakout_bearish_candle: bool = False,
) -> list:
    """Builds monotonic pre-trend + clean Ascending Triangle zig-zag candles ending at pat_len - 1."""
    step_days = 7 if timeframe == "weekly" else 1
    base_d = dt.date(2023, 1, 2)
    dates = [(base_d + dt.timedelta(days=step_days * i)).strftime("%Y-%m-%d") for i in range(pre_bars + pat_len + 15)]

    candles = []
    for i in range(pre_bars):
        px = pre_start_price + ((pre_end_price - pre_start_price) * (i / max(1, pre_bars - 1)))
        o = round(px - 0.25, 2)
        c = round(px + 0.25, 2)
        candles.append(_generate_synthetic_candle(dates[i], o, round(c + 0.25, 2), round(o - 0.25, 2), c, 100_000))

    anchors = []
    for x in high_pivots:
        anchors.append((x, "H", res_start + res_slope * x))
    for x in low_pivots:
        anchors.append((x, "L", sup_start + sup_slope * x))
    anchors.sort(key=lambda a: a[0])

    early_hr = 1.0
    late_hr = 0.7
    half_len = pat_len // 2
    end_coil_x = pat_len - 2
    end_upper = res_start + res_slope * end_coil_x
    end_lower = sup_start + sup_slope * end_coil_x
    pre_bo_center = min(end_upper - late_hr - 0.2, max(end_lower + late_hr + 0.2, end_upper - 0.9))

    anchor_centers = []
    for ax, akind, alevel in anchors:
        hr = early_hr if ax <= half_len else late_hr
        center = (alevel - hr) if akind == "H" else (alevel + hr)
        anchor_centers.append((ax, akind, alevel, center, hr))
    anchor_centers.append((end_coil_x, "M", pre_bo_center, pre_bo_center, late_hr))

    for x in range(pat_len - 1):
        d = dates[pre_bars + x]
        seg_idx = 0
        while seg_idx + 1 < len(anchor_centers) and x > anchor_centers[seg_idx + 1][0]:
            seg_idx += 1
        x0, k0, lvl0, c0, hr0 = anchor_centers[seg_idx]
        if seg_idx + 1 < len(anchor_centers):
            x1, _, _, c1, hr1 = anchor_centers[seg_idx + 1]
            t = 0.0 if x1 == x0 else (x - x0) / float(x1 - x0)
            center = c0 + t * (c1 - c0)
            cur_hr = hr0 + t * (hr1 - hr0)
        else:
            center = c0
            cur_hr = hr0

        if x == x0 and k0 == "H":
            h = round(lvl0, 2)
            l = round(h - 2.0 * cur_hr, 2)
            o = round(l + 0.35, 2)
            c = round(h - 0.35, 2)
        elif x == x0 and k0 == "L":
            l = round(lvl0, 2)
            h = round(l + 2.0 * cur_hr, 2)
            o = round(h - 0.35, 2)
            c = round(l + 0.35, 2)
        else:
            h = round(center + cur_hr, 2)
            l = round(center - cur_hr, 2)
            o = round(center - cur_hr * 0.3, 2)
            c = round(center + cur_hr * 0.3, 2)

        u_x = res_start + res_slope * x
        l_x = sup_start + sup_slope * x
        if x != x0 or k0 == "M":
            h = min(h, round(u_x - 0.15, 2))
            l = max(l, round(l_x + 0.15, 2))
        c = min(max(c, round(l_x + 0.25, 2)), round(u_x - 0.25, 2))
        o = min(max(o, round(l_x + 0.25, 2)), round(u_x - 0.25, 2))
        candles.append(_generate_synthetic_candle(d, o, max(o, c, h), min(o, c, l), c, 100_000))

    bx = pat_len - 1
    bd = dates[pre_bars + bx]
    u_bo = res_start + res_slope * bx
    bo_close = round(u_bo + breakout_close_offset, 2)
    if breakout_bearish_candle:
        bo_open = round(bo_close + 1.4, 2)
        bo_high = round(bo_open + 0.25, 2)
        bo_low = round(bo_close - 0.25, 2)
    elif breakout_close_offset >= 0:
        bo_open = round(u_bo - 0.2, 2)
        bo_high = round(bo_close + 0.3, 2)
        bo_low = round(bo_open - 0.2, 2)
    else:
        bo_open = round(bo_close - 0.6, 2)
        bo_high = round(bo_close + 0.25, 2)
        bo_low = round(bo_open - 0.3, 2)
    candles.append(_generate_synthetic_candle(bd, bo_open, max(bo_open, bo_close, bo_high), min(bo_open, bo_close, bo_low), bo_close, breakout_vol))
    return candles


def test_ascending_triangle_differentiation_and_rejections():
    """Distinguish Ascending Triangles from Symmetrical/Descending Triangles, Parallel Channels & bad touches."""
    from patterns.ascending_triangle import get_ascending_triangle_debug

    # 1. Symmetrical Triangle (steep converging and mild diagonal slopes must both be rejected)
    symm_steep = _build_asc_triangle_candles(res_start=110.0, res_slope=-0.25, sup_start=86.0, sup_slope=+0.25)
    assert detect_ascending_triangle("SYMSTEEP", "Symm Steep Ltd.", symm_steep, timeframe="daily") is None

    symm_mild = _build_asc_triangle_candles(res_start=104.0, res_slope=-0.09, sup_start=90.0, sup_slope=+0.10)
    assert detect_ascending_triangle("SYMMILD", "Symm Mild Ltd.", symm_mild, timeframe="daily") is None

    # 2. Descending Triangle (falling resistance + flat horizontal support)
    desc_tri = _build_asc_triangle_candles(res_start=112.0, res_slope=-0.26, sup_start=86.0, sup_slope=0.0)
    assert detect_ascending_triangle("DESCTRI", "Descending Tri Ltd.", desc_tri, timeframe="daily") is None
    dbg_desc = get_ascending_triangle_debug("DESCTRI", "Descending Tri Ltd.", desc_tri, timeframe="daily")
    assert dbg_desc["qualified"] is False
    assert len(dbg_desc["reject_reasons"]) >= 1

    # 3. Parallel Sideways Channel & Rising Parallel Channel
    flat_ch = _build_asc_triangle_candles(res_start=100.0, res_slope=0.0, sup_start=88.0, sup_slope=0.0)
    assert detect_ascending_triangle("FLATCH", "Flat Channel Ltd.", flat_ch, timeframe="daily") is None
    rise_ch = _build_asc_triangle_candles(res_start=100.0, res_slope=+0.10, sup_start=88.0, sup_slope=+0.10)
    assert detect_ascending_triangle("RISECH", "Rising Channel Ltd.", rise_ch, timeframe="daily") is None

    # 4. Disjoint & Clustered two-random-point illusions
    disjoint = _build_asc_triangle_candles(high_pivots=(2, 6, 10), low_pivots=(22, 29, 36))
    assert detect_ascending_triangle("ASCDISJ", "Asc Disjoint Ltd.", disjoint, timeframe="daily") is None

    # 5. Inconsistent upper resistance (erratic interior spike breaking flat ceiling)
    inconsistent = _build_asc_triangle_candles()
    d_m, o_m, _, l_m, c_m, v_m = inconsistent[40 + 21]
    inconsistent[40 + 21] = _generate_synthetic_candle(d_m, o_m, 106.5, l_m, c_m, v_m)
    assert detect_ascending_triangle("INCONRES", "Inconsistent Res Ltd.", inconsistent, timeframe="daily") is None


def test_ascending_triangle_bullish_only_and_invalidation():
    """Enforce Bullish BUY-only execution: support breakdown & failed higher-low structure only invalidate."""
    # 1. Downside support breakdown on final candle must invalidate (never SELL/SHORT)
    breakdown = _build_asc_triangle_candles(breakout_close_offset=-0.8)
    d_last = breakdown[-1][0]
    lower_at_end = 86.0 + 0.28 * 42
    breakdown[-1] = _generate_synthetic_candle(d_last, lower_at_end + 0.5, lower_at_end + 0.7, lower_at_end - 3.5, lower_at_end - 3.0, 260_000)
    assert detect_ascending_triangle("ASCDOWN", "Support Break Ltd.", breakdown, timeframe="daily") is None

    # 2. Failed higher-low sequence (final swing low drops sharply below prior swing low)
    failed_hl = _build_asc_triangle_candles()
    # Replace low pivot at x=36 (idx 40+36) with lower low 89.0 (< earlier low 93.0)
    d_hl, o_hl, h_hl, _, c_hl, v_hl = failed_hl[40 + 36]
    failed_hl[40 + 36] = _generate_synthetic_candle(d_hl, o_hl, h_hl, 89.0, 90.2, v_hl)
    assert detect_ascending_triangle("FAILHL", "Failed Higher Low Ltd.", failed_hl, timeframe="daily") is None

    # 3. Short coil (< 35 bars) immediately out of a steep bear crash (> 25% drop) rejected
    bear_collapse = _build_asc_triangle_candles(
        res_start=100.0,
        res_slope=0.0,
        sup_start=86.0,
        sup_slope=+0.45,
        pat_len=26,
        pre_bars=40,
        pre_start_price=160.0,
        pre_end_price=91.0,
        high_pivots=(4, 12, 19),
        low_pivots=(0, 8, 16, 21),
    )
    assert detect_ascending_triangle("ASCBEAR", "Bear Crash Coil Ltd.", bear_collapse, timeframe="daily") is None


def test_ascending_triangle_stages_and_breakout_rules():
    """Verify Watch ('Forming'), Red-Breakout & Failed-Breakout rejection, Intraday cross, and Confirmed Breakout."""
    # Stage 1: Bullish Breakout Watch (Forming near resistance — NOT a BUY signal)
    watch_c = _build_asc_triangle_candles(breakout_close_offset=-0.85, breakout_vol=90_000)
    res_w = detect_ascending_triangle("ASCWATCH", "Asc Watch Ltd.", watch_c, timeframe="daily")
    assert res_w is not None
    assert res_w["status"] == "Forming"
    assert res_w["development_stage"] == "Bullish Breakout Watch"
    assert res_w["direction"] == "BULLISH_BUY_ONLY"

    # Stage 2: Red/Bearish candle closing slightly above resistance must NOT confirm breakout
    red_bo = _build_asc_triangle_candles(breakout_close_offset=+0.65, breakout_vol=220_000, breakout_bearish_candle=True)
    assert detect_ascending_triangle("ASCREDBO", "Asc Red Breakout Ltd.", red_bo, timeframe="daily") is None

    # Stage 3: Intraday-only wick above resistance closing back inside below trigger is NOT Confirmed Breakout
    intraday_c = _build_asc_triangle_candles(breakout_close_offset=-0.35, breakout_vol=110_000)
    d_in, o_in, _, l_in, c_in, v_in = intraday_c[-1]
    intraday_c[-1] = _generate_synthetic_candle(d_in, o_in, 101.2, l_in, 99.65, v_in)
    res_intra = detect_ascending_triangle("ASCINTRA", "Intraday Wick Ltd.", intraday_c, timeframe="daily")
    assert res_intra is None or res_intra["status"] != "Confirmed Breakout"

    # Stage 4: Failed prior-bar breakout slipping back below resistance (b_offset == 2 trap)
    bo_bar = _build_asc_triangle_candles(breakout_close_offset=+1.35, breakout_vol=240_000)
    d_next = (dt.date.fromisoformat(bo_bar[-1][0]) + dt.timedelta(days=1)).isoformat()
    bo_failed = list(bo_bar) + [_generate_synthetic_candle(d_next, 100.8, 100.9, 99.1, 99.3, 180_000)]
    assert detect_ascending_triangle("ASCFAILBO", "Failed Breakout Trap Ltd.", bo_failed, timeframe="daily") is None

    # Stage 5: Completed Bullish Candle Breakout Confirmation
    bull_bo = _build_asc_triangle_candles(breakout_close_offset=+0.75, breakout_vol=220_000)
    res_bo = detect_ascending_triangle("ASCBULL", "Bullish Asc Breakout Ltd.", bull_bo, timeframe="daily")
    assert res_bo is not None
    assert res_bo["status"] == "Confirmed Breakout"
    assert res_bo["development_stage"] == "Confirmed Bullish Breakout"
    assert res_bo["direction"] == "BULLISH_BUY_ONLY"


def test_ascending_triangle_retest_rules():
    """Verify Bullish Breakout Retest requires volume breakout + former-resistance hold + bullish reaction."""
    from patterns.config import ASC_RETEST_LOOKBACK_MIN, ASC_RETEST_LOOKBACK_MAX

    r_offset = min(max(3, ASC_RETEST_LOOKBACK_MIN), ASC_RETEST_LOOKBACK_MAX)
    base_bo = _build_asc_triangle_candles(
        sup_start=86.0,
        sup_slope=0.25,
        pat_len=43,
        breakout_close_offset=+2.0,
        breakout_vol=220_000,
    )
    last_bo_date = dt.date.fromisoformat(base_bo[-1][0])
    extra_dates = [(last_bo_date + dt.timedelta(days=k + 1)).isoformat() for k in range(r_offset)]

    pullback_mid = []
    for k in range(r_offset - 1):
        px_close = round(101.2 - 0.35 * k, 2)
        pullback_mid.append(
            _generate_synthetic_candle(extra_dates[k], round(px_close + 0.3, 2), round(px_close + 0.5, 2), round(100.2, 2), px_close, 95_000)
        )

    # 1. Valid Bullish Candle Bounce on Retest
    retest_green = list(base_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(extra_dates[-1], 100.15, 101.35, 99.75, 101.10, 110_000)
    ]
    res_rt = detect_ascending_triangle("ASCRTGOOD", "Asc Retest Good Ltd.", retest_green, timeframe="daily")
    assert res_rt is not None
    assert res_rt["status"] == "Retest Entry"
    assert res_rt["development_stage"] == "Bullish Breakout Retest"
    assert res_rt["direction"] == "BULLISH_BUY_ONLY"

    # 2. Valid Doji / Bullish Rejection Hammer at Retest Zone (matching video pattern)
    retest_doji = list(base_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(extra_dates[-1], 100.55, 100.70, 99.70, 100.55, 110_000)
    ]
    res_doji = detect_ascending_triangle("ASCRTDOJI", "Asc Retest Doji Ltd.", retest_doji, timeframe="daily")
    assert res_doji is not None
    assert res_doji["status"] == "Retest Entry"

    # 3. Retest alone without bullish reaction (weak red closing down with minimal lower wick) -> rejected
    retest_weak = list(base_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(extra_dates[-1], 101.00, 101.10, 100.05, 100.15, 100_000)
    ]
    assert detect_ascending_triangle("ASCRTWEAK", "Asc Retest Weak Ltd.", retest_weak, timeframe="daily") is None

    # 4. Failed Retest plunging deep back inside triangle below resistance support -> rejected
    retest_plunge = list(base_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(extra_dates[-1], 100.30, 101.20, 96.00, 101.00, 110_000)
    ]
    assert detect_ascending_triangle("ASCRTFAIL", "Asc Retest Plunge Ltd.", retest_plunge, timeframe="daily") is None

    # 5. Retest following weak/low-volume breakout -> rejected
    weak_bo = _build_asc_triangle_candles(
        sup_start=86.0,
        sup_slope=0.25,
        pat_len=43,
        breakout_close_offset=+2.0,
        breakout_vol=75_000,
    )
    retest_low_vol = list(weak_bo) + list(pullback_mid) + [
        _generate_synthetic_candle(extra_dates[-1], 100.15, 101.35, 99.75, 101.10, 110_000)
    ]
    assert detect_ascending_triangle("ASCRTLV", "Asc Low Vol Retest Ltd.", retest_low_vol, timeframe="daily") is None


def test_ascending_triangle_weekly_and_math_preservation():
    """Verify Weekly Ascending Triangle detection and exact preservation of existing trade formulas."""
    from patterns.config import ASC_MIN_WEEKLY_BARS, ASC_MAX_WEEKLY_BARS, ASC_MIN_RR

    w_len = max(24, min(ASC_MAX_WEEKLY_BARS - 2, ASC_MIN_WEEKLY_BARS + 10))
    w_sup_slope = 11.2 / max(1, w_len - 1)
    w_h0 = 3
    w_h1 = max(8, int(round(w_len * 0.42)))
    w_h2 = max(w_h1 + 5, int(round(w_len * 0.72)))
    w_l1 = max(5, int(round(w_len * 0.25)))
    w_l2 = max(w_h1 + 2, int(round(w_len * 0.56)))
    w_l3 = min(w_len - 4, max(w_h2 + 2, int(round(w_len * 0.84))))

    weekly_candles = _build_asc_triangle_candles(
        res_start=100.0,
        res_slope=0.0,
        sup_start=86.0,
        sup_slope=w_sup_slope,
        pat_len=w_len,
        pre_bars=25,
        pre_start_price=70.0,
        pre_end_price=91.0,
        high_pivots=(w_h0, w_h1, w_h2),
        low_pivots=(0, w_l1, w_l2, w_l3),
        timeframe="weekly",
        breakout_close_offset=+0.75,
        breakout_vol=220_000,
    )
    res_w = detect_ascending_triangle("WEEKASC", "Weekly Asc Triangle Ltd.", weekly_candles, timeframe="weekly")
    assert res_w is not None
    assert res_w["timeframe"] == "Weekly"
    assert res_w["status"] == "Confirmed Breakout"
    assert res_w["direction"] == "BULLISH_BUY_ONLY"

    expected_entry = round(float(weekly_candles[-1][4]), 2)
    assert res_w["buy_price"] == expected_entry
    assert res_w["stop_loss"] < res_w["buy_price"]
    assert res_w["target"] == pytest.approx(round(res_w["buy_price"] + res_w["triangle_height"], 2), abs=0.01)
    expected_rr = round((res_w["target"] - res_w["buy_price"]) / (res_w["buy_price"] - res_w["stop_loss"]), 2)
    assert res_w["rr_ratio"] == pytest.approx(expected_rr, abs=0.01)
    assert res_w["rr_ratio"] >= ASC_MIN_RR
    assert 72 <= res_w["confidence"] <= 98


def test_triangles_ignore_internal_minor_swings():
    """Real NSE consolidations often contain minor interior bounces; boundary selection should still detect clean outer structure."""
    # 1. Ascending Triangle with internal mid-coil bounce lows/highs
    asc_c = _build_asc_triangle_candles(
        res_start=100.0,
        res_slope=0.0,
        sup_start=86.0,
        sup_slope=0.28,
        pat_len=43,
        breakout_close_offset=+0.8,
        breakout_vol=220_000,
    )
    # Inject a minor interior dip-peak at x=14 (well below 100 ceiling) and minor higher-low bounce at x=21 (above rising support)
    d14, _, _, l14, _, v14 = asc_c[40 + 14]
    asc_c[40 + 14] = _generate_synthetic_candle(d14, 93.2, 95.8, l14, 94.0, v14)
    d13, o13, h13, _, c13, v13 = asc_c[40 + 13]
    asc_c[40 + 13] = _generate_synthetic_candle(d13, o13, h13, 91.5, c13, v13)
    d15, o15, h15, _, c15, v15 = asc_c[40 + 15]
    asc_c[40 + 15] = _generate_synthetic_candle(d15, o15, h15, 91.8, c15, v15)

    res_asc = detect_ascending_triangle("ASCINT", "Asc Internal Swing Ltd.", asc_c, timeframe="daily")
    assert res_asc is not None
    assert res_asc["status"] == "Confirmed Breakout"
    assert res_asc["resistance_level"] == pytest.approx(100.0, abs=1.0)

    # 2. Symmetrical Triangle with a minor internal pullback high well inside upper boundary
    sym_c = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        pat_len=43,
        breakout_close_offset=+1.5,
        breakout_vol=1_800_000,
    )
    # Force minor interior peak at x=10 (high 101.5 < upper 108.2; adjacent bars strictly lower)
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
# 9. RANGE BREAKOUT SCANNER TESTS (DAILY >= 5 BARS, WEEKLY >= 3-4 BARS)
# ═══════════════════════════════════════════════════════════════════════════
def test_range_breakout_daily_and_weekly():
    """Verifies Daily (>= 5 bar range) and Weekly (>= 3-4 bar range) Range Breakout detection."""
    from patterns.range_breakout import detect_range_breakout, get_range_breakout_debug

    dates = _build_weekday_dates(45)
    # Rising daily base up to 194.0 (disjoint from [200, 208] box so exact box length is isolated)
    d_base = []
    for i in range(20):
        px = 165.0 + i * 1.4
        d_base.append(_generate_synthetic_candle(dates[i], px - 1.5, px + 1.8, px - 1.8, px + 0.5, 100_000))

    d_box_6 = [
        _generate_synthetic_candle(dates[20], 201.0, 208.0, 200.0, 206.0, 90_000),
        _generate_synthetic_candle(dates[21], 206.0, 207.2, 201.0, 202.0, 85_000),
        _generate_synthetic_candle(dates[22], 202.0, 208.0, 200.5, 207.0, 80_000),
        _generate_synthetic_candle(dates[23], 206.5, 207.5, 201.2, 202.5, 75_000),
        _generate_synthetic_candle(dates[24], 202.5, 207.8, 200.8, 206.5, 70_000),
        _generate_synthetic_candle(dates[25], 206.0, 207.6, 201.5, 207.0, 80_000),
    ]

    # 1. Daily Range Forming (6 bars >= 5)
    res_form = detect_range_breakout("RNGFORM", "Range Forming Ltd.", d_base + d_box_6, timeframe="daily")
    assert res_form is not None
    assert res_form["status"] == "Range Forming"
    assert res_form["range_bars"] == 6
    assert res_form["range_high"] == 208.0
    assert res_form["range_low"] == 200.0
    assert len(res_form["upper_line_points"]) == 2
    assert len(res_form["lower_line_points"]) == 2

    # 2. Daily Range Breakout (6-bar range + volume breakout bar)
    d_bo = d_base + d_box_6 + [
        _generate_synthetic_candle(dates[26], 206.8, 212.5, 206.2, 211.2, 220_000)
    ]
    res_bo = detect_range_breakout("RNGBO", "Range Breakout Ltd.", d_bo, timeframe="daily")
    assert res_bo is not None
    assert res_bo["status"] == "Range Breakout"
    assert res_bo["range_bars"] == 6
    assert res_bo["is_confirmed"] is True

    # 3. Daily < 5 bar box must NOT qualify
    d_short_4 = d_base + d_box_6[:4] + [
        _generate_synthetic_candle(dates[24], 206.8, 212.5, 206.2, 211.2, 220_000)
    ]
    assert detect_range_breakout("RNG4", "Short 4-Bar Daily Ltd.", d_short_4, timeframe="daily") is None

    # 4. Weekly 3-bar and 4-bar Range Breakout
    w_start = dt.date(2024, 1, 5)
    w_dates = [(w_start + dt.timedelta(days=7 * i)).isoformat() for i in range(30)]
    w_base = []
    for i in range(15):
        px = 155.0 + i * 2.2
        w_base.append(_generate_synthetic_candle(w_dates[i], px - 2.0, px + 3.0, px - 3.0, px + 0.5, 450_000))

    w_box_3 = [
        _generate_synthetic_candle(w_dates[15], 202.0, 212.0, 200.0, 210.0, 420_000),
        _generate_synthetic_candle(w_dates[16], 210.0, 211.0, 201.0, 203.0, 380_000),
        _generate_synthetic_candle(w_dates[17], 203.0, 211.5, 200.5, 209.5, 360_000),
    ]
    w_bo_3 = w_base + w_box_3 + [
        _generate_synthetic_candle(w_dates[18], 209.5, 219.0, 208.5, 217.5, 850_000)
    ]
    res_w3 = detect_range_breakout("WRNG3", "Weekly 3-Bar Range Ltd.", w_bo_3, timeframe="weekly")
    assert res_w3 is not None
    assert res_w3["timeframe"] == "Weekly"
    assert res_w3["status"] == "Range Breakout"
    assert res_w3["range_bars"] == 3

    w_box_4 = w_box_3 + [
        _generate_synthetic_candle(w_dates[18], 209.0, 211.8, 201.2, 208.5, 350_000),
    ]
    w_bo_4 = w_base + w_box_4 + [
        _generate_synthetic_candle(w_dates[19], 208.5, 218.5, 207.8, 217.0, 850_000)
    ]
    res_w4 = detect_range_breakout("WRNG4", "Weekly 4-Bar Range Ltd.", w_bo_4, timeframe="weekly")
    assert res_w4 is not None
    assert res_w4["range_bars"] == 4

    # Weekly 2-bar box must NOT qualify (< 3 bars)
    w_bo_2 = w_base + w_box_3[:2] + [
        _generate_synthetic_candle(w_dates[17], 209.5, 219.0, 208.5, 217.5, 850_000)
    ]
    assert detect_range_breakout("WRNG2", "Weekly 2-Bar Range Ltd.", w_bo_2, timeframe="weekly") is None
    dbg_rng = get_range_breakout_debug("WRNG2", "Weekly 2-Bar Range Ltd.", w_bo_2, timeframe="weekly")
    assert dbg_rng["qualified"] is False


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

    # 1B. 2-Bar Narrow Small-Body Pause
    pause_2 = up_base + [
        _generate_synthetic_candle(dates[67], 153.3, 154.5, 152.5, 153.4, 130_000),
        _generate_synthetic_candle(dates[68], 153.4, 154.3, 152.6, 153.8, 120_000),
    ]
    res_d2 = detect_uptrend_pause("UP2D", "Uptrend 2-Bar Pause Ltd.", pause_2, timeframe="daily")
    assert res_d2 is not None
    assert res_d2["pause_bars"] == 2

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





