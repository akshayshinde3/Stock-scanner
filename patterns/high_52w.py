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
)
from patterns.geometry import atr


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

    if cur_close <= 0 or cur_vol <= 0:
        reason = "Invalid latest price or zero trading volume."
        return (None, [reason]) if collect_diagnostics else None

    # Average 20-bar volume prior to current bar
    vol_slice = [float(c[5]) for c in window[-21:-1]] if len(window) > 1 else [cur_vol]
    avg_vol = (sum(vol_slice) / len(vol_slice)) if vol_slice else cur_vol
    vol_ratio = round(cur_vol / avg_vol, 2) if avg_vol > 0 else 1.0

    # Previous close for bar change %
    prev_close = float(window[-2][4]) if len(window) >= 2 else cur_open
    day_change_pct = round(((cur_close - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    # Determine status (strictly excluding failed intraday 52W High reversals closing red below 52W high)
    status = None
    is_confirmed = False
    cur_rng = max(1e-9, cur_high - cur_low)
    failed_52w_reversal = (cur_high >= prior_52w_high * 1.003 and cur_close < cur_open and cur_close < prior_52w_high)

    if cur_close > prior_52w_high and (cur_close >= cur_open or cur_close >= (cur_low + 0.45 * cur_rng)):
        status = "52W High Breakout"
        is_confirmed = True
    elif cur_high >= prior_52w_high and cur_close >= prior_52w_high and cur_close >= cur_open and cur_close >= (high_52w * HIGH52_CLOSE_HOLD_MIN_PCT):
        status = "New 52W High"
        is_confirmed = True
    elif not failed_52w_reversal and cur_close < prior_52w_high and cur_close >= (prior_52w_high * (1.0 - HIGH52_NEAR_BAND_PCT)):
        status = "Near 52W High"
        is_confirmed = False

    if status is None:
        dist_from_high = ((cur_close - high_52w) / high_52w) * 100.0
        reason = (
            f"Close ₹{cur_close:.2f} is {abs(dist_from_high):.2f}% below 52W High ₹{high_52w:.2f} "
            f"(must break 52W High or trade within {HIGH52_NEAR_BAND_PCT * 100:.1f}% below)."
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
