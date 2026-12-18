"""
test_patterns.py — Pytest Unit Tests for Chart Patterns, Geometry, 44 MA & Flask API
====================================================================================
Tests:
  1. Body-Anchored Symmetrical Triangle (Coil Contraction, Volume Dry-up, Apex, Retest & Bear Rejection)
  2. Ascending Triangle (Flat Ceiling, Rising Lows & Retest)
  3. Falling Wedge vs Downward Channel (Strictly Descending Wedge & Parallel Channel Differentiation)
  4. Strong-Body Bull Pole & Flag (Daily & Weekly + Pole Overlay)
  5. Random Walk Data (Must produce ZERO false signals across all 5 active strategies)
  6. 44 MA Strategy (Chartink 5-Rule, -1%..+3% Band, Shooting Star Rejection & Prev Strong Safeguards)
  7. Geometry & Market Context (Pivot Envelope, Winsorized Volume, Intraday Scaling, Weekly Liquidity, Splits, Nifty Regime)
  8. Flask Routes (/login rate-limit, /api/bootstrap stripped overlays, /api/export/csv without SL/Target/R:R, /api/chart)
"""

import os
import json
import random
import datetime as dt
import pytest

os.environ["SKIP_BG_WARMUP"] = "1"

from patterns.geometry import (
    atr,
    confirmed_pivots,
    fit_line_through_pivots,
    touches_on_line,
    line_value,
    compute_tolerance,
    select_boundary_pivots,
    robust_avg_volume,
    adjusted_bar_volume,
    passes_basic_liquidity,
    merge_daily_and_weekly_delta,
    is_nse_trading_day,
    compute_nifty_regime,
    compute_market_context,
)
from patterns.symmetrical_triangle import detect_symmetrical_triangle, get_symmetrical_triangle_debug
from patterns.ascending_triangle import detect_ascending_triangle, get_ascending_triangle_debug
from patterns.falling_wedge import detect_falling_wedge, get_falling_wedge_debug
from patterns.downward_channel import detect_downward_channel, get_downward_channel_debug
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
    analyze_44ma_prev_strong_timeframe,
    evaluate_44ma_stock,
    get_44ma_debug,
)


def _generate_synthetic_candle(date_str, o, h, l, c, v):
    return [date_str, round(float(o), 2), round(float(h), 2), round(float(l), 2), round(float(c), 2), int(v)]


# ═══════════════════════════════════════════════════════════════════════════
# 1. CLEAN SYMMETRICAL TRIANGLE TEST
# ═══════════════════════════════════════════════════════════════════════════
def test_clean_symmetrical_triangle():
    """
    Constructs a clean symmetrical triangle with NSE-liquid turnover:
      - 45 bars consolidation starting at x=0
      - Upper line descending from 110.0 to 102.0
      - Lower line ascending from 90.0 to 98.0
      - Contraction in last 1/3 range (>= 25% smaller) & volume dry-up
      - Apex around bar 55; Breakout at bar 42 with volume expansion
    """
    candles = []
    start_date = dt.date(2023, 1, 1)

    # 40 baseline bars
    p = 95.0
    for i in range(40):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        candles.append(_generate_synthetic_candle(d_str, p, p + 1.5, p - 1.5, p + 0.2, 480000))

    # 42 triangle bars
    for i in range(42):
        d_str = (start_date + dt.timedelta(days=40 + i)).isoformat()
        upper = 110.0 - (0.18 * i)
        lower = 90.0 + (0.18 * i)

        # Volume drying up from 600k down to 280k (passes ₹2 Cr/day NSE liquidity)
        vol = int(600000 - (i * 8000))

        if i in [2, 16, 28]:
            h = upper
            l = lower + 3.0
            o = upper - 1.0
            c = upper - 0.4
        elif i in [6, 20, 32]:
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
    upper_at_bo = 110.0 - (0.18 * 42)  # ~102.44
    d_bo = (start_date + dt.timedelta(days=82)).isoformat()
    candles.append(_generate_synthetic_candle(d_bo, upper_at_bo - 0.2, upper_at_bo + 1.5, upper_at_bo - 0.5, upper_at_bo + 0.8, 1000000))

    setup = detect_symmetrical_triangle("TEST_SYM", "Test Symmetrical Corp", candles, timeframe="daily")

    assert setup is not None, "Failed to detect clean symmetrical triangle"
    assert setup["pattern"] == "Symmetrical Triangle"
    assert setup["status"] == "Confirmed Breakout"
    assert setup["confidence"] >= 75
    assert "rr_ratio" not in setup and "stop_loss" not in setup and "target" not in setup
    assert len(setup["upper_touches"]) >= 2
    assert len(setup["lower_touches"]) >= 2


# ═══════════════════════════════════════════════════════════════════════════
# 2. CLEAN BULL POLE & FLAG TEST
# ═══════════════════════════════════════════════════════════════════════════
def test_clean_pole_and_flag():
    """
    Constructs a clean bull pole and flag:
      - 25 base bars around 100.0 with 320k avg volume (₹3.2 Cr/day turnover)
      - Pole: 8 bars surging from 100.0 to 118.0 (+18% > 10%), all green, 720k volume (> 1.3x)
      - Flag: 8 bars consolidating gently down, 240k avg vol (< 85% of pole)
      - Breakout bar above upper flag line with volume surge + pole_overlay
    """
    candles = []
    start_date = dt.date(2023, 1, 1)

    for i in range(25):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        candles.append(_generate_synthetic_candle(d_str, 99.5, 100.5, 99.0, 100.0, 320000))

    p = 100.0
    for i in range(8):
        d_str = (start_date + dt.timedelta(days=25 + i)).isoformat()
        o = p
        p += 2.25
        c = p
        h = p + 0.4
        l = o - 0.2
        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, 720000))

    for i in range(8):
        d_str = (start_date + dt.timedelta(days=33 + i)).isoformat()
        upper = 118.0 - (0.25 * i)
        lower = 116.0 - (0.25 * i)
        o = (upper + lower) / 2
        c = o - 0.3
        h = upper
        l = lower
        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, 240000))

    upper_now = 118.0 - (0.25 * 8)  # 116.0
    d_bo = (start_date + dt.timedelta(days=41)).isoformat()
    candles.append(_generate_synthetic_candle(d_bo, upper_now - 0.1, upper_now + 2.0, upper_now - 0.3, upper_now + 1.2, 850000))

    setup = detect_pole_and_flag("TEST_FLAG", "Test Flag Corp", candles, timeframe="daily")

    assert setup is not None, "Failed to detect clean pole and flag"
    assert setup["pattern"] == "Pole & Flag"
    assert setup["status"] == "Pole & Flag Breakout"
    assert setup["pole_rise_pct"] >= 12.0
    assert "pole_overlay" in setup
    assert setup["pole_overlay"]["base_price"] < setup["pole_overlay"]["top_price"]
    assert "rr_ratio" not in setup


def test_pole_and_flag_strong_body_ignores_wicks():
    """Verify Pole & Flag draws channel lines across strong candle bodies rather than extreme wicks."""
    candles = []
    start_date = dt.date(2024, 1, 1)

    for i in range(25):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        candles.append(_generate_synthetic_candle(d_str, 99.5, 100.4, 99.0, 100.0, 320_000))

    p = 100.0
    for i in range(8):
        d_str = (start_date + dt.timedelta(days=25 + i)).isoformat()
        o = p
        p += 2.25
        candles.append(_generate_synthetic_candle(d_str, o, p + 0.3, o - 0.2, p, 720_000))

    # 8 Flag bars with strong bodies (~1.6pt tall) and tall wicks sticking +/-1.3pt beyond bodies
    for i in range(8):
        d_str = (start_date + dt.timedelta(days=33 + i)).isoformat()
        b_hi = 117.2 - (0.25 * i)
        b_lo = 115.6 - (0.25 * i)
        hi = b_hi + (1.3 if i in (1, 5) else 0.3)
        lo = b_lo - (1.3 if i in (2, 6) else 0.3)
        candles.append(_generate_synthetic_candle(d_str, b_hi, hi, lo, b_lo, 220_000))

    # Green breakout bar closing firmly above strong-body upper line (~115.2)
    d_bo = (start_date + dt.timedelta(days=41)).isoformat()
    candles.append(_generate_synthetic_candle(d_bo, 114.6, 118.4, 114.4, 117.8, 900_000))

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
    rng_walk = random.Random(42)
    start_date = dt.date(2023, 1, 1)

    price = 100.0
    candles = []
    for i in range(150):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        ret = rng_walk.gauss(0, 0.015)
        price = price * (1.0 + ret)
        rng = price * rng_walk.uniform(0.008, 0.02)
        h = price + rng / 2
        l = price - rng / 2
        o = price - (ret * price * 0.5)
        c = price
        v = int(rng_walk.uniform(250000, 600000))
        candles.append(_generate_synthetic_candle(d_str, o, h, l, c, v))

    sym = detect_symmetrical_triangle("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    asc = detect_ascending_triangle("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    fw = detect_falling_wedge("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    dc = detect_downward_channel("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")
    flag = detect_pole_and_flag("RAND_WALK", "Random Walk Corp", candles, timeframe="daily")

    assert sym is None, f"Symmetrical triangle falsely triggered on random walk: {sym}"
    assert asc is None, f"Ascending triangle falsely triggered on random walk: {asc}"
    assert fw is None, f"Falling wedge falsely triggered on random walk: {fw}"
    assert dc is None, f"Downward channel falsely triggered on random walk: {dc}"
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

    # 5. Full 60-bar synthetic uptrend + 44 MA pullback candle test (NSE-liquid turnover)
    start_date = dt.date(2023, 1, 1)
    candles = []
    base_price = 80.0
    for i in range(55):
        d_str = (start_date + dt.timedelta(days=i)).isoformat()
        p = base_price + i * 0.4  # rising steadily
        candles.append(_generate_synthetic_candle(d_str, p, p + 1.0, p - 0.8, p + 0.3, 300000))

    # Bar 55 (Day -2): Close around 102
    candles.append(_generate_synthetic_candle("2023-03-01", 101.8, 103.0, 101.5, 102.2, 330000))
    # Bar 56 (Day -1): Close around 102.5
    candles.append(_generate_synthetic_candle("2023-03-02", 102.2, 103.2, 102.0, 102.6, 345000))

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

    candles.append(_generate_synthetic_candle("2023-03-03", today_open, today_high, today_low, today_close, 450000))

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


def _build_weekday_dates(n: int, start: dt.date = dt.date(2024, 1, 1)) -> list:
    dates = []
    cur = start
    while len(dates) < n:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    return dates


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
    vol_scale = 5 if timeframe == "weekly" else 1
    # Monotonic pre-trend so no spurious pivots appear before the coil
    for i in range(pre_bars):
        px = pre_start_price + ((pre_end_price - pre_start_price) * (i / max(1, pre_bars - 1)))
        o = round(px - 0.3, 2)
        c = round(px + 0.3, 2)
        candles.append(_generate_synthetic_candle(dates[i], o, round(c + 0.3, 2), round(o - 0.3, 2), c, 1_000_000 * vol_scale))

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
        vol = (1_200_000 if x <= half_len else 350_000) * vol_scale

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
    assert res_watch["development_stage"] == "Near to Breakout"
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
        breakout_vol=1_800_000 * 5,
    )
    res_w = detect_symmetrical_triangle("WEEKSYM", "Weekly Sym Triangle Ltd.", weekly_candles, timeframe="weekly")
    assert res_w is not None
    assert res_w["timeframe"] == "Weekly"
    assert res_w["status"] == "Confirmed Breakout"
    assert res_w["direction"] == "BULLISH_BUY_ONLY"
    assert res_w["resistance_level"] > res_w["support_level"]
    assert res_w["triangle_overlay"]["kind"] == "symmetrical"
    assert res_w["pattern_bars"] >= 20
    assert "rr_ratio" not in res_w and "stop_loss" not in res_w and "target" not in res_w
    assert 72 <= res_w["confidence"] <= 98
    assert 0.18 <= res_w["apex_midpoint_ratio"] <= 0.82


def test_symmetrical_triangle_body_anchors_and_bear_bounce_rejection():
    """
    Verify Symmetrical Triangle draws StockEdge-exact outer swing-wick boundaries
    and rejects falling-44-MA downtrend crash/V-bottom bear bounces.
    """
    # 1. Outer wick-pivot envelope across prominent pivot wicks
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
    wick_hi_0 = round(body_hi_0 + 1.8, 2)
    wicky[first_h_idx] = _generate_synthetic_candle(d0, o0, wick_hi_0, l0, c0, v0)

    first_l_idx = 40 + 4
    dl, ol, hl, ll, cl, vl = wicky[first_l_idx]
    body_lo_0 = min(ol, cl)
    wick_lo_0 = round(body_lo_0 - 1.8, 2)
    wicky[first_l_idx] = _generate_synthetic_candle(dl, ol, hl, wick_lo_0, cl, vl)

    res_body = detect_symmetrical_triangle("SYMBODY", "Body Anchor Symm Ltd.", wicky, timeframe="daily")
    assert res_body is not None
    assert res_body["status"] == "Confirmed Breakout"
    # Upper and lower StockEdge anchors track outer swing wicks (~111.2 and ~89.52)
    assert res_body["upper_touches"][0]["price"] == pytest.approx(wick_hi_0, abs=0.25)
    assert res_body["upper_line_points"][0]["value"] == pytest.approx(wick_hi_0, abs=0.45)
    assert res_body["lower_touches"][0]["price"] == pytest.approx(wick_lo_0, abs=0.25)
    assert res_body["lower_line_points"][0]["value"] < body_lo_0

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
# 14. FAILED / FALSE BREAKOUT & INVALID POLE-FLAG REJECTION TESTS
# ═══════════════════════════════════════════════════════════════════════════
def test_failed_and_false_breakout_rejections():
    """
    Verifies failed breakouts and invalid Pole & Flag shapes are strictly removed:
      - Rising/upward-sloping Pole & Flag channel (ASAHIINDIA-style) -> None
      - Failed Pole & Flag breakout (broke out yesterday, reversed red back inside today) -> None
      - Prior failed breakout close inside Flag forming zone (LEMONTREE-style) -> None
      - Falling-44-SMA dead-cat bounce / collapsing wedge flag (AMBER-style) -> None
      - Symmetrical Triangle failed breakout -> None
    """
    dates = _build_weekday_dates(90)

    # Helper: clean 25-bar flat base + 8-bar bull pole (100 -> 118) with NSE-liquid volume
    base_and_pole = []
    for i in range(25):
        base_and_pole.append(_generate_synthetic_candle(dates[i], 99.5, 100.4, 99.0, 100.0, 320_000))
    p = 100.0
    for i in range(8):
        o = p
        p += 2.25
        base_and_pole.append(_generate_synthetic_candle(dates[25 + i], o, p + 0.3, o - 0.2, p, 720_000))

    # 1. Pole & Flag: Rising / upward-sloping channel (must NOT qualify)
    rising_flag = list(base_and_pole)
    for i in range(7):
        u_px = 117.5 + 0.35 * i
        l_px = 115.8 + 0.35 * i
        rising_flag.append(_generate_synthetic_candle(dates[33 + i], l_px + 0.1, u_px + 0.2, l_px - 0.2, u_px - 0.1, 240_000))
    assert detect_pole_and_flag("FLAG_UPCH", "Rising Channel Ltd.", rising_flag, timeframe="daily") is None

    # 2A. Pole & Flag: Bar -2 broke out above flag, bar -1 FAILED back inside/below -> must remove!
    valid_flag = list(base_and_pole)
    for i in range(8):
        u_px = 117.2 - 0.25 * i
        l_px = 115.6 - 0.25 * i
        valid_flag.append(_generate_synthetic_candle(dates[33 + i], u_px, u_px + 0.3, l_px - 0.3, l_px, 220_000))
    u_bo = 117.2 - 0.25 * 8  # 115.2
    bo_bar = _generate_synthetic_candle(dates[41], u_bo - 0.2, u_bo + 2.8, u_bo - 0.3, u_bo + 2.2, 920_000)
    failed_followup = _generate_synthetic_candle(dates[42], u_bo + 2.0, u_bo + 2.1, u_bo - 1.5, u_bo - 1.0, 840_000)
    assert detect_pole_and_flag("FLAG_FAILBO", "Failed Flag BO Ltd.", valid_flag + [bo_bar, failed_followup], timeframe="daily") is None

    # 2B. Pole & Flag: Mid-flag candle closed above upper flag line then pulled back red (failed breakout)
    mid_fail_flag = list(base_and_pole)
    for i in range(7):
        u_px = 117.2 - 0.25 * i
        l_px = 115.6 - 0.25 * i
        if i == 4:
            mid_fail_flag.append(_generate_synthetic_candle(dates[33 + i], u_px - 0.5, u_px + 1.9, u_px - 0.7, u_px + 1.5, 380_000))
        elif i == 6:
            mid_fail_flag.append(_generate_synthetic_candle(dates[33 + i], u_px - 0.1, u_px + 0.2, l_px - 0.3, l_px + 0.1, 240_000))
        else:
            mid_fail_flag.append(_generate_synthetic_candle(dates[33 + i], u_px, u_px + 0.3, l_px - 0.3, l_px, 220_000))
    assert detect_pole_and_flag("FLAG_MIDFAIL", "Mid Flag Trap Ltd.", mid_fail_flag, timeframe="daily") is None

    # 3A. Pole & Flag: Collapsing triangular wedge pinch inside flag -> must reject
    pinch_flag = list(base_and_pole)
    for i in range(7):
        u_px = 117.8 - 0.35 * i
        l_px = 114.2 + 0.12 * i  # Converging wedge width shrinks > 80%
        pinch_flag.append(_generate_synthetic_candle(dates[33 + i], u_px, u_px + 0.2, l_px - 0.2, l_px, 220_000))
    assert detect_pole_and_flag("FLAG_PINCH", "Wedge Pinch Ltd.", pinch_flag, timeframe="daily") is None

    # 3B. Pole & Flag: Falling 44 SMA bear-market bounce -> must reject
    down_60 = []
    for i in range(60):
        px = 180.0 - i * 0.90  # 180 -> 126.9 downtrend
        down_60.append(_generate_synthetic_candle(dates[i], px + 0.5, px + 1.2, px - 1.2, px - 0.5, 360_000))
    bounce_px = 127.0
    for i in range(6):
        o = bounce_px
        bounce_px += 2.6  # +12.3% dead-cat bounce, 44 SMA still falling!
        down_60.append(_generate_synthetic_candle(dates[60 + i], o, bounce_px + 0.4, o - 0.3, bounce_px, 760_000))
    for i in range(6):
        u_px = bounce_px - 0.25 * i
        l_px = u_px - 1.5
        down_60.append(_generate_synthetic_candle(dates[66 + i], u_px, u_px + 0.3, l_px - 0.3, l_px, 220_000))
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


# ═══════════════════════════════════════════════════════════════════════════
# 15. ASCENDING TRIANGLE, FALLING WEDGE VS DOWNWARD CHANNEL & RETEST FIX
# ═══════════════════════════════════════════════════════════════════════════
def test_ascending_triangle_detection_and_retest():
    """Verifies Ascending Triangle Confirmed Breakout, Retest Entry, and ceiling violation rejection."""
    from patterns.config import ASC_RETEST_LOOKBACK_MIN, ASC_BREAKOUT_PRICE_BUFFER

    asc_bo = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=0.0,
        sup_start=90.0,
        sup_slope=+0.32,
        pre_start_price=74.0,
        pre_end_price=104.0,
        breakout_close_offset=+2.0,
        breakout_vol=1_800_000,
    )
    res_bo = detect_ascending_triangle("ASCBO", "Ascending BO Ltd.", asc_bo, timeframe="daily")
    assert res_bo is not None
    assert res_bo["pattern"] == "Ascending Triangle"
    assert res_bo["status"] == "Confirmed Breakout"
    assert res_bo["resistance_level"] == pytest.approx(110.0, abs=0.9)
    assert res_bo["triangle_overlay"]["kind"] == "ascending"
    assert "rr_ratio" not in res_bo and "stop_loss" not in res_bo

    # Retest Entry after confirmed breakout
    r_offset = max(2, ASC_RETEST_LOOKBACK_MIN)
    bo_gain = max(2.2, 110.0 * (ASC_BREAKOUT_PRICE_BUFFER + 0.018))
    asc_pre_rt = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=0.0,
        sup_start=90.0,
        sup_slope=+0.32,
        pre_start_price=74.0,
        pre_end_price=104.0,
        breakout_close_offset=bo_gain,
        breakout_vol=1_800_000,
    )
    ce_lvl = 110.0
    extra_dates = _build_weekday_dates(len(asc_pre_rt) + r_offset + 5)[-r_offset:]
    pullback_bars = [
        _generate_synthetic_candle(extra_dates[k], ce_lvl + 1.0, ce_lvl + 1.2, ce_lvl + 0.1, ce_lvl + 0.5, 420_000)
        for k in range(r_offset - 1)
    ]
    retest_candle = _generate_synthetic_candle(
        extra_dates[-1], ce_lvl + 0.25, ce_lvl + 1.65, ce_lvl - 0.1, ce_lvl + 1.50, 620_000
    )
    res_rt = detect_ascending_triangle("ASCRT", "Ascending Retest Ltd.", asc_pre_rt + pullback_bars + [retest_candle], timeframe="daily")
    assert res_rt is not None
    assert res_rt["status"] == "Retest Entry"

    # Falling resistance should NOT qualify as Ascending Triangle
    res_dbg = get_ascending_triangle_debug(
        "ASCREJ",
        "Symm Shape Ltd.",
        _build_sym_triangle_candles(res_start=110.0, res_slope=-0.22, sup_start=90.0, sup_slope=+0.22),
        timeframe="daily",
    )
    assert res_dbg["qualified"] is False


def test_falling_wedge_vs_downward_channel_and_flat_bottom_rejection():
    """
    Verifies:
      - Converging Falling Wedge qualifies for detect_falling_wedge (and not Downward Channel)
      - Parallel Downward Channel qualifies for detect_downward_channel (and not Falling Wedge)
      - Flat-bottomed Descending Triangle (sup_slope = 0.0) is REJECTED by Falling Wedge!
    """
    fw_candles = _build_sym_triangle_candles(
        res_start=116.0,
        res_slope=-0.35,
        sup_start=95.0,
        sup_slope=-0.12,
        pre_start_price=72.0,
        pre_end_price=112.0,
        breakout_close_offset=+2.0,
        breakout_vol=1_800_000,
    )
    res_fw = detect_falling_wedge("FWGOOD", "Falling Wedge Ltd.", fw_candles, timeframe="daily")
    assert res_fw is not None
    assert res_fw["pattern"] == "Falling Wedge"
    assert res_fw["status"] == "Confirmed Breakout"
    assert res_fw["triangle_overlay"]["kind"] == "falling_wedge"
    assert detect_downward_channel("FWGOOD", "Falling Wedge Ltd.", fw_candles, timeframe="daily") is None

    dc_candles = _build_sym_triangle_candles(
        res_start=116.0,
        res_slope=-0.25,
        sup_start=96.0,
        sup_slope=-0.24,
        pre_start_price=72.0,
        pre_end_price=112.0,
        breakout_close_offset=+2.0,
        breakout_vol=1_800_000,
    )
    res_dc = detect_downward_channel("DCGOOD", "Downward Channel Ltd.", dc_candles, timeframe="daily")
    assert res_dc is not None
    assert res_dc["pattern"] == "Downward Channel"
    assert res_dc["status"] == "Confirmed Breakout"
    assert res_dc["triangle_overlay"]["kind"] == "downward_channel"
    assert detect_falling_wedge("DCGOOD", "Downward Channel Ltd.", dc_candles, timeframe="daily") is None

    # Flat lower bottom (Descending Triangle) MUST NOT trigger Falling Wedge!
    desc_flat_bottom = _build_sym_triangle_candles(
        res_start=116.0,
        res_slope=-0.30,
        sup_start=92.0,
        sup_slope=0.0,
        pre_start_price=72.0,
        pre_end_price=112.0,
        breakout_close_offset=+2.0,
        breakout_vol=1_800_000,
    )
    assert detect_falling_wedge("DESCTRI", "Desc Triangle Ltd.", desc_flat_bottom, timeframe="daily") is None
    fw_dbg = get_falling_wedge_debug("DESCTRI", "Desc Triangle Ltd.", desc_flat_bottom, timeframe="daily")
    assert fw_dbg["qualified"] is False
    assert get_downward_channel_debug("FWGOOD", "Falling Wedge Ltd.", fw_candles, timeframe="daily")["qualified"] is False


def test_symmetrical_triangle_retest_high_breakout_volume():
    """
    Regression test for Symmetrical Triangle Retest volume bugfix:
    Even when the historical breakout bar printed a massive 4x volume spike,
    coil contraction MUST be measured up to prior_idx (not including the breakout spike!).
    """
    from patterns.config import SYM_RETEST_LOOKBACK_MIN, SYM_BREAKOUT_PRICE_BUFFER

    r_offset = max(2, SYM_RETEST_LOOKBACK_MIN)
    prior_upper = 110.0 - 0.18 * 42
    bo_gain = max(2.6, prior_upper * (SYM_BREAKOUT_PRICE_BUFFER + 0.02))
    base_bo = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=bo_gain,
        breakout_vol=5_500_000,  # Huge breakout spike inside post-coil window!
    )
    last_bar_x = 42 + r_offset
    upper_end = 110.0 - 0.18 * last_bar_x
    extra_dates = _build_weekday_dates(len(base_bo) + r_offset + 5)[-r_offset:]
    mid = [
        _generate_synthetic_candle(extra_dates[k], upper_end + 0.8, upper_end + 1.0, upper_end + 0.1, upper_end + 0.5, 400_000)
        for k in range(r_offset - 1)
    ]
    bounce = _generate_synthetic_candle(extra_dates[-1], upper_end + 0.2, upper_end + 1.5, upper_end + 0.05, upper_end + 1.4, 650_000)
    res_rt = detect_symmetrical_triangle("RTHIGHVOL", "High BO Vol Retest Ltd.", base_bo + mid + [bounce], timeframe="daily")
    assert res_rt is not None
    assert res_rt["status"] == "Retest Entry"
    assert res_rt["vol_ratio"] >= 4.0


# ═══════════════════════════════════════════════════════════════════════════
# 16. GEOMETRY, SPLITS, VOLUME SCALING, MARKET CONTEXT & 44 MA SAFEGUARDS
# ═══════════════════════════════════════════════════════════════════════════
def test_geometry_improvements_and_market_context(monkeypatch):
    """Tests select_boundary_pivots, robust_avg_volume, adjusted_bar_volume, weekly liquidity, split merge & context."""
    # 1. select_boundary_pivots with n=2 MUST still enforce min_span & interior close violation
    closes_50 = [100.0] * 50
    closes_50[20] = 115.0  # Huge violation between span (5, 35)
    slope, intercept, r2, _, touches = select_boundary_pivots(
        [(5, 105.0), (35, 102.0)],
        closes_50,
        tolerance=1.0,
        line_type="upper",
        min_span=10,
        min_r2=0.55,
    )
    assert touches == []  # Interior bar 20 (115.0) invalidated the 2-point upper line

    # Tight span (< min_span) with n=2 must return empty touches
    _, _, _, _, short_t = select_boundary_pivots(
        [(10, 105.0), (14, 104.0)], [100.0] * 30, tolerance=1.0, line_type="upper", min_span=10
    )
    assert short_t == []

    # 2. robust_avg_volume winsorizes single 25x spike outlier at 2.5x median ((19*100k + 250k)/20 = 107.5k vs 220k naive)
    vols = [100_000.0] * 19 + [2_500_000.0] + [110_000.0]
    r_avg = robust_avg_volume(vols, end_idx=20, lookback=20)
    assert r_avg == pytest.approx(107_500.0, rel=0.02)
    assert r_avg < 120_000.0

    # 3. adjusted_bar_volume smooth intraday scaling + holiday guard
    fake_today = dt.datetime(2025, 10, 20, 10, 0, 0)  # Normal Monday at 10:00 IST (~12-16% elapsed)
    monkeypatch.setattr("patterns.geometry.current_ist_dt", lambda: fake_today)
    scaled_morning = adjusted_bar_volume(200_000, "2025-10-20", timeframe="daily")
    assert scaled_morning > 400_000  # Scaled above raw intraday partial volume

    fake_holiday = dt.datetime(2025, 10, 21, 10, 0, 0)  # Listed in NSE_MARKET_HOLIDAYS (Diwali)
    monkeypatch.setattr("patterns.geometry.current_ist_dt", lambda: fake_holiday)
    assert is_nse_trading_day(fake_holiday.date()) is False
    assert adjusted_bar_volume(200_000, "2025-10-21", timeframe="daily") == pytest.approx(200_000.0, abs=1.0)

    # 4. passes_basic_liquidity honors daily_candles on Weekly timeframe
    w_dates = [(dt.date(2024, 1, 5) + dt.timedelta(days=7 * i)).isoformat() for i in range(30)]
    d_dates = _build_weekday_dates(120)
    liquid_weekly = [_generate_synthetic_candle(d, 200.0, 205.0, 195.0, 202.0, 800_000) for d in w_dates]  # Looks like ₹3.2 Cr/day alone
    illiquid_daily = [_generate_synthetic_candle(d, 200.0, 202.0, 198.0, 200.0, 40_000) for d in d_dates]   # Actual ₹0.8 Cr/day (< ₹2 Cr)
    ok_liq, reason_liq = passes_basic_liquidity(liquid_weekly, timeframe="weekly", daily_candles=illiquid_daily)
    assert ok_liq is False and "turnover" in (reason_liq or "").lower()

    # 5. merge_daily_and_weekly_delta returns None on >1.5% historical split mismatch in overlap
    from patterns.geometry import resample_to_weekly
    ex_d = [[d_dates[i], 200.0, 204.0, 196.0, 200.0, 300_000] for i in range(30)]
    ex_w = resample_to_weekly(ex_d)
    split_delta = [[d_dates[i], 100.0, 102.0, 98.0, 100.0, 600_000] for i in range(26, 30)]  # 2:1 split -> 50% diff
    assert merge_daily_and_weekly_delta(ex_d, ex_w, split_delta, max_daily_bars=320) is None

    # Normal delta appends up to max_daily_bars and returns (merged_daily, merged_weekly)
    ok_delta = [
        [d_dates[29], 200.0, 205.0, 198.0, 202.0, 320_000],
        [d_dates[30], 202.0, 206.0, 201.0, 205.0, 410_000],
    ]
    merged_res = merge_daily_and_weekly_delta(ex_d, ex_w, ok_delta, max_daily_bars=320)
    assert merged_res is not None
    merged_d2, merged_w2 = merged_res
    assert len(merged_d2) == 31 and len(merged_w2) >= 1

    # 6. compute_nifty_regime + compute_market_context (Stage-2 & RS vs Nifty)
    d230 = _build_weekday_dates(230)
    bench_up = [_generate_synthetic_candle(d230[i], 22000 + i * 10, 22020 + i * 10, 21980 + i * 10, 22010 + i * 10, 1_000_000) for i in range(230)]
    stock_strong = [_generate_synthetic_candle(d230[i], 100 + i * 0.6, 101 + i * 0.6, 99 + i * 0.6, 100.5 + i * 0.6, 400_000) for i in range(230)]
    regime = compute_nifty_regime(bench_up)
    assert regime is not None and regime["regime"] == "Bullish"
    mctx = compute_market_context(stock_strong, timeframe="daily", benchmark_candles=bench_up)
    assert mctx["stage2"] is True
    assert mctx["above_sma200"] is True
    assert mctx["rs_60d"] is not None and mctx["rs_60d"] > 0


def test_44ma_shooting_star_and_prev_strong_safeguards():
    """Verify shooting star green rejection and Prev Strong rising-MA, distance cap, and bearish reversal checks."""
    dates = _build_weekday_dates(65)
    up_base = [_generate_synthetic_candle(dates[i], 80.0 + i * 0.4, 81.2 + i * 0.4, 79.4 + i * 0.4, 80.3 + i * 0.4, 350_000) for i in range(58)]
    ma_c = calculate_ma44([c[4] for c in up_base])[-1]
    ma_h = calculate_ma44_high([c[2] for c in up_base])[-1]

    # Shooting star: technically close > open, but close in bottom 25% of huge upper wick -> MUST be rejected when green_only=True
    ss_open = ma_c + 0.3
    ss_close = ma_c + 0.5
    ss_low = ma_h - 0.5
    ss_high = ma_c + 8.0
    candles_ss = up_base + [_generate_synthetic_candle(dates[58], ss_open, ss_high, ss_low, ss_close, 500_000)]
    tf_res = analyze_44ma_timeframe(candles_ss, strict_chartink=False, timeframe="daily")
    assert tf_res is not None and tf_res["shooting_star"] is True and tf_res["chartink_qualified"] is False
    assert analyze_44ma_timeframe(candles_ss, strict_chartink=True, timeframe="daily") is None
    assert evaluate_44ma_stock("SS44", "Shooting Star Ltd.", candles_ss, None, rising_only=True, green_only=True) is None

    # Prev Strong Green: must reject > 6% overextension and today heavy bearish reversal
    ps_bar = _generate_synthetic_candle(dates[58], ma_c - 0.5, ma_c + 4.2, ma_c - 0.7, ma_c + 4.0, 600_000)  # strong green
    today_bear_rev = _generate_synthetic_candle(dates[59], ma_c + 4.1, ma_c + 4.2, ma_c + 0.4, ma_c + 0.5, 550_000)  # red bar wiping >50% body
    assert analyze_44ma_prev_strong_timeframe(up_base + [ps_bar, today_bear_rev], timeframe="daily") is None

    # Clean Prev Strong Green holding gently above rising 44 MA -> passes!
    today_hold = _generate_synthetic_candle(dates[59], ma_c + 3.8, ma_c + 4.5, ma_c + 3.5, ma_c + 4.2, 420_000)
    ps_ok = analyze_44ma_prev_strong_timeframe(up_base + [ps_bar, today_hold], timeframe="daily")
    assert ps_ok is not None and ps_ok["distance_pct"] <= 6.0


def test_flask_routes_bootstrap_csv_and_login_rate_limit(monkeypatch):
    """Tests /login CSRF/rate-limit, /api/bootstrap stripped payloads, /api/export/csv & /api/chart."""
    os.environ.setdefault("SITE_PASSWORD", "test-scanner-secret")
    os.environ["SKIP_BG_WARMUP"] = "1"
    import app as scanner_app

    sym_candles = _build_sym_triangle_candles(
        res_start=110.0,
        res_slope=-0.18,
        sup_start=90.0,
        sup_slope=+0.18,
        breakout_close_offset=+1.5,
        breakout_vol=1_800_000,
    )
    d230 = _build_weekday_dates(230)
    bench_candles = [_generate_synthetic_candle(d230[i], 22000 + i * 5, 22020 + i * 5, 21980 + i * 5, 22010 + i * 5, 1_000_000) for i in range(230)]

    with scanner_app._cache_lock:
        scanner_app._daily_cache["TESTSYM"] = sym_candles
        scanner_app._weekly_cache["TESTSYM"] = sym_candles
        scanner_app._daily_fetched_at["TESTSYM"] = 9e9
        scanner_app._daily_cache[scanner_app.BENCHMARK_SYMBOL] = bench_candles
        scanner_app._weekly_cache[scanner_app.BENCHMARK_SYMBOL] = bench_candles
        scanner_app._daily_fetched_at[scanner_app.BENCHMARK_SYMBOL] = 9e9
    scanner_app.clear_scan_caches()

    monkeypatch.setattr(scanner_app, "get_universe", lambda idx: ["TESTSYM"])
    monkeypatch.setattr(scanner_app, "ensure_universe_cached", lambda *a, **k: None)
    monkeypatch.setattr(scanner_app.universe_manager, "ensure_metadata_warm", lambda *a, **k: None)

    client = scanner_app.app.test_client()

    # 1. Unauthenticated API request returns 401
    assert client.get("/api/bootstrap").status_code == 401

    # 2. Brute-force IP rate-limit triggers 429 on 13th bad attempt
    test_ip = "203.0.113.44"
    with scanner_app._login_lock:
        scanner_app._login_attempts.pop(test_ip, None)
    for _ in range(12):
        r_bad = client.post("/login", data={"password": "wrong"}, headers={"X-Forwarded-For": test_ip})
        assert r_bad.status_code == 200
    r_limited = client.post("/login", data={"password": "wrong"}, headers={"X-Forwarded-For": test_ip})
    assert r_limited.status_code == 429
    with scanner_app._login_lock:
        scanner_app._login_attempts.pop(test_ip, None)

    # 3. Valid login succeeds
    r_ok = client.post("/login", data={"password": scanner_app.SITE_PASSWORD}, headers={"X-Forwarded-For": test_ip})
    assert r_ok.status_code == 302

    # 4. /api/bootstrap strips chart overlay bloat and includes market_regime, with zero SL/Target/R:R
    r_boot = client.get("/api/bootstrap?index=nifty500&scope=daily")
    assert r_boot.status_code == 200
    boot_data = json.loads(r_boot.data.decode("utf-8"))
    assert boot_data["market_regime"]["regime"] == "Bullish"
    sym_conf = boot_data["daily"]["symmetrical"]["confirmed"]
    assert len(sym_conf) == 1
    first_item = sym_conf[0]
    assert first_item["symbol"] == "TESTSYM"
    assert "triangle_overlay" not in first_item
    assert "upper_touches" not in first_item
    assert "buy_price" not in first_item and "stop_loss" not in first_item and "rr_ratio" not in first_item

    # 5. /api/export/csv returns valid CSV without SL/Target/R:R columns
    r_csv = client.get("/api/export/csv?index=nifty500&strategy=symmetrical&timeframe=daily")
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.content_type
    csv_text = r_csv.data.decode("utf-8")
    header_line = csv_text.splitlines()[0].lower()
    assert "symbol" in header_line and "overhead resistance" in header_line
    assert "stop loss" not in header_line and "target" not in header_line and "r:r" not in header_line
    assert "TESTSYM" in csv_text

    # 6. /api/chart/<symbol> includes full overlays, ma44_high_line & market_context
    r_chart = client.get("/api/chart/TESTSYM?tf=daily&strategy=symmetrical")
    assert r_chart.status_code == 200
    chart_data = json.loads(r_chart.data.decode("utf-8"))
    assert len(chart_data["ma44_high_line"]) > 0
    assert chart_data["market_context"] is not None
    assert chart_data["symmetrical_pattern"]["triangle_overlay"]["kind"] == "symmetrical"


def test_upstox_analytics_hybrid_integration(monkeypatch, tmp_path):
    """Tests Upstox read-only Analytics token parsing, IST batch OHLC quotes, history sorting & 401 fallback."""
    import gzip as _gz
    import upstox_client
    import app as scanner_app

    sample_inst = [
        {"segment": "NSE_EQ", "trading_symbol": "RELIANCE", "instrument_type": "BE", "instrument_key": "NSE_EQ|BE_WRONG"},
        {"segment": "NSE_EQ", "trading_symbol": "RELIANCE", "instrument_type": "EQ", "instrument_key": "NSE_EQ|INE002A01018"},
        {"segment": "NSE_INDEX", "name": "Nifty 50", "instrument_key": "NSE_INDEX|Nifty 50"},
    ]
    gz_bytes = _gz.compress(json.dumps(sample_inst).encode("utf-8"))
    eq_map, nifty_k = upstox_client._parse_instruments_payload(gz_bytes)
    assert eq_map["RELIANCE"] == "NSE_EQ|INE002A01018"
    assert nifty_k == "NSE_INDEX|Nifty 50"

    # Write mock disk instrument cache so zero CDN download occurs
    inst_file = tmp_path / "upstox_nse_instruments.json.gz"
    inst_file.write_bytes(gz_bytes)

    monkeypatch.setenv("UPSTOX_ANALYTICS_TOKEN", "upstox-test-analytics-jwt")
    monkeypatch.setattr(upstox_client, "_invalid_token_seen", None)
    monkeypatch.setattr(upstox_client, "_eq_key_map", eq_map)
    monkeypatch.setattr(upstox_client, "_index_nifty_key", nifty_k)
    monkeypatch.setattr(upstox_client, "_instruments_loaded_at", 9e9)
    monkeypatch.setattr(upstox_client, "_current_ist_date_str", lambda: "2025-10-21")
    assert upstox_client.is_enabled() is True

    # 2025-10-19T18:30:00Z == 2025-10-20 00:00 IST (prev) and 2025-10-20T18:30:00Z == 2025-10-21 00:00 IST (live)
    ts_prev_ms = int(dt.datetime(2025, 10, 19, 18, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)
    ts_live_ms = int(dt.datetime(2025, 10, 20, 18, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)

    class _MockResp:
        def __init__(self, code, body):
            self.status_code = code
            self._body = body
            self.content = b""
        def json(self):
            return self._body

    calls = []
    class _MockSession:
        def get(self, url, params=None, headers=None, timeout=8):
            calls.append((url, params, headers))
            if "market-quote/ohlc" in url:
                return _MockResp(200, {
                    "status": "success",
                    "data": {
                        "NSE_EQ:RELIANCE": {
                            "instrument_token": "NSE_EQ|INE002A01018",
                            "prev_ohlc": {"open": 1300.0, "high": 1315.0, "low": 1295.0, "close": 1310.0, "volume": 4500000, "ts": ts_prev_ms},
                            "live_ohlc": {"open": 1312.0, "high": 1335.0, "low": 1308.0, "close": 1330.0, "volume": 6200000, "ts": ts_live_ms},
                        }
                    },
                })
            # Descending Upstox historical-candle response -> client must sort ascending
            return _MockResp(200, {
                "status": "success",
                "data": {
                    "candles": [
                        ["2025-10-20T00:00:00+05:30", 1300.0, 1315.0, 1295.0, 1310.0, 4500000, 0],
                        ["2025-10-17T00:00:00+05:30", 1285.0, 1305.0, 1280.0, 1300.0, 4100000, 0],
                    ]
                },
            })

    monkeypatch.setattr(upstox_client, "_get_session", lambda: _MockSession())

    batch = upstox_client.fetch_batch_ohlc(["RELIANCE"], cache_dir=str(tmp_path))
    assert "RELIANCE" in batch
    assert batch["RELIANCE"][0] == ["2025-10-20", 1300.0, 1315.0, 1295.0, 1310.0, 4500000]
    assert batch["RELIANCE"][1] == ["2025-10-21", 1312.0, 1335.0, 1308.0, 1330.0, 6200000]
    assert calls[0][2]["Authorization"] == "Bearer upstox-test-analytics-jwt"

    hist, err = upstox_client.fetch_historical_daily("RELIANCE", days=365, cache_dir=str(tmp_path))
    assert err is None and len(hist) == 2
    assert hist[0][0] == "2025-10-17" and hist[1][0] == "2025-10-20"

    # app._fetch_symbols_batch_stats refreshes warm symbols directly via Upstox batch without Yahoo HTTP
    from patterns.geometry import resample_to_weekly
    d_dates = [d for d in _build_weekday_dates(515, start=dt.date(2023, 11, 1)) if d < "2025-10-20"]
    ex_d = [[d, 1300.0, 1315.0, 1295.0, 1310.0, 4000000] for d in d_dates]
    ex_w = resample_to_weekly(ex_d)
    assert len(ex_d) >= 60 and len(ex_w) >= 95

    monkeypatch.setitem(scanner_app._daily_cache, "RELIANCE", ex_d)
    monkeypatch.setitem(scanner_app._weekly_cache, "RELIANCE", ex_w)
    monkeypatch.setattr(scanner_app, "_fetch_yahoo_chart_bars", lambda *a, **k: pytest.fail("Should not call Yahoo on Upstox batch hit"), raising=False)

    new_cnt, tr_hits, _ = scanner_app._fetch_symbols_batch_stats(["RELIANCE"])
    assert new_cnt == 1 and tr_hits == 0
    assert scanner_app._daily_cache["RELIANCE"][-1][0] == "2025-10-21"
    assert scanner_app._daily_cache["RELIANCE"][-1][4] == 1330.0

    # HTTP 401 cleanly disables invalid token without crashing
    class _Sess401:
        def get(self, *a, **k):
            return _MockResp(401, {"status": "error"})
    monkeypatch.setattr(upstox_client, "_get_session", lambda: _Sess401())
    res_401 = upstox_client.fetch_batch_ohlc(["RELIANCE"], cache_dir=str(tmp_path))
    assert res_401 == {}
    assert upstox_client.is_enabled() is False


def test_market_hours_keepalive_window_and_health(monkeypatch):
    """Verify IST 09:00-16:00 Mon-Fri keep-alive window gating, external ping logic, and /health."""
    os.environ.setdefault("SITE_PASSWORD", "test-scanner-secret")
    os.environ["SKIP_BG_WARMUP"] = "1"
    import app as scanner_app

    # Friday 08:59 IST -> False; 09:00 IST -> True; 16:00 IST -> True; 16:01 IST -> False
    assert scanner_app.is_market_keepalive_window(dt.datetime(2026, 12, 18, 8, 59, 0)) is False
    assert scanner_app.is_market_keepalive_window(dt.datetime(2026, 12, 18, 9, 0, 0)) is True
    assert scanner_app.is_market_keepalive_window(dt.datetime(2026, 12, 18, 12, 30, 0)) is True
    assert scanner_app.is_market_keepalive_window(dt.datetime(2026, 12, 18, 16, 0, 0)) is True
    assert scanner_app.is_market_keepalive_window(dt.datetime(2026, 12, 18, 16, 1, 0)) is False
    # Saturday & Sunday mid-day -> False
    assert scanner_app.is_market_keepalive_window(dt.datetime(2026, 12, 19, 11, 0, 0)) is False
    assert scanner_app.is_market_keepalive_window(dt.datetime(2026, 12, 20, 11, 0, 0)) is False

    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://stock-scanner-example.onrender.com/")
    monkeypatch.delenv("KEEPALIVE_URL", raising=False)
    assert scanner_app.get_keepalive_target_url() == "https://stock-scanner-example.onrender.com/health"

    pinged_urls = []
    class _OkHttpResp:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    monkeypatch.setattr(scanner_app.urllib.request, "urlopen", lambda req, timeout=10: (pinged_urls.append(req.full_url), _OkHttpResp())[1])

    # Outside window -> no ping
    ok_off, reason_off = scanner_app._ping_keepalive_once(dt.datetime(2026, 12, 19, 11, 0, 0))
    assert ok_off is False and reason_off == "outside_market_hours" and pinged_urls == []

    # Inside window -> pings /health
    ok_on, reason_on = scanner_app._ping_keepalive_once(dt.datetime(2026, 12, 18, 10, 15, 0))
    assert ok_on is True and reason_on == "ok:200"
    assert pinged_urls == ["https://stock-scanner-example.onrender.com/health"]

    # /health endpoint works unauthenticated and exposes IST window status
    monkeypatch.setattr(scanner_app, "get_current_ist_time", lambda: dt.datetime(2026, 12, 18, 10, 15, 0))
    client = scanner_app.app.test_client()
    r_health = client.get("/health")
    assert r_health.status_code == 200
    h_data = json.loads(r_health.data.decode("utf-8"))
    assert h_data["status"] == "ok" and h_data["market_hours"] is True and h_data["weekday"] is True


def test_strict_disjoint_sections_and_cash_universe(monkeypatch):
    """
    Verify zero stock overlap across Nifty 500, Smallcap 400, and Cash Stocks (raw + canonical aliases),
    plus Upstox NSE EQ liquidity pre-screening for Cash Stocks.
    """
    import universe_manager
    import upstox_client
    os.environ.setdefault("SITE_PASSWORD", "test-scanner-secret")
    os.environ["SKIP_BG_WARMUP"] = "1"
    import app as scanner_app

    n500 = universe_manager.get_universe("nifty500")
    sc400 = universe_manager.get_universe("smallcap400")
    n500_canon = {universe_manager.canonical_symbol(s) for s in n500}
    sc400_canon = {universe_manager.canonical_symbol(s) for s in sc400}

    assert len(n500) >= 490
    assert len(sc400) > 0
    # Strict zero repeat between Nifty 500 and Smallcap 400
    assert (n500_canon & sc400_canon) == set()
    # Nifty 500 tickers & renamed canonical aliases MUST be rejected in Smallcap 400 and Cash
    for blocked in ("RELIANCE", "TATAMOTORS", "TMPV", "ZOMATO", "ETERNAL", "ABB"):
        ok_sc, _ = universe_manager.passes_section_eligibility(blocked, "smallcap400", None)
        ok_cash, _ = universe_manager.passes_section_eligibility(blocked, "cash", None)
        assert ok_sc is False and ok_cash is False

    # Sample Smallcap 400 symbol (e.g. non-Nifty-500 ticker) passes smallcap400 but is blocked in cash
    sample_sc = sc400[0]
    assert universe_manager.passes_section_eligibility(sample_sc, "smallcap400", None)[0] is True

    # Mock NSE EQ master + batch OHLC quotes for Cash Stocks discovery
    monkeypatch.setenv("UPSTOX_ANALYTICS_TOKEN", "upstox-test-jwt")
    monkeypatch.setattr(upstox_client, "_invalid_token_seen", None)
    monkeypatch.setattr(upstox_client, "_instruments_loaded_at", 9e9)
    monkeypatch.setattr(
        upstox_client,
        "_eq_key_map",
        {
            "RELIANCE": "NSE_EQ|1",
            "TMPV": "NSE_EQ|2",
            sample_sc: "NSE_EQ|3",
            "LIQUIDCASH": "NSE_EQ|4",
            "PENNYCASH": "NSE_EQ|5",
            "ILLIQUID": "NSE_EQ|6",
            "NIFTYBEES": "NSE_EQ|7",
            "SMETINY": "NSE_EQ|8",
        },
    )
    monkeypatch.setattr(
        upstox_client,
        "_eq_type_map",
        {
            "RELIANCE": "EQ",
            "TMPV": "EQ",
            sample_sc: "EQ",
            "LIQUIDCASH": "EQ",
            "PENNYCASH": "EQ",
            "ILLIQUID": "EQ",
            "NIFTYBEES": "EQ",
            "SMETINY": "SM",
        },
    )
    monkeypatch.setattr(
        upstox_client,
        "_eq_name_map",
        {"LIQUIDCASH": "Liquid Cash Industries Ltd."},
    )
    monkeypatch.setattr(
        upstox_client,
        "fetch_batch_ohlc",
        lambda syms, **kw: {
            s: (
                [["2026-12-17", 148.0, 152.0, 147.0, 150.0, 400_000]] if s == "LIQUIDCASH"  # 6 Cr turnover
                else [["2026-12-17", 14.0, 16.0, 13.5, 15.0, 4_000_000]] if s == "PENNYCASH"  # < Rs 28
                else [["2026-12-17", 99.0, 101.0, 98.0, 100.0, 20_000]]                      # 0.2 Cr illiquid
            )
            for s in syms
        },
    )

    try:
        cash_list = scanner_app._ensure_cash_universe_ready(force=True)
        assert cash_list == ["LIQUIDCASH"]
        cash_canon = {universe_manager.canonical_symbol(s) for s in cash_list}
        assert (cash_canon & n500_canon) == set()
        assert (cash_canon & sc400_canon) == set()
        assert scanner_app._is_tracked_symbol("LIQUIDCASH") is True
        assert scanner_app.get_company_name("LIQUIDCASH") == "Liquid Cash Industries Ltd."
        assert universe_manager.passes_section_eligibility(sample_sc, "cash", None)[0] is False
        assert universe_manager.passes_section_eligibility("LIQUIDCASH", "cash", None)[0] is True
    finally:
        universe_manager.set_cash_universe([])












