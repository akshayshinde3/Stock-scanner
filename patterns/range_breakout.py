"""
patterns/range_breakout.py — Horizontal Consolidation Range Breakout Detector
===========================================================================
Detects clean horizontal consolidation range breakouts & forming tight ranges:
  - Daily: at least 5 bars in range (5 to 30 bars)
  - Weekly: at least 3-4 bars in range (3 to 20 bars)
  - Enforces tight horizontal box width, half-to-half price overlap (rejects trends),
    multi-bar boundary interaction, and bullish breakout volume confirmation.
"""

from typing import Any, Dict, List, Optional, Tuple

from patterns.config import (
    RANGE_DAILY_MIN_BARS,
    RANGE_DAILY_MAX_BARS,
    RANGE_WEEKLY_MIN_BARS,
    RANGE_WEEKLY_MAX_BARS,
    RANGE_DAILY_MAX_WIDTH_PCT,
    RANGE_DAILY_SHORT_MAX_WIDTH_PCT,
    RANGE_WEEKLY_MAX_WIDTH_PCT,
    RANGE_WEEKLY_SHORT_MAX_WIDTH_PCT,
    RANGE_MIN_WIDTH_PCT,
    RANGE_MIN_OVERLAP_RATIO,
    RANGE_BREAKOUT_PRICE_BUFFER,
    RANGE_BREAKOUT_VOL_MULT,
    RANGE_MAX_CHASE_PCT,
    RANGE_FORMING_BAND_PCT,
)
from patterns.geometry import atr


def _validate_range_box(
    box_candles: list,
    cur_atr: float,
    is_weekly: bool,
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
    """
    Validates that `box_candles` forms a tight, genuine horizontal consolidation range:
      - Non-trivial height (>= 0.8% of low and >= 0.45 * ATR)
      - Tight maximum width (Daily <= 9.5%-11.0%, Weekly <= 13.5%-16.0%)
      - Half-to-half vertical overlap >= 45% of box height (rejects trending staircases)
      - Consistent upper ceiling & lower floor touches (prevents single-spike distortion)
    """
    n_box = len(box_candles)
    min_req = RANGE_WEEKLY_MIN_BARS if is_weekly else RANGE_DAILY_MIN_BARS
    if n_box < min_req:
        return False, None, f"Range length {n_box} bars below minimum {min_req} bars."

    opens = [float(c[1]) for c in box_candles]
    highs = [float(c[2]) for c in box_candles]
    lows = [float(c[3]) for c in box_candles]
    closes = [float(c[4]) for c in box_candles]
    vols = [float(c[5]) for c in box_candles]

    box_high = max(highs)
    box_low = min(lows)
    if box_low <= 0 or box_high <= box_low:
        return False, None, "Invalid box price bounds."

    box_height = box_high - box_low
    range_pct = (box_height / box_low) * 100.0

    min_height = max(box_low * (RANGE_MIN_WIDTH_PCT / 100.0), cur_atr * 0.45)
    if box_height < min_height:
        return False, None, f"Range width {range_pct:.2f}% too narrow / flat noise."

    if is_weekly:
        max_width = RANGE_WEEKLY_SHORT_MAX_WIDTH_PCT if n_box <= 5 else RANGE_WEEKLY_MAX_WIDTH_PCT
        max_atr_mult = 4.0
    else:
        max_width = RANGE_DAILY_SHORT_MAX_WIDTH_PCT if n_box <= 8 else RANGE_DAILY_MAX_WIDTH_PCT
        max_atr_mult = 4.5

    if range_pct > max_width:
        return False, None, f"Range width {range_pct:.1f}% exceeds tight box limit ({max_width:.1f}%)."

    if cur_atr > 0 and box_height > (max_atr_mult * cur_atr):
        return False, None, f"Range height ₹{box_height:.2f} too volatile (> {max_atr_mult:.1f}x ATR)."

    # Half-to-half overlap check (rejects steady directional ramps/trends)
    if n_box == 3:
        h1_highs, h1_lows = highs[:2], lows[:2]
        h2_highs, h2_lows = highs[1:], lows[1:]
    else:
        mid = n_box // 2
        h1_highs, h1_lows = highs[:mid], lows[:mid]
        h2_highs, h2_lows = highs[mid:], lows[mid:]

    overlap = min(max(h1_highs), max(h2_highs)) - max(min(h1_lows), min(h2_lows))
    if overlap < (RANGE_MIN_OVERLAP_RATIO * box_height):
        return False, None, "Price bars do not overlap horizontally (directional trend rather than range)."

    # Boundary test quality: ensure resistance ceiling and support floor are tested cleanly
    upper_zone = box_high - (0.35 * box_height)
    lower_zone = box_low + (0.35 * box_height)
    upper_hits = sum(1 for h in highs if h >= upper_zone)
    lower_hits = sum(1 for l in lows if l <= lower_zone)

    # Allow classic >=2 upper & >=2 lower hits, or tight inside-bar consolidation (bar 0 mother bar + tight inner bars)
    is_inside_coil = (
        range_pct <= (8.5 if is_weekly else 6.5)
        and abs(closes[-1] - closes[0]) <= (0.65 * box_height)
        and all(h <= highs[0] * 1.005 and l >= lows[0] * 0.995 for h, l in zip(highs[1:], lows[1:]))
    )
    if not is_inside_coil and (upper_hits < 2 or lower_hits < 2):
        return False, None, "Range boundaries lack repeated upper/lower consolidation touches."

    # For longer boxes (>= 7 bars), verify the second half actually approaches near the ceiling
    if n_box >= 7 and max(h2_highs) < (box_high - 0.40 * box_height):
        return False, None, "Recent half of box drifted well below range ceiling."

    avg_vol = sum(vols) / n_box if n_box > 0 else 0.0
    if avg_vol <= 0:
        return False, None, "Zero average volume in consolidation box."

    return True, {
        "box_len": n_box,
        "box_high": round(box_high, 2),
        "box_low": round(box_low, 2),
        "box_height": round(box_height, 2),
        "range_pct": round(range_pct, 2),
        "avg_box_vol": avg_vol,
        "upper_hits": upper_hits,
        "lower_hits": lower_hits,
        "touches": upper_hits + lower_hits,
    }, None


def detect_range_breakout(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    collect_diagnostics: bool = False,
) -> Any:
    """
    Detects Horizontal Consolidation Range Breakouts & Forming Tight Ranges:
      - Daily: minimum 5 bars in consolidation range
      - Weekly: minimum 3 bars in consolidation range (supports 3-4+ weekly bar ranges)
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = tf_norm == "weekly"
    min_bars = RANGE_WEEKLY_MIN_BARS if is_weekly else RANGE_DAILY_MIN_BARS
    max_bars = RANGE_WEEKLY_MAX_BARS if is_weekly else RANGE_DAILY_MAX_BARS

    total_candles = len(candles) if candles else 0
    if total_candles < (min_bars + 10):
        reason = f"Insufficient history: {total_candles} bars available, requires at least {min_bars + 10}."
        return (None, [reason]) if collect_diagnostics else None

    cur_atr = atr(candles, period=14)
    cmp_price = float(candles[-1][4])
    cmp_vol = float(candles[-1][5])
    if cmp_price <= 20.0 or cmp_vol <= 0:
        reason = "Filtered out: price <= ₹20 or zero latest volume."
        return (None, [reason]) if collect_diagnostics else None

    vol_20_slice = [float(c[5]) for c in candles[-21:-1]]
    avg_20_vol = (sum(vol_20_slice) / len(vol_20_slice)) if vol_20_slice else cmp_vol
    if avg_20_vol <= 0:
        return (None, ["Insufficient trading volume."]) if collect_diagnostics else None

    # Prior context sanity: skip stocks crashed > 32% below recent macro peak
    macro_lookback = min(total_candles, 100 if not is_weekly else 35)
    macro_high = max(float(c[2]) for c in candles[-macro_lookback:])
    if macro_high > 0 and cmp_price < (0.68 * macro_high):
        reason = f"Price ₹{cmp_price:.2f} is > 32% below recent peak ₹{macro_high:.2f} (weak macro context)."
        return (None, [reason]) if collect_diagnostics else None

    diag_reasons: List[str] = []
    n = total_candles

    # 1. Check Confirmed Range Breakout in last 1-2 completed bars
    for b_offset in (1, 2):
        b_idx = n - b_offset
        if b_idx < min_bars + 5:
            continue

        b_bar = candles[b_idx]
        b_open = float(b_bar[1])
        b_close = float(b_bar[4])
        b_vol = float(b_bar[5])
        if b_close <= b_open or b_vol <= 0:
            continue

        max_search = min(max_bars, b_idx)
        for box_len in range(max_search, min_bars - 1, -1):
            box_candles = candles[b_idx - box_len : b_idx]
            ok, box, err = _validate_range_box(box_candles, cur_atr, is_weekly)
            if not ok:
                if err and box_len == min_bars:
                    diag_reasons.append(err)
                continue

            box_high = box["box_high"]
            box_low = box["box_low"]
            ref_vol = min(box["avg_box_vol"], avg_20_vol) if box["avg_box_vol"] > 0 else avg_20_vol
            vol_ratio = round(b_vol / box["avg_box_vol"], 2) if box["avg_box_vol"] > 0 else 1.0

            if b_close <= (box_high * (1.0 + RANGE_BREAKOUT_PRICE_BUFFER)):
                continue
            if b_vol < (RANGE_BREAKOUT_VOL_MULT * ref_vol):
                diag_reasons.append(
                    f"Breakout above ₹{box_high:.2f} lacked volume confirmation ({vol_ratio:.2f}x < {RANGE_BREAKOUT_VOL_MULT:.2f}x)."
                )
                continue
            if cmp_price > (box_high * (1.0 + RANGE_MAX_CHASE_PCT)):
                diag_reasons.append(
                    f"Price ₹{cmp_price:.2f} already extended > {RANGE_MAX_CHASE_PCT * 100:.0f}% above range top ₹{box_high:.2f}."
                )
                continue
            if b_offset == 2 and cmp_price < box_high:
                diag_reasons.append("Prior bar breakout failed to hold above range ceiling.")
                continue

            start_date = str(box_candles[0][0])[:10]
            end_date = str(candles[-1][0])[:10]
            bo_date = str(b_bar[0])[:10]
            dist_pct = round(((cmp_price - box_high) / box_high) * 100.0, 2)

            conf = 74
            if box_len >= (min_bars + 3):
                conf += 6
            if vol_ratio >= 1.6:
                conf += 8
            if box["touches"] >= 5:
                conf += 6
            if box["range_pct"] <= (6.0 if not is_weekly else 9.0):
                conf += 4
            conf = min(98, conf)

            setup = {
                "symbol": symbol,
                "company": company,
                "pattern": "Range Breakout",
                "status": "Range Breakout",
                "is_confirmed": True,
                "cmp": round(cmp_price, 2),
                "range_high": box_high,
                "range_low": box_low,
                "resistance_level": box_high,
                "support_level": box_low,
                "range_width_pct": box["range_pct"],
                "range_bars": box_len,
                "pattern_bars": box_len,
                "formation_bars": box_len,
                "touches": box["touches"],
                "vol_ratio": vol_ratio,
                "confidence": conf,
                "distance_pct": dist_pct,
                "abs_distance": abs(dist_pct),
                "timeframe": timeframe.capitalize(),
                "breakout_date": bo_date,
                "pattern_start_date": start_date,
                "pattern_end_date": end_date,
                "sparkline": [round(float(c[4]), 2) for c in candles[-12:]],
                "upper_line_points": [
                    {"time": start_date, "value": box_high},
                    {"time": end_date, "value": box_high},
                ],
                "lower_line_points": [
                    {"time": start_date, "value": box_low},
                    {"time": end_date, "value": box_low},
                ],
                "markers": [
                    {
                        "time": bo_date,
                        "position": "aboveBar",
                        "color": "#089981",
                        "shape": "arrowDown",
                        "text": f"{box_len}B RANGE BO",
                        "size": 2,
                    }
                ],
                "reject_reasons": [],
            }
            if collect_diagnostics:
                return setup, [
                    f"✓ Confirmed {box_len}-bar Range Breakout ({timeframe.capitalize()}): "
                    f"Box ₹{box_low:.2f}–₹{box_high:.2f} ({box['range_pct']:.1f}% width), Vol {vol_ratio:.2f}x."
                ]
            return setup

    # 2. Check Forming Range (coiling tightly near top of range)
    max_search_form = min(max_bars, n)
    for box_len in range(max_search_form, min_bars - 1, -1):
        box_candles = candles[n - box_len : n]
        ok, box, err = _validate_range_box(box_candles, cur_atr, is_weekly)
        if not ok:
            if err and box_len == min_bars:
                diag_reasons.append(err)
            continue

        box_high = box["box_high"]
        box_low = box["box_low"]
        box_height = box["box_height"]

        near_top = cmp_price >= (box_high * (1.0 - RANGE_FORMING_BAND_PCT))
        upper_half = cmp_price >= (box_low + 0.50 * box_height)
        below_breakout = cmp_price <= (box_high * (1.0 + RANGE_BREAKOUT_PRICE_BUFFER))

        if near_top and upper_half and below_breakout:
            start_date = str(box_candles[0][0])[:10]
            end_date = str(candles[-1][0])[:10]
            dist_pct = round(((cmp_price - box_high) / box_high) * 100.0, 2)
            vol_ratio = round(cmp_vol / box["avg_box_vol"], 2) if box["avg_box_vol"] > 0 else 1.0

            conf = 68
            if box_len >= (min_bars + 3):
                conf += 6
            if box["touches"] >= 5:
                conf += 6
            if box["range_pct"] <= (6.0 if not is_weekly else 9.0):
                conf += 5
            conf = min(90, conf)

            setup = {
                "symbol": symbol,
                "company": company,
                "pattern": "Range Breakout",
                "status": "Range Forming",
                "is_confirmed": False,
                "cmp": round(cmp_price, 2),
                "range_high": box_high,
                "range_low": box_low,
                "resistance_level": box_high,
                "support_level": box_low,
                "range_width_pct": box["range_pct"],
                "range_bars": box_len,
                "pattern_bars": box_len,
                "formation_bars": box_len,
                "touches": box["touches"],
                "vol_ratio": vol_ratio,
                "confidence": conf,
                "distance_pct": dist_pct,
                "abs_distance": abs(dist_pct),
                "timeframe": timeframe.capitalize(),
                "breakout_date": None,
                "pattern_start_date": start_date,
                "pattern_end_date": end_date,
                "sparkline": [round(float(c[4]), 2) for c in candles[-12:]],
                "upper_line_points": [
                    {"time": start_date, "value": box_high},
                    {"time": end_date, "value": box_high},
                ],
                "lower_line_points": [
                    {"time": start_date, "value": box_low},
                    {"time": end_date, "value": box_low},
                ],
                "markers": [],
                "reject_reasons": [],
            }
            if collect_diagnostics:
                return setup, [
                    f"✓ Forming {box_len}-bar Range ({timeframe.capitalize()}): "
                    f"Box ₹{box_low:.2f}–₹{box_high:.2f} ({box['range_pct']:.1f}% width), {abs(dist_pct):.2f}% below ceiling."
                ]
            return setup

    if collect_diagnostics:
        seen = set()
        unique_reasons = [r for r in diag_reasons if not (r in seen or seen.add(r))]
        if not unique_reasons:
            req_txt = "at least 5 bars" if not is_weekly else "at least 3–4 bars"
            unique_reasons = [
                f"No qualifying horizontal Range Breakout found ({timeframe.capitalize()} requires {req_txt} tight box with overlap and breakout/near-top close)."
            ]
        return None, unique_reasons
    return None


def get_range_breakout_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Diagnostic helper for /api/debug/<symbol>?strategy=range_breakout."""
    setup, reasons = detect_range_breakout(
        symbol, company, candles, timeframe=timeframe, collect_diagnostics=True
    )
    if setup:
        return {
            "qualified": bool(setup["is_confirmed"]),
            "pre_setup_qualified": not bool(setup["is_confirmed"]),
            "stage": "RANGE BREAKOUT" if setup["is_confirmed"] else "RANGE FORMING",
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
