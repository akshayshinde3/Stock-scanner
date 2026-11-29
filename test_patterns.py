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
