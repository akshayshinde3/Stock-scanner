"""
patterns/uptrend_pause.py — Established Uptrend + Minimum 3-Bar Pause Scanner
=============================================================================
Identifies stocks in a clear, established bullish uptrend that have entered a
short consolidation/pause phase of at least 3 consecutive bars (3–4 bars)
characterized by Doji or small-bodied indecision candles inside a narrow range.

Strictly excludes 1–2 bar pauses as well as sideways, bearish, and
downtrending stocks across both Daily and Weekly timeframes.
"""

from typing import Any, Dict, List, Optional, Tuple

from patterns.config import (
    PAUSE_MIN_BARS,
    PAUSE_MAX_BARS,
    PAUSE_DAILY_MIN_HISTORY,
    PAUSE_WEEKLY_MIN_HISTORY,
    PAUSE_DAILY_FAST_MA_PERIOD,
    PAUSE_DAILY_SLOW_MA_PERIOD,
    PAUSE_WEEKLY_FAST_MA_PERIOD,
    PAUSE_WEEKLY_SLOW_MA_PERIOD,
    PAUSE_DAILY_TREND_LOOKBACK,
    PAUSE_WEEKLY_TREND_LOOKBACK,
    PAUSE_DAILY_MIN_TREND_GAIN,
    PAUSE_WEEKLY_MIN_TREND_GAIN,
    PAUSE_DAILY_MIN_MOMENTUM,
    PAUSE_WEEKLY_MIN_MOMENTUM,
    PAUSE_DAILY_MAX_RANGE_PCT,
    PAUSE_WEEKLY_MAX_RANGE_PCT,
    PAUSE_DAILY_MAX_CLOSE_SPREAD_PCT,
    PAUSE_WEEKLY_MAX_CLOSE_SPREAD_PCT,
    PAUSE_DAILY_MAX_BODY_PCT,
    PAUSE_WEEKLY_MAX_BODY_PCT,
    PAUSE_DOJI_MAX_BODY_RATIO,
    PAUSE_MAX_RANGE_ATR_MULT,
)
from patterns.geometry import atr


def _sma_series(values: List[float], period: int) -> List[Optional[float]]:
    n = len(values)
    if n < period or period <= 0:
        return [None] * n
    out: List[Optional[float]] = [None] * (period - 1)
    win_sum = sum(values[:period])
    out.append(win_sum / period)
    for i in range(period, n):
        win_sum += values[i] - values[i - period]
        out.append(win_sum / period)
    return out


def _check_established_uptrend(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    sma_fast: List[Optional[float]],
    sma_slow: List[Optional[float]],
    pause_start: int,
    is_weekly: bool,
    fast_period: int,
    slow_period: int,
) -> Tuple[bool, Optional[float], Optional[str]]:
    """
    Strictly verifies an established bullish uptrend prior to and through the pause,
    rejecting sideways, bearish, and downtrending stocks.
    Returns (passed, trend_gain_pct, reject_reason).
    """
    n = len(closes)
    last_idx = n - 1
    pre_idx = pause_start - 1
    if pre_idx < slow_period + 8:
        return False, None, "Insufficient bars before pause for moving average trend validation."

    fast_now = sma_fast[last_idx]
    slow_now = sma_slow[last_idx]
    fast_pre = sma_fast[pre_idx]
    slow_pre = sma_slow[pre_idx]

    slope_step_fast = 3 if is_weekly else 5
    slope_step_slow = 5 if is_weekly else 10
    fast_prev_k = sma_fast[max(0, last_idx - slope_step_fast)]
    slow_prev_k = sma_slow[max(0, last_idx - slope_step_slow)]

    if None in (fast_now, slow_now, fast_pre, slow_pre, fast_prev_k, slow_prev_k):
        return False, None, "Moving average values unavailable."

    cur_close = closes[-1]
    pre_close = closes[pre_idx]

    # 1. Bullish MA alignment: Price > Fast SMA > Slow SMA
    if not (cur_close > fast_now and fast_now > slow_now):
        return False, None, (
            f"Not in bullish MA alignment (Close ₹{cur_close:.2f}, SMA{fast_period} ₹{fast_now:.2f}, SMA{slow_period} ₹{slow_now:.2f})."
        )
    if not (pre_close > fast_pre and fast_pre > slow_pre):
        return False, None, f"Prior trend before pause lacked Close > SMA{fast_period} > SMA{slow_period} bullish alignment."

    # 2. Both Fast and Slow MAs must be strictly rising (rejects sideways & downtrends)
    if fast_now <= fast_prev_k or fast_now < sma_fast[last_idx - 1]:
        return False, None, f"{fast_period}-period SMA is not rising (sideways or weakening momentum)."
    if slow_now <= slow_prev_k:
        return False, None, f"{slow_period}-period SMA is flat or falling (not an established uptrend)."

    # 3. Higher highs & higher lows progression over pre-pause lookback
    trend_lookback = PAUSE_WEEKLY_TREND_LOOKBACK if is_weekly else PAUSE_DAILY_TREND_LOOKBACK
    t_start = max(0, pause_start - trend_lookback)
    t_len = pause_start - t_start
    if t_len < (10 if is_weekly else 16):
        return False, None, "Insufficient pre-pause trend window."

    mid = t_start + (t_len // 2)
    early_low = min(lows[t_start:mid])
    early_high = max(highs[t_start:mid])
    late_low = min(lows[mid:pause_start])
    late_high = max(highs[mid:pause_start])

    if late_low <= early_low * 1.005 or late_high <= early_high * 1.005:
        return False, None, "Lacks clear higher-high / higher-low uptrend structure (sideways or weak trend)."

    # 4. Meaningful net uptrend gain & recent momentum
    min_trend_gain = PAUSE_WEEKLY_MIN_TREND_GAIN if is_weekly else PAUSE_DAILY_MIN_TREND_GAIN
    min_momentum = PAUSE_WEEKLY_MIN_MOMENTUM if is_weekly else PAUSE_DAILY_MIN_MOMENTUM
    trend_gain = (pre_close - early_low) / early_low if early_low > 0 else 0.0
    if trend_gain < min_trend_gain:
        return False, None, (
            f"Uptrend advance +{trend_gain * 100:.1f}% below required +{min_trend_gain * 100:.0f}% threshold."
        )

    mom_bars = 10 if is_weekly else 20
    mom_ref_idx = max(0, pause_start - mom_bars)
    mom_ref_close = closes[mom_ref_idx]
    mom_gain = (pre_close - mom_ref_close) / mom_ref_close if mom_ref_close > 0 else 0.0
    if mom_gain < min_momentum:
        return False, None, (
            f"Recent {mom_bars}-bar momentum +{mom_gain * 100:.1f}% too weak/sideways (requires >= +{min_momentum * 100:.0f}%)."
        )

    # 5. Majority of pre-pause closes stayed above SMA20 (sustained uptrend, not choppy range)
    check_start = max(0, pause_start - mom_bars)
    above_ma_cnt = sum(
        1 for k in range(check_start, pause_start)
        if sma_fast[k] is not None and closes[k] > sma_fast[k]
    )
    if above_ma_cnt < int(0.70 * (pause_start - check_start)):
        return False, None, "Price spent too much time below SMA20 prior to pause (choppy/sideways action)."

    # 6. Near macro highs (not a dead-cat bounce inside a deeper bear market)
    macro_win = min(n, 30 if is_weekly else 65)
    macro_high = max(highs[-macro_win:])
    max_drawdown = 0.10 if is_weekly else 0.08
    if macro_high > 0 and cur_close < macro_high * (1.0 - max_drawdown):
        return False, None, (
            f"Close ₹{cur_close:.2f} is > {max_drawdown * 100:.0f}% below recent high ₹{macro_high:.2f}."
        )

    # 7. Fresh entry into pause: recent 3-bar impulse before pause must show directional progress
    pre_step_idx = max(0, pause_start - 4)
    if closes[pre_idx] <= closes[pre_step_idx] and max(highs[pre_step_idx:pause_start]) <= highs[pre_step_idx]:
        return False, None, "No fresh upward push immediately preceding the pause."

    return True, round(trend_gain * 100.0, 2), None


def _evaluate_pause_window(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    vols: List[float],
    pause_start: int,
    cur_atr: float,
    avg_20_vol: float,
    is_weekly: bool,
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
    """
    Validates a minimum 3-bar pause window ending at the latest candle:
      - Every bar is a Doji or small-bodied candle (temporary indecision)
      - Combined price movement stays within a narrow, defined horizontal range
      - Consecutive pause bars overlap and stay smaller than pre-pause trend bars
    """
    pause_len = len(closes) - pause_start
    if pause_len < PAUSE_MIN_BARS or pause_len > PAUSE_MAX_BARS:
        return False, None, f"Pause phase must last at least {PAUSE_MIN_BARS} consecutive bars (1–2 bars excluded)."

    p_opens = opens[pause_start:]
    p_highs = highs[pause_start:]
    p_lows = lows[pause_start:]
    p_closes = closes[pause_start:]
    p_vols = vols[pause_start:]

    if any(v <= 0 for v in p_vols):
        return False, None, "Zero-volume bar detected inside pause."

    pause_high = max(p_highs)
    pause_low = min(p_lows)
    if pause_low <= 0 or pause_high <= pause_low:
        return False, None, "Flat or invalid pause price range."

    pause_range = pause_high - pause_low
    pause_range_pct = (pause_range / pause_low) * 100.0

    # Reject frozen/no-movement data (< 0.2%)
    if pause_range_pct < 0.20:
        return False, None, "Pause range is completely flat/illiquid (< 0.2%)."

    max_range_pct = PAUSE_WEEKLY_MAX_RANGE_PCT if is_weekly else PAUSE_DAILY_MAX_RANGE_PCT
    if pause_range_pct > max_range_pct:
        return False, None, (
            f"Pause range {pause_range_pct:.2f}% exceeds narrow limit ({max_range_pct:.1f}%)."
        )

    if cur_atr > 0 and pause_range > (PAUSE_MAX_RANGE_ATR_MULT * cur_atr):
        return False, None, (
            f"Pause range ₹{pause_range:.2f} too wide relative to ATR ({pause_range / cur_atr:.2f}x > {PAUSE_MAX_RANGE_ATR_MULT:.2f}x)."
        )

    # Closes inside the pause must remain tightly clustered
    close_min = min(p_closes)
    close_max = max(p_closes)
    close_spread_pct = ((close_max - close_min) / close_min) * 100.0 if close_min > 0 else 99.0
    max_close_spread = PAUSE_WEEKLY_MAX_CLOSE_SPREAD_PCT if is_weekly else PAUSE_DAILY_MAX_CLOSE_SPREAD_PCT
    if close_spread_pct > max_close_spread:
        return False, None, (
            f"Pause closes spread {close_spread_pct:.2f}% exceeds narrow limit ({max_close_spread:.1f}%)."
        )

    # Consecutive bars in the pause must overlap horizontally (not a clean step trend)
    for k in range(1, pause_len):
        ov = min(p_highs[k], p_highs[k - 1]) - max(p_lows[k], p_lows[k - 1])
        if ov < 0:
            return False, None, "Pause bars gapped apart instead of consolidating in a defined narrow range."

    # Also ensure the pause doesn't simply continue an already-long sideways stall:
    # Check that pause didn't already exist as 5+ flat bars before pause_start
    if pause_start >= 4:
        pre_4_high = max(highs[pause_start - 4 : pause_start])
        pre_4_low = min(lows[pause_start - 4 : pause_start])
        if pre_4_high <= pause_high * 1.004 and pre_4_low >= pause_low * 0.996:
            return False, None, "Consolidation already lasted 7+ bars (not a short pause)."

    # Check Doji / small-bodied candle criteria for every bar in the pause
    max_body_pct = PAUSE_WEEKLY_MAX_BODY_PCT if is_weekly else PAUSE_DAILY_MAX_BODY_PCT
    doji_count = 0
    body_pcts: List[float] = []
    bodies: List[float] = []

    for o, h, l, c in zip(p_opens, p_highs, p_lows, p_closes):
        body = abs(c - o)
        rng = h - l
        body_pct = (body / c) * 100.0 if c > 0 else 99.0
        body_ratio = (body / rng) if rng > 0 else 0.0

        is_doji = body_ratio <= PAUSE_DOJI_MAX_BODY_RATIO and body_pct <= (max_body_pct * 0.85)
        is_small_body = body_pct <= max_body_pct and (cur_atr <= 0 or body <= 0.70 * cur_atr) and body_ratio <= 0.58

        if not (is_doji or is_small_body):
            return False, None, (
                f"Pause contains a large candle body ({body_pct:.2f}%, ratio {body_ratio:.2f}) instead of Doji/small body."
            )

        if is_doji:
            doji_count += 1
        body_pcts.append(body_pct)
        bodies.append(body)

    avg_pause_body = sum(bodies) / pause_len
    avg_body_pct = sum(body_pcts) / pause_len

    # Require clear indecision signature: either at least 1 Doji OR very small avg body vs ATR
    if doji_count == 0 and cur_atr > 0 and avg_pause_body > (0.45 * cur_atr):
        return False, None, "Pause lacks Doji or tight small-bodied indecision candles."

    # Pre-pause impulse bars (6 bars before pause) should have larger average body than the pause,
    # and the first pause bar itself must show genuine body contraction (prevents 2-bar pauses from grabbing bar -3)
    pre_b_start = max(0, pause_start - 6)
    pre_bodies = [abs(closes[i] - opens[i]) for i in range(pre_b_start, pause_start)]
    avg_pre_body = (sum(pre_bodies) / len(pre_bodies)) if pre_bodies else avg_pause_body
    if avg_pre_body > 0 and avg_pause_body > (0.80 * max(avg_pre_body, cur_atr * 0.65)):
        return False, None, "Pause candle bodies did not contract relative to prior uptrend bars."
    if avg_pre_body > 0 and bodies[0] > (0.80 * avg_pre_body):
        return False, None, "First bar of pause window did not contract vs prior trend (fewer than 3 pause bars)."
    if cur_atr > 0 and bodies[0] > (0.50 * cur_atr) and (bodies[0] / max(1e-9, p_highs[0] - p_lows[0])) > PAUSE_DOJI_MAX_BODY_RATIO:
        return False, None, "First bar of pause window is not an indecision/small-body pause candle."

    # Reject heavy-volume bearish distribution candle inside the pause
    pause_mid = (pause_high + pause_low) / 2.0
    for o, c, v in zip(p_opens, p_closes, p_vols):
        if c < o and c < pause_mid and avg_20_vol > 0 and v > (1.8 * avg_20_vol):
            return False, None, "Heavy-volume bearish selling candle detected during pause."

    avg_pause_vol = sum(p_vols) / pause_len
    vol_ratio = round(avg_pause_vol / avg_20_vol, 2) if avg_20_vol > 0 else 1.0

    return True, {
        "pause_len": pause_len,
        "pause_high": round(pause_high, 2),
        "pause_low": round(pause_low, 2),
        "pause_range_pct": round(pause_range_pct, 2),
        "doji_count": doji_count,
        "avg_body_pct": round(avg_body_pct, 2),
        "vol_ratio": vol_ratio,
    }, None


def detect_uptrend_pause(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    collect_diagnostics: bool = False,
) -> Any:
    """
    Detects stocks in a clear, established bullish uptrend that have entered a
    2–3 bar pause with Doji or small-bodied candles inside a narrow defined range.
    Returns setup dict or None (strictly matching stocks only).
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = tf_norm == "weekly"
    min_hist = PAUSE_WEEKLY_MIN_HISTORY if is_weekly else PAUSE_DAILY_MIN_HISTORY

    n = len(candles) if candles else 0
    if n < min_hist:
        reason = f"Insufficient history: {n} {tf_norm} bars available, requires at least {min_hist}."
        return (None, [reason]) if collect_diagnostics else None

    opens = [float(c[1]) for c in candles]
    highs = [float(c[2]) for c in candles]
    lows = [float(c[3]) for c in candles]
    closes = [float(c[4]) for c in candles]
    vols = [float(c[5]) for c in candles]
    dates = [str(c[0])[:10] for c in candles]

    cmp_price = closes[-1]
    if cmp_price <= 20.0 or vols[-1] <= 0:
        reason = "Excluded: CMP <= ₹20 or zero latest trading volume."
        return (None, [reason]) if collect_diagnostics else None

    vol_20 = vols[-21:-1] if n > 20 else vols[:-1]
    avg_20_vol = (sum(vol_20) / len(vol_20)) if vol_20 else vols[-1]
    if avg_20_vol <= 0:
        return (None, ["Insufficient average volume."]) if collect_diagnostics else None

    fast_period = PAUSE_WEEKLY_FAST_MA_PERIOD if is_weekly else PAUSE_DAILY_FAST_MA_PERIOD
    slow_period = PAUSE_WEEKLY_SLOW_MA_PERIOD if is_weekly else PAUSE_DAILY_SLOW_MA_PERIOD
    sma_fast = _sma_series(closes, fast_period)
    sma_slow = _sma_series(closes, slow_period)
    diag_reasons: List[str] = []

    # Check longest short pause first down to PAUSE_MIN_BARS (strictly >= 3 bars; 1-2 bars excluded)
    for pause_len in range(PAUSE_MAX_BARS, PAUSE_MIN_BARS - 1, -1):
        pause_start = n - pause_len
        if pause_start < slow_period + 8:
            continue

        pre_atr = atr(candles[:pause_start], period=14)
        trend_ok, trend_gain_pct, trend_err = _check_established_uptrend(
            opens, highs, lows, closes, sma_fast, sma_slow, pause_start, is_weekly, fast_period, slow_period
        )
        if not trend_ok:
            if trend_err:
                diag_reasons.append(trend_err)
            continue

        pause_ok, p_info, pause_err = _evaluate_pause_window(
            opens, highs, lows, closes, vols, pause_start, pre_atr, avg_20_vol, is_weekly
        )
        if not pause_ok:
            if pause_err:
                diag_reasons.append(pause_err)
            continue

        # Ensure pause stays well supported near SMA20
        fast_now = sma_fast[-1] or cmp_price
        if p_info["pause_low"] < (fast_now * 0.985):
            diag_reasons.append("Pause low dipped below 20-period SMA support.")
            continue

        doji_cnt = p_info["doji_count"]
        if doji_cnt > 0:
            status = f"{pause_len}-Bar Pause ({doji_cnt} Doji)"
        else:
            status = f"{pause_len}-Bar Small-Body Pause"

        dist_from_high = round(((cmp_price - p_info["pause_high"]) / p_info["pause_high"]) * 100.0, 2)
        start_date = dates[pause_start]
        end_date = dates[-1]

        conf = 76
        if doji_cnt >= 1:
            conf += 6
        if doji_cnt >= 2:
            conf += 4
        if p_info["pause_range_pct"] <= (2.5 if not is_weekly else 4.5):
            conf += 6
        if p_info["vol_ratio"] < 0.85:
            conf += 4
        conf = min(98, conf)

        setup = {
            "symbol": symbol,
            "company": company,
            "pattern": "Uptrend Pause",
            "status": status,
            "is_confirmed": True,
            "cmp": round(cmp_price, 2),
            "pause_high": p_info["pause_high"],
            "pause_low": p_info["pause_low"],
            "resistance_level": p_info["pause_high"],
            "support_level": p_info["pause_low"],
            "pause_range_pct": p_info["pause_range_pct"],
            "pause_bars": pause_len,
            "pattern_bars": pause_len,
            "formation_bars": pause_len,
            "doji_count": doji_cnt,
            "avg_body_pct": p_info["avg_body_pct"],
            "trend_gain_pct": trend_gain_pct,
            "vol_ratio": p_info["vol_ratio"],
            "confidence": conf,
            "distance_pct": dist_from_high,
            "abs_distance": abs(dist_from_high),
            "timeframe": timeframe.capitalize(),
            "breakout_date": end_date,
            "pattern_start_date": start_date,
            "pattern_end_date": end_date,
            "sparkline": [round(c, 2) for c in closes[-12:]],
            "upper_line_points": [
                {"time": start_date, "value": p_info["pause_high"]},
                {"time": end_date, "value": p_info["pause_high"]},
            ],
            "lower_line_points": [
                {"time": start_date, "value": p_info["pause_low"]},
                {"time": end_date, "value": p_info["pause_low"]},
            ],
            "markers": [
                {
                    "time": end_date,
                    "position": "belowBar",
                    "color": "#2962ff",
                    "shape": "circle",
                    "text": f"{pause_len}B PAUSE",
                    "size": 1,
                }
            ],
            "reject_reasons": [],
        }

        if collect_diagnostics:
            return setup, [
                f"✓ Established Uptrend: Close > SMA{fast_period} > SMA{slow_period} (both rising), +{trend_gain_pct:.1f}% trend advance.",
                f"✓ {status}: Narrow {p_info['pause_range_pct']:.2f}% range (₹{p_info['pause_low']:.2f}–₹{p_info['pause_high']:.2f}), avg body {p_info['avg_body_pct']:.2f}%.",
            ]
        return setup

    if collect_diagnostics:
        seen = set()
        unique_reasons = [r for r in diag_reasons if not (r in seen or seen.add(r))]
        if not unique_reasons:
            unique_reasons = [
                f"Does not match strict established uptrend + minimum {PAUSE_MIN_BARS}-bar narrow Doji/small-body pause on {tf_norm} timeframe."
            ]
        return None, unique_reasons
    return None


def get_uptrend_pause_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Diagnostic helper for /api/debug/<symbol>?strategy=uptrend_pause."""
    setup, reasons = detect_uptrend_pause(
        symbol, company, candles, timeframe=timeframe, collect_diagnostics=True
    )
    if setup:
        return {
            "qualified": True,
            "pre_setup_qualified": False,
            "stage": "UPTREND PAUSE",
            "setup": setup,
            "reject_reasons": reasons,
        }
    return {
        "qualified": False,
        "pre_setup_qualified": False,
        "stage": None,
        "setup": None,
        "reject_reasons": reasons,
    }
