"""
patterns/cup_and_handle.py — Institutional U-Shaped Cup & Handle Detector
=========================================================================
Detects textbook William O'Neil Cup & Handle continuations on Daily & Weekly:
  - Prior bullish uptrend (+12% Daily / +16% Weekly) leading into the Left Rim
  - Body-anchored Left Rim & Right Rim at nearly equal levels (-4.5% to +2.5%)
  - Genuine U-shaped rounded bowl (10%–36% depth Daily / 10%–42% Weekly) with
    sustained rounding time along the bottom (strictly excludes sharp V-bottoms)
  - Tight, shallow Handle holding in the upper 38% of the cup with volume contraction
  - Confirmed Breakout above Cup Rim with volume expansion, or Forming Watchlist
  - Generates smooth U-curve cup + handle support points and horizontal Rim line.
"""

from typing import Any, Dict, List, Optional, Tuple

from patterns.config import (
    CUP_MIN_DAILY_BARS,
    CUP_MAX_DAILY_BARS,
    CUP_MIN_WEEKLY_BARS,
    CUP_MAX_WEEKLY_BARS,
    HANDLE_MIN_DAILY_BARS,
    HANDLE_MAX_DAILY_BARS,
    HANDLE_MIN_WEEKLY_BARS,
    HANDLE_MAX_WEEKLY_BARS,
    CUP_PRIOR_UPTREND_MIN_DAILY,
    CUP_PRIOR_UPTREND_MIN_WEEKLY,
    CUP_MIN_DEPTH_PCT,
    CUP_MAX_DEPTH_PCT_DAILY,
    CUP_MAX_DEPTH_PCT_WEEKLY,
    CUP_RIM_DIFF_MAX_BELOW,
    CUP_RIM_DIFF_MAX_ABOVE,
    HANDLE_MAX_RETRACE_CUP,
    HANDLE_MAX_DEPTH_PCT_DAILY,
    HANDLE_MAX_DEPTH_PCT_WEEKLY,
    CUP_BREAKOUT_BUFFER,
    CUP_BREAKOUT_VOL_MULT,
    CUP_MAX_CHASE_PCT,
    CUP_FORMING_BAND_PCT,
    MAX_BREAKOUT_GAP_OPEN_PCT,
)
from patterns.geometry import atr, confirmed_pivots, adjusted_bar_volume, passes_basic_liquidity


def _build_u_cup_and_handle_curve(
    dates: List[str],
    body_lows: List[float],
    left_idx: int,
    bottom_idx: int,
    right_idx: int,
    handle_end_idx: int,
    cup_bottom: float,
    rim_level: float,
    handle_low: float,
) -> List[Dict[str, Any]]:
    """
    Constructs a smooth, monotonically-timestamped U-shaped curve hugging the
    cup bowl from Left Rim -> Cup Bottom -> Right Rim, then across the Handle floor.
    """
    cup_len = right_idx - left_idx
    if cup_len < 6:
        return []

    # Sample 7 evenly spaced anchor indices across the cup bowl [left_idx .. right_idx]
    num_samples = min(9, max(5, cup_len // 3))
    sample_indices: List[int] = []
    for k in range(num_samples):
        idx = left_idx + round(k * cup_len / (num_samples - 1))
        if not sample_indices or idx > sample_indices[-1]:
            sample_indices.append(idx)
    if bottom_idx not in sample_indices and left_idx < bottom_idx < right_idx:
        sample_indices.append(bottom_idx)
        sample_indices.sort()

    curve_pts: List[Dict[str, Any]] = []
    for pos, idx in enumerate(sample_indices):
        if idx == left_idx:
            val = round(min(body_lows[left_idx], rim_level * 0.99), 2)
        elif idx == right_idx:
            val = round(min(body_lows[right_idx], rim_level * 0.99), 2)
        elif idx == bottom_idx:
            val = round(cup_bottom, 2)
        else:
            # Blend local bucket minimum with smooth parabolic U-curve for clean visual contour
            w_lo = max(left_idx + 1, idx - max(1, cup_len // 10))
            w_hi = min(right_idx - 1, idx + max(1, cup_len // 10))
            local_floor = min(body_lows[w_lo : w_hi + 1])
            if idx < bottom_idx:
                t = (bottom_idx - idx) / max(1, bottom_idx - left_idx)
            else:
                t = (idx - bottom_idx) / max(1, right_idx - bottom_idx)
            parabolic_val = cup_bottom + (rim_level - cup_bottom) * (t * t)
            val = round(min(parabolic_val, (0.55 * parabolic_val + 0.45 * local_floor)), 2)
            val = max(round(cup_bottom, 2), min(round(rim_level * 0.995, 2), val))

        curve_pts.append({"time": dates[idx], "value": val})

    # Extend cleanly along the Handle support shelf
    if handle_end_idx > right_idx:
        h_val = round(handle_low, 2)
        if right_idx + 1 <= handle_end_idx and dates[right_idx + 1] > curve_pts[-1]["time"]:
            curve_pts.append({"time": dates[right_idx + 1], "value": h_val})
        if dates[handle_end_idx] > curve_pts[-1]["time"]:
            curve_pts.append({"time": dates[handle_end_idx], "value": h_val})

    return curve_pts


def _validate_cup_and_handle_candidate(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    vols: List[float],
    body_highs: List[float],
    body_lows: List[float],
    left_idx: int,
    right_idx: int,
    handle_end_idx: int,
    is_weekly: bool,
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
    """
    Validates prior uptrend, rim alignment, U-shape rounding, cup depth,
    shallow handle containment, and volume contraction.
    """
    cup_len = right_idx - left_idx
    handle_len = handle_end_idx - right_idx

    min_cup = CUP_MIN_WEEKLY_BARS if is_weekly else CUP_MIN_DAILY_BARS
    max_cup = CUP_MAX_WEEKLY_BARS if is_weekly else CUP_MAX_DAILY_BARS
    min_handle = HANDLE_MIN_WEEKLY_BARS if is_weekly else HANDLE_MIN_DAILY_BARS
    max_handle = HANDLE_MAX_WEEKLY_BARS if is_weekly else HANDLE_MAX_DAILY_BARS

    if not (min_cup <= cup_len <= max_cup):
        return False, None, "Cup duration outside bounds."
    if not (min_handle <= handle_len <= max_handle):
        return False, None, "Handle duration outside bounds."

    left_rim = body_highs[left_idx]
    right_rim = body_highs[right_idx]
    if left_rim <= 0 or right_rim <= 0:
        return False, None, "Invalid rim price."

    rim_diff = (right_rim - left_rim) / left_rim
    if rim_diff < -CUP_RIM_DIFF_MAX_BELOW or rim_diff > CUP_RIM_DIFF_MAX_ABOVE:
        return False, None, f"Rim asymmetry {rim_diff * 100:+.1f}% outside [-4.5%, +2.5%]."

    rim_level = max(left_rim, right_rim)

    # Prior bullish uptrend leading into Left Rim
    pre_lookback = min(left_idx, 24 if is_weekly else 65)
    if pre_lookback < (8 if is_weekly else 15):
        return False, None, "Insufficient history prior to Left Rim for uptrend check."

    pre_low = min(lows[left_idx - pre_lookback : left_idx])
    min_prior_rally = CUP_PRIOR_UPTREND_MIN_WEEKLY if is_weekly else CUP_PRIOR_UPTREND_MIN_DAILY
    if pre_low <= 0 or ((left_rim - pre_low) / pre_low) < min_prior_rally:
        return False, None, f"Prior uptrend before cup < {min_prior_rally * 100:.0f}%."

    # Left Rim must be near prior macro peak (within 10%, avoiding deep bear market bounces)
    macro_pre_high = max(body_highs[max(0, left_idx - (35 if is_weekly else 90)) : left_idx + 1])
    if macro_pre_high > 0 and left_rim < macro_pre_high * 0.90:
        return False, None, "Left Rim is > 10% below prior peak (not an uptrend continuation cup)."

    # Interior cup containment: middle bars must form a bowl below rim_level
    inner_start = left_idx + max(2, cup_len // 8)
    inner_end = right_idx - max(1, cup_len // 8)
    if inner_end <= inner_start:
        return False, None, "Cup interior too narrow."
    if max(body_highs[inner_start : inner_end + 1]) > (rim_level * 1.015):
        return False, None, "Interior peak exceeded cup rim neckline."

    # Cup depth check
    cup_b_lows = body_lows[left_idx + 1 : right_idx]
    cup_bottom = min(cup_b_lows)
    cup_height = rim_level - cup_bottom
    cup_depth_pct = cup_height / rim_level
    max_depth = CUP_MAX_DEPTH_PCT_WEEKLY if is_weekly else CUP_MAX_DEPTH_PCT_DAILY

    if cup_depth_pct < CUP_MIN_DEPTH_PCT or cup_depth_pct > max_depth:
        return False, None, f"Cup depth {cup_depth_pct * 100:.1f}% outside [{CUP_MIN_DEPTH_PCT * 100:.0f}%, {max_depth * 100:.0f}%]."

    # Locate bottom center among bars near bottom
    near_bottom_thresh = cup_bottom + 0.10 * cup_height
    bottom_candidates = [left_idx + 1 + k for k, v in enumerate(cup_b_lows) if v <= near_bottom_thresh]
    bottom_idx = bottom_candidates[len(bottom_candidates) // 2]
    bottom_pos = (bottom_idx - left_idx) / cup_len

    if not (0.22 <= bottom_pos <= 0.78):
        return False, None, f"Cup bottom skewed to edge (position {bottom_pos * 100:.0f}%)."

    # U-Shape Rounding validation (reject sharp V-bottoms)
    left_side_len = bottom_idx - left_idx
    right_side_len = right_idx - bottom_idx
    min_side = 2 if is_weekly else max(4, int(0.18 * cup_len))
    if left_side_len < min_side or right_side_len < min_side:
        return False, None, "Cup sides too steep/asymmetric (V-shape rejected)."

    lower_half_thresh = cup_bottom + 0.50 * cup_height
    lower_third_thresh = cup_bottom + 0.35 * cup_height
    cup_closes = closes[left_idx + 1 : right_idx]

    bars_in_lower_half = sum(1 for c in cup_closes if c <= lower_half_thresh)
    bars_in_lower_third = sum(1 for bl in cup_b_lows if bl <= lower_third_thresh)
    min_lower_third = 2 if is_weekly else max(4, int(0.18 * cup_len))

    if bars_in_lower_half < int(0.35 * len(cup_closes)) or bars_in_lower_third < min_lower_third:
        return False, None, "Sharp V-bottom detected (insufficient U-shaped rounding time at cup floor)."

    # Outer thirds of cup must average higher than middle third
    t1 = max(1, cup_len // 3)
    left_third_avg = sum(closes[left_idx : left_idx + t1]) / t1
    mid_third_avg = sum(closes[left_idx + t1 : right_idx - t1 + 1]) / max(1, (right_idx - t1 + 1) - (left_idx + t1))
    right_third_avg = sum(closes[right_idx - t1 + 1 : right_idx + 1]) / max(1, (right_idx + 1) - (right_idx - t1 + 1))
    if not (left_third_avg > mid_third_avg and right_third_avg > mid_third_avg):
        return False, None, "Cup profile lacks smooth U-shaped bowl curvature."

    # Handle validation (right_idx + 1 .. handle_end_idx)
    h_b_lows = body_lows[right_idx + 1 : handle_end_idx + 1]
    h_b_highs = body_highs[right_idx + 1 : handle_end_idx + 1]
    h_closes = closes[right_idx + 1 : handle_end_idx + 1]
    h_vols = vols[right_idx + 1 : handle_end_idx + 1]

    handle_low = min(h_b_lows)
    handle_high = max(h_b_highs)

    # Handle must stay in upper 38% of cup
    min_allowed_handle_floor = cup_bottom + (1.0 - HANDLE_MAX_RETRACE_CUP) * cup_height
    if handle_low < min_allowed_handle_floor:
        return False, None, "Handle pulled too deep into lower half of the cup."

    handle_depth_pct = (rim_level - handle_low) / rim_level
    max_h_depth = HANDLE_MAX_DEPTH_PCT_WEEKLY if is_weekly else HANDLE_MAX_DEPTH_PCT_DAILY
    if handle_depth_pct > max_h_depth:
        return False, None, f"Handle depth {handle_depth_pct * 100:.1f}% exceeds {max_h_depth * 100:.0f}% limit."

    # No premature close breakout / failed breakout inside handle prior to handle_end_idx
    if any(c > (rim_level * (1.0 + CUP_BREAKOUT_BUFFER)) for c in h_closes):
        return False, None, "Handle closed above rim prior to active breakout (premature / failed breakout)."

    # Handle tightness vs cup height
    if (handle_high - handle_low) > (0.48 * cup_height):
        return False, None, "Handle volatility too wide relative to cup height."

    # Handle must not drift upward far above rim (handle slopes flat or gently downward)
    if len(h_closes) >= 3 and h_closes[-1] > (h_b_highs[0] * 1.03):
        return False, None, "Handle drifting sharply upward instead of consolidating."

    # Volume contraction: handle avg volume should dry up vs cup climb volume
    right_cup_vols = vols[bottom_idx : right_idx + 1]
    avg_right_cup_vol = sum(right_cup_vols) / max(1, len(right_cup_vols))
    avg_handle_vol = sum(h_vols) / max(1, len(h_vols))
    if avg_right_cup_vol > 0 and avg_handle_vol > (0.98 * avg_right_cup_vol):
        return False, None, "Handle lacks volume contraction relative to cup right-side climb."

    return True, {
        "left_rim": round(left_rim, 2),
        "right_rim": round(right_rim, 2),
        "rim_level": round(rim_level, 2),
        "cup_bottom": round(cup_bottom, 2),
        "bottom_idx": bottom_idx,
        "cup_height": round(cup_height, 2),
        "cup_depth_pct": round(cup_depth_pct * 100.0, 2),
        "handle_low": round(handle_low, 2),
        "handle_high": round(handle_high, 2),
        "handle_depth_pct": round(handle_depth_pct * 100.0, 2),
        "cup_bars": cup_len,
        "handle_bars": handle_len,
        "avg_handle_vol": avg_handle_vol,
        "avg_right_cup_vol": avg_right_cup_vol,
    }, None


def detect_cup_and_handle(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    collect_diagnostics: bool = False,
) -> Any:
    """
    Detects textbook U-shaped Cup & Handle setups on Daily or Weekly candles:
      - 'Cup & Handle Breakout': bullish breakout close > rim_level with volume surge
      - 'Cup & Handle Forming': tight handle coiling within 3.5% below rim_level
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = tf_norm == "weekly"

    min_cup = CUP_MIN_WEEKLY_BARS if is_weekly else CUP_MIN_DAILY_BARS
    max_cup = CUP_MAX_WEEKLY_BARS if is_weekly else CUP_MAX_DAILY_BARS
    min_handle = HANDLE_MIN_WEEKLY_BARS if is_weekly else HANDLE_MIN_DAILY_BARS
    max_handle = HANDLE_MAX_WEEKLY_BARS if is_weekly else HANDLE_MAX_DAILY_BARS
    min_pre = 10 if is_weekly else 20

    total_candles = len(candles) if candles else 0
    if total_candles < (min_cup + min_handle + min_pre):
        reason = f"Insufficient history: {total_candles} bars, requires at least {min_cup + min_handle + min_pre}."
        return (None, [reason]) if collect_diagnostics else None

    eval_len = min(total_candles, max_cup + max_handle + 70)
    eval_candles = candles[-eval_len:]
    n = len(eval_candles)

    dates = [str(c[0])[:10] for c in eval_candles]
    opens = [float(c[1]) for c in eval_candles]
    highs = [float(c[2]) for c in eval_candles]
    lows = [float(c[3]) for c in eval_candles]
    closes = [float(c[4]) for c in eval_candles]
    vols = [float(c[5]) for c in eval_candles]

    cmp_price = closes[-1]
    liq_ok, liq_err = passes_basic_liquidity(candles, timeframe=tf_norm)
    if not liq_ok:
        return (None, [liq_err or "Failed liquidity filter."]) if collect_diagnostics else None

    body_highs = [max(o, c) for o, c in zip(opens, closes)]
    body_lows = [min(o, c) for o, c in zip(opens, closes)]

    # Fast pre-filter: skip deep crashes far from recent peak
    recent_peak = max(body_highs[-min(n, max_cup + max_handle):])
    if recent_peak > 0 and cmp_price < recent_peak * 0.84:
        reason = f"Price ₹{cmp_price:.2f} is > 16% below recent peak ₹{recent_peak:.2f} (not near cup rim)."
        return (None, [reason]) if collect_diagnostics else None

    vol_20 = vols[-21:-1] if n > 20 else vols[:-1]
    avg_20_vol = (sum(vol_20) / len(vol_20)) if vol_20 else vols[-1]
    if avg_20_vol <= 0:
        return (None, ["Insufficient volume."]) if collect_diagnostics else None

    pivot_w = 1 if is_weekly else 2
    min_sep = 2 if is_weekly else 3
    sh_body, _ = confirmed_pivots(body_highs, body_lows, window=pivot_w, min_separation=min_sep)
    if len(sh_body) < 2:
        reason = "Not enough confirmed body rim peaks to form Left & Right Cup Rims."
        return (None, [reason]) if collect_diagnostics else None

    cur_atr = atr(eval_candles, period=14)
    diag_reasons: List[str] = []
    best_setup = None

    # Candidate evaluation: check Breakout (b_offset=1,2) and Forming (handle ending at n-1)
    for left_idx, _ in sh_body:
        if left_idx < (8 if is_weekly else 15):
            continue
        for right_idx, _ in sh_body:
            if right_idx <= left_idx:
                continue
            cup_len = right_idx - left_idx
            if not (min_cup <= cup_len <= max_cup):
                continue

            # A. Check Confirmed Breakout on last 1-2 completed bars
            matched_setup = None
            for b_offset in (1, 2):
                b_idx = n - b_offset
                handle_end_idx = b_idx - 1
                if handle_end_idx <= right_idx:
                    continue
                h_len = handle_end_idx - right_idx
                if not (min_handle <= h_len <= max_handle):
                    continue

                ok, info, err = _validate_cup_and_handle_candidate(
                    opens, highs, lows, closes, vols, body_highs, body_lows,
                    left_idx, right_idx, handle_end_idx, is_weekly
                )
                if not ok:
                    if err:
                        diag_reasons.append(err)
                    continue

                rim = info["rim_level"]
                b_open = opens[b_idx]
                b_close = closes[b_idx]
                b_span = highs[b_idx] - lows[b_idx]
                b_range = max(1e-9, b_span)
                b_vol = vols[b_idx]

                if (
                    b_span <= 0
                    or b_close <= b_open
                    or ((b_close - b_open) / b_range) < 0.35
                    or b_close <= (rim * (1.0 + CUP_BREAKOUT_BUFFER))
                    or b_open > (rim * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
                ):
                    continue
                eff_b_vol = adjusted_bar_volume(b_vol, dates[b_idx], timeframe=tf_norm)
                ref_vol = min(info["avg_handle_vol"], avg_20_vol) if info["avg_handle_vol"] > 0 else avg_20_vol
                if eff_b_vol < (CUP_BREAKOUT_VOL_MULT * ref_vol) or eff_b_vol < (1.20 * avg_20_vol):
                    diag_reasons.append("Cup & Handle breakout lacked required volume surge.")
                    continue
                if cmp_price > (rim * (1.0 + CUP_MAX_CHASE_PCT)):
                    diag_reasons.append("Price already chased > 5% above Cup Rim.")
                    continue
                if b_offset == 2 and (
                    cmp_price < (rim * (1.0 + CUP_BREAKOUT_BUFFER))
                    or (cmp_price < opens[-1] and cmp_price < (b_open + b_close) / 2.0)
                ):
                    continue

                vol_ratio = round(eff_b_vol / max(1.0, info["avg_handle_vol"]), 2)
                dist_pct = round(((cmp_price - rim) / rim) * 100.0, 2)
                curve_pts = _build_u_cup_and_handle_curve(
                    dates, body_lows, left_idx, info["bottom_idx"], right_idx, handle_end_idx,
                    info["cup_bottom"], rim, info["handle_low"]
                )

                conf = 80
                if info["cup_depth_pct"] <= 28.0:
                    conf += 5
                if info["handle_depth_pct"] <= 8.0:
                    conf += 5
                if vol_ratio >= 1.6:
                    conf += 5
                if info["avg_handle_vol"] < 0.75 * info["avg_right_cup_vol"]:
                    conf += 3
                conf = min(98, conf)

                matched_setup = {
                    "symbol": symbol,
                    "company": company,
                    "pattern": "Cup & Handle",
                    "status": "Cup & Handle Breakout",
                    "is_confirmed": True,
                    "cmp": round(cmp_price, 2),
                    "rim_level": rim,
                    "cup_bottom": info["cup_bottom"],
                    "handle_low": info["handle_low"],
                    "resistance_level": rim,
                    "support_level": info["handle_low"],
                    "cup_depth_pct": info["cup_depth_pct"],
                    "handle_depth_pct": info["handle_depth_pct"],
                    "cup_bars": info["cup_bars"],
                    "handle_bars": info["handle_bars"],
                    "pattern_bars": info["cup_bars"] + info["handle_bars"],
                    "formation_bars": info["cup_bars"] + info["handle_bars"],
                    "vol_ratio": vol_ratio,
                    "confidence": conf,
                    "distance_pct": dist_pct,
                    "abs_distance": abs(dist_pct),
                    "atr": round(cur_atr, 2),
                    "timeframe": timeframe.capitalize(),
                    "breakout_date": dates[b_idx],
                    "pattern_start_date": dates[left_idx],
                    "pattern_end_date": dates[-1],
                    "sparkline": [round(c, 2) for c in closes[-12:]],
                    "upper_line_points": [
                        {"time": dates[left_idx], "value": rim},
                        {"time": dates[-1], "value": rim},
                    ],
                    "lower_line_points": curve_pts,
                    "markers": [
                        {
                            "time": dates[b_idx],
                            "position": "aboveBar",
                            "color": "#089981",
                            "shape": "arrowDown",
                            "text": "CUP & HANDLE BO",
                            "size": 2,
                        }
                    ],
                    "reject_reasons": [],
                }
                break

            # B. Check Forming Handle Watchlist (handle ending at n-1, near rim_level)
            if matched_setup is None:
                handle_end_idx = n - 1
                h_len = handle_end_idx - right_idx
                if min_handle <= h_len <= max_handle:
                    ok, info, err = _validate_cup_and_handle_candidate(
                        opens, highs, lows, closes, vols, body_highs, body_lows,
                        left_idx, right_idx, handle_end_idx, is_weekly
                    )
                    if not ok:
                        if err:
                            diag_reasons.append(err)
                    else:
                        rim = info["rim_level"]
                        failed_intraday_rim = (highs[-1] > (rim * 1.005) and closes[-1] < opens[-1])
                        if not failed_intraday_rim and (rim * (1.0 - CUP_FORMING_BAND_PCT)) <= cmp_price < rim:
                            vol_ratio = round(vols[-1] / max(1.0, info["avg_handle_vol"]), 2)
                            dist_pct = round(((cmp_price - rim) / rim) * 100.0, 2)
                            curve_pts = _build_u_cup_and_handle_curve(
                                dates, body_lows, left_idx, info["bottom_idx"], right_idx, handle_end_idx,
                                info["cup_bottom"], rim, info["handle_low"]
                            )
                            conf = 74
                            if info["cup_depth_pct"] <= 28.0:
                                conf += 5
                            if info["handle_depth_pct"] <= 8.0:
                                conf += 5
                            if info["avg_handle_vol"] < 0.75 * info["avg_right_cup_vol"]:
                                conf += 4
                            conf = min(92, conf)

                            matched_setup = {
                                "symbol": symbol,
                                "company": company,
                                "pattern": "Cup & Handle",
                                "status": "Cup & Handle Forming",
                                "is_confirmed": False,
                                "cmp": round(cmp_price, 2),
                                "rim_level": rim,
                                "cup_bottom": info["cup_bottom"],
                                "handle_low": info["handle_low"],
                                "resistance_level": rim,
                                "support_level": info["handle_low"],
                                "cup_depth_pct": info["cup_depth_pct"],
                                "handle_depth_pct": info["handle_depth_pct"],
                                "cup_bars": info["cup_bars"],
                                "handle_bars": info["handle_bars"],
                                "pattern_bars": info["cup_bars"] + info["handle_bars"],
                                "formation_bars": info["cup_bars"] + info["handle_bars"],
                                "vol_ratio": vol_ratio,
                                "confidence": conf,
                                "distance_pct": dist_pct,
                                "abs_distance": abs(dist_pct),
                                "atr": round(cur_atr, 2),
                                "timeframe": timeframe.capitalize(),
                                "breakout_date": None,
                                "pattern_start_date": dates[left_idx],
                                "pattern_end_date": dates[-1],
                                "sparkline": [round(c, 2) for c in closes[-12:]],
                                "upper_line_points": [
                                    {"time": dates[left_idx], "value": rim},
                                    {"time": dates[-1], "value": rim},
                                ],
                                "lower_line_points": curve_pts,
                                "markers": [],
                                "reject_reasons": [],
                            }
                        else:
                            diag_reasons.append(
                                f"Handle close ₹{cmp_price:.2f} not within {CUP_FORMING_BAND_PCT * 100:.1f}% below Cup Rim ₹{rim:.2f}."
                            )

            if matched_setup is not None:
                score = (1 if matched_setup["is_confirmed"] else 0, matched_setup["confidence"], -matched_setup["abs_distance"])
                best_score = (
                    (1 if best_setup["is_confirmed"] else 0, best_setup["confidence"], -best_setup["abs_distance"])
                    if best_setup else (-1, -1, -999)
                )
                if score > best_score:
                    best_setup = matched_setup

    if best_setup is not None:
        if collect_diagnostics:
            return best_setup, [
                f"✓ {best_setup['status']}: Cup {best_setup['cup_bars']}B ({best_setup['cup_depth_pct']:.1f}% depth) "
                f"+ Handle {best_setup['handle_bars']}B ({best_setup['handle_depth_pct']:.1f}% depth), Rim ₹{best_setup['rim_level']:.2f}."
            ]
        return best_setup

    if collect_diagnostics:
        seen = set()
        unique_reasons = [r for r in diag_reasons if not (r in seen or seen.add(r))]
        if not unique_reasons:
            unique_reasons = [
                "No textbook U-shaped Cup & Handle base found (requires prior uptrend, equal body rims, rounded U-bottom, and tight upper handle)."
            ]
        return None, unique_reasons
    return None


def get_cup_and_handle_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Diagnostic helper for /api/debug/<symbol>?strategy=cup_and_handle."""
    setup, reasons = detect_cup_and_handle(
        symbol, company, candles, timeframe=timeframe, collect_diagnostics=True
    )
    if setup:
        return {
            "qualified": bool(setup["is_confirmed"]),
            "pre_setup_qualified": not bool(setup["is_confirmed"]),
            "stage": "CUP & HANDLE BREAKOUT" if setup["is_confirmed"] else "CUP & HANDLE FORMING",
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
