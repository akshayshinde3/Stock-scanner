"""
patterns/high_52w.py — 52-Week High Breakout & Near-52W-High Detector
=====================================================================
Detects stocks making a fresh 52-Week High (Breakout / New 52W High)
or consolidating tightly near their 52-Week High (Forming Watchlist)
across Daily and Weekly timeframes.
"""

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

from patterns.config import (
    HIGH52_MIN_DAILY_BARS,
    HIGH52_MIN_WEEKLY_BARS,
    HIGH52_NEAR_BAND_PCT,
    HIGH52_CLOSE_HOLD_MIN_PCT,
    HIGH52_BREAKOUT_VOL_MULT_DAILY,
    HIGH52_BREAKOUT_VOL_MULT_WEEKLY,
    HIGH52_MIN_BREAKOUT_BODY_RATIO,
    MAX_BREAKOUT_GAP_OPEN_PCT,
)
from patterns.geometry import atr, adjusted_bar_volume, passes_basic_liquidity


def _get_52w_window(candles: list, is_weekly: bool) -> list:
    """
    Returns the 52-week lookback slice ending at the latest candle.
      - Weekly: last 52 weekly bars
      - Daily: candles within 365 calendar days of latest bar (fallback: 252 bars)
    """
    if not candles:
        return []
    if is_weekly:
        return candles[-52:] if len(candles) > 52 else candles

    try:
        latest_d = dt.date.fromisoformat(str(candles[-1][0])[:10])
        cutoff_str = (latest_d - dt.timedelta(days=365)).isoformat()
        idx = 0
        for i, c in enumerate(candles):
            if str(c[0])[:10] >= cutoff_str:
                idx = i
                break
        window = candles[idx:]
        if len(window) >= 120:
            return window
    except Exception:
        pass
    return candles[-252:] if len(candles) > 252 else candles


def detect_high_52w(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    collect_diagnostics: bool = False,
) -> Any:
    """
    Detects 52-Week High setups on Daily or Weekly candles:
      - '52W High Breakout': latest close > prior 52W high
      - 'New 52W High': latest high >= prior 52W high and close holds >= 98.5% of 52W high
      - 'Near 52W High' (Forming): close within HIGH52_NEAR_BAND_PCT (4%) below prior 52W high
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = tf_norm == "weekly"
    min_bars = HIGH52_MIN_WEEKLY_BARS if is_weekly else HIGH52_MIN_DAILY_BARS
    total_candles = len(candles) if candles else 0

    if total_candles < min_bars:
        reason = f"Insufficient history: {total_candles} bars available, requires at least {min_bars} bars."
        return (None, [reason]) if collect_diagnostics else None

    liq_ok, liq_err = passes_basic_liquidity(candles, timeframe=tf_norm)
    if not liq_ok:
        return (None, [liq_err or "Failed liquidity filter."]) if collect_diagnostics else None

    window = _get_52w_window(candles, is_weekly=is_weekly)
    if len(window) < 20:
        reason = f"Insufficient 52-week window bars: {len(window)}."
        return (None, [reason]) if collect_diagnostics else None

    prior_window = window[:-1]
    prior_highs = [float(c[2]) for c in prior_window]
    prior_52w_high = max(prior_highs)
    if prior_52w_high <= 0:
        return (None, ["Invalid prior 52-week high price."]) if collect_diagnostics else None

    # Locate bar index in prior_window where prior_52w_high occurred (most recent occurrence)
    prior_high_idx = 0
    for idx in range(len(prior_highs) - 1, -1, -1):
        if prior_highs[idx] == prior_52w_high:
            prior_high_idx = idx
            break

    high_52w = max(prior_52w_high, float(window[-1][2]))
    low_52w = min(float(c[3]) for c in window)

    cur = window[-1]
    cur_date = str(cur[0])[:10]
    cur_open = float(cur[1])
    cur_high = float(cur[2])
    cur_low = float(cur[3])
    cur_close = float(cur[4])
    cur_vol = float(cur[5])

    if cur_close <= 0 or cur_vol <= 0 or cur_high <= cur_low:
        reason = "Invalid latest price, zero trading volume, or zero-range locked bar."
        return (None, [reason]) if collect_diagnostics else None

    # Average 20-bar volume prior to current bar + time-normalized live bar volume
    vol_slice = [float(c[5]) for c in window[-21:-1]] if len(window) > 1 else [cur_vol]
    avg_vol = (sum(vol_slice) / len(vol_slice)) if vol_slice else cur_vol
    eff_cur_vol = adjusted_bar_volume(cur_vol, cur_date, timeframe=tf_norm)
    vol_ratio = round(eff_cur_vol / avg_vol, 2) if avg_vol > 0 else 1.0
    req_vol_mult = HIGH52_BREAKOUT_VOL_MULT_WEEKLY if is_weekly else HIGH52_BREAKOUT_VOL_MULT_DAILY

    # Previous close for bar change %
    prev_close = float(window[-2][4]) if len(window) >= 2 else cur_open
    day_change_pct = round(((cur_close - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    # Strict breakout quality: strong green close, small upper wick, no gap exhaustion, and volume surge
    status = None
    is_confirmed = False
    cur_rng = cur_high - cur_low
    body_ratio = (cur_close - cur_open) / cur_rng
    close_pos = (cur_close - cur_low) / cur_rng
    upper_wick_ratio = max(0.0, cur_high - max(cur_open, cur_close)) / cur_rng
    is_strong_green_bo = (
        cur_close > cur_open
        and body_ratio >= HIGH52_MIN_BREAKOUT_BODY_RATIO
        and close_pos >= 0.50
        and upper_wick_ratio <= 0.45
        and cur_open <= (prior_52w_high * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
    )
    has_vol_expansion = vol_ratio >= req_vol_mult
    failed_52w_reversal = (cur_high >= prior_52w_high * 1.003 and cur_close < cur_open and cur_close < prior_52w_high)

    # Constructive 44 SMA trend check for Near 52W High watchlist
    all_closes = [float(c[4]) for c in candles]
    constructive_trend = True
    if len(all_closes) >= 50:
        ma44_now = sum(all_closes[-44:]) / 44.0
        ma44_prev5 = sum(all_closes[-49:-5]) / 44.0
        if cur_close < (ma44_now * 0.99) or ma44_now < (ma44_prev5 * 0.995):
            constructive_trend = False

    heavy_red_distribution = (
        cur_close < cur_open
        and (((cur_open - cur_close) / max(1e-9, cur_open)) >= 0.015 or close_pos <= 0.30)
    )

    extra_reject_reason = None
    if cur_close > prior_52w_high:
        if is_strong_green_bo and has_vol_expansion:
            status = "52W High Breakout"
            is_confirmed = True
        elif not is_strong_green_bo:
            extra_reject_reason = (
                f"Close ₹{cur_close:.2f} above 52W High rejected: weak/red candle or excessive gap-up opening."
            )
        else:
            extra_reject_reason = (
                f"52W High breakout lacked required volume surge ({vol_ratio:.2f}x < {req_vol_mult:.2f}x 20B avg)."
            )
    elif cur_high >= prior_52w_high and cur_close >= prior_52w_high and cur_close >= (high_52w * HIGH52_CLOSE_HOLD_MIN_PCT):
        if is_strong_green_bo and has_vol_expansion:
            status = "New 52W High"
            is_confirmed = True
        elif not is_strong_green_bo:
            extra_reject_reason = "New 52W High rejected: weak close / red bar."
        else:
            extra_reject_reason = (
                f"New 52W High lacked volume confirmation ({vol_ratio:.2f}x < {req_vol_mult:.2f}x 20B avg)."
            )
    elif (
        not failed_52w_reversal
        and not heavy_red_distribution
        and constructive_trend
        and cur_close < prior_52w_high
        and cur_close >= (prior_52w_high * (1.0 - HIGH52_NEAR_BAND_PCT))
    ):
        status = "Near 52W High"
        is_confirmed = False

    if status is None:
        dist_from_high = ((cur_close - high_52w) / high_52w) * 100.0
        reason = extra_reject_reason or (
            f"Close ₹{cur_close:.2f} is {abs(dist_from_high):.2f}% below 52W High ₹{high_52w:.2f}, "
            f"or failed green-candle / constructive trend criteria."
        )
        return (None, [reason]) if collect_diagnostics else None

    # Formation metrics: base bars since prior 52W high & count of bars testing near 52W high (within 2%)
    bars_since_high = (len(window) - 1) - prior_high_idx
    test_lookback = min(len(prior_window), 60 if not is_weekly else 20)
    near_threshold = prior_52w_high * 0.98
    test_count = sum(1 for c in prior_window[-test_lookback:] if float(c[2]) >= near_threshold)

    pct_from_high = round(((cur_close - high_52w) / high_52w) * 100.0, 2)
    pct_from_prior_high = round(((cur_close - prior_52w_high) / prior_52w_high) * 100.0, 2)
    pct_above_low = round(((cur_close - low_52w) / low_52w) * 100.0, 2) if low_52w > 0 else 0.0

    # Chart horizontal reference line at prior 52W high (capped to last 100 bars so it fits cleanly on chart)
    line_start_idx = max(0, min(prior_high_idx, len(window) - 10))
    if (len(window) - 1 - line_start_idx) > 110:
        line_start_idx = len(window) - 110
    line_start_date = str(window[line_start_idx][0])[:10]
    upper_line_points = [
        {"time": line_start_date, "value": round(prior_52w_high, 2)},
        {"time": cur_date, "value": round(prior_52w_high, 2)},
    ]

    markers = []
    if is_confirmed:
        markers.append({
            "time": cur_date,
            "position": "aboveBar",
            "color": "#089981",
            "shape": "arrowDown",
            "text": "52W HIGH",
            "size": 2,
        })

    closes_tail = [round(float(c[4]), 2) for c in window[-12:]]
    cur_atr = atr(window, period=14)

    setup = {
        "symbol": symbol,
        "company": company,
        "pattern": "52 Week High",
        "status": status,
        "is_confirmed": is_confirmed,
        "cmp": round(cur_close, 2),
        "high_52w": round(high_52w, 2),
        "prior_52w_high": round(prior_52w_high, 2),
        "low_52w": round(low_52w, 2),
        "resistance_level": round(prior_52w_high, 2),
        "support_level": round(low_52w, 2),
        "distance_pct": pct_from_prior_high,
        "pct_from_52w_high": pct_from_high,
        "abs_distance": abs(pct_from_prior_high),
        "pct_above_52w_low": pct_above_low,
        "day_change_pct": day_change_pct,
        "volume": int(cur_vol),
        "vol_ratio": vol_ratio,
        "formation_bars": bars_since_high,
        "pattern_bars": bars_since_high,
        "touches": test_count,
        "atr": round(cur_atr, 2),
        "timeframe": timeframe.capitalize(),
        "breakout_date": cur_date if is_confirmed else None,
        "pattern_end_date": cur_date,
        "sparkline": closes_tail,
        "upper_line_points": upper_line_points,
        "lower_line_points": [],
        "markers": markers,
        "reject_reasons": [],
    }

    if collect_diagnostics:
        reasons = [
            f"✓ 52W High Window: {len(window)} {tf_norm} bars (52W High: ₹{high_52w:.2f}, Low: ₹{low_52w:.2f}).",
            f"✓ Status '{status}': CMP ₹{cur_close:.2f} ({pct_from_prior_high:+.2f}% vs prior 52W High ₹{prior_52w_high:.2f}, Vol {vol_ratio:.2f}x).",
        ]
        return setup, reasons
    return setup


def get_high_52w_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Diagnostic helper for /api/debug/<symbol>?strategy=high52."""
    setup, reasons = detect_high_52w(
        symbol, company, candles, timeframe=timeframe, collect_diagnostics=True
    )
    if setup:
        return {
            "qualified": bool(setup["is_confirmed"]),
            "pre_setup_qualified": not bool(setup["is_confirmed"]),
            "stage": "52W HIGH BREAKOUT" if setup["is_confirmed"] else "NEAR 52W HIGH",
            "setup": setup,
            "reject_reasons": reasons,
        }
    return {
        "qualified": False,
        "pre_setup_qualified": False,
        "stage": None,
        "setup": None,
        "reject_reasons": reasons or ["Does not qualify for 52-Week High breakout or near-high watchlist."],
    }
