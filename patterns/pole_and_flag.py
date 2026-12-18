"""
patterns/pole_and_flag.py — High-Performance Bull Pole & Flag Scanner
====================================================================
Ultra-optimized implementation:
  - Ensures pole represents true upside momentum near 50-bar highs (rejects dead-cat bounces)
  - Fits parallel flag channel strictly across STRONG CANDLE BODIES (max(O,C) / min(O,C)),
    ignoring extreme upper/lower wicks so trendlines hug real candle bodies cleanly
  - Fits strictly over pre-breakout consolidation bars (fit_len >= 5 Daily, >= 3 Weekly)
  - Rejects diverging/megaphone channels and floating trendlines
  - Requires breakout volume confirmation on both Confirmed Breakout and Retest Entry
  - Ensures Retest Entry is currently near the breakout level (not stale 5+ bars after peak)
"""

from typing import Optional, Dict, Any, List, Tuple
from patterns.config import (
    FLAG_DAILY_POLE_MIN_RISE,
    FLAG_DAILY_POLE_MIN_BARS,
    FLAG_DAILY_POLE_MAX_BARS,
    FLAG_POLE_GREEN_RATIO,
    FLAG_POLE_VOL_MULT,
    FLAG_POLE_MIN_ATR_MULT,
    FLAG_DAILY_FLAG_MIN_BARS,
    FLAG_DAILY_FLAG_MAX_BARS,
    FLAG_MAX_RETRACE,
    FLAG_MAX_WICK_RETRACE,
    FLAG_SLOPE_NORM_MIN,
    FLAG_SLOPE_NORM_MAX,
    FLAG_MIN_R2,
    FLAG_MAX_SLOPE_DIFF_NORM,
    FLAG_VOL_CONTRACTION_MAX,
    FLAG_BREAKOUT_PRICE_BUFFER,
    FLAG_BREAKOUT_VOL_MULT,
    FLAG_MAX_CHASE_PCT,
    FLAG_RETEST_LOOKBACK_MIN,
    FLAG_RETEST_LOOKBACK_MAX,
    FLAG_FORMING_BAND_PCT,
    FLAG_FORMING_MIN_CONFIDENCE,
    FLAG_WEEKLY_POLE_MIN_RISE,
    FLAG_WEEKLY_POLE_MIN_BARS,
    FLAG_WEEKLY_POLE_MAX_BARS,
    FLAG_WEEKLY_FLAG_MIN_BARS,
    FLAG_WEEKLY_FLAG_MAX_BARS,
    MAX_BREAKOUT_GAP_OPEN_PCT,
    BREAKOUT_MIN_BODY_RATIO,
    BREAKOUT_MIN_CLOSE_POS,
)
from patterns.geometry import (
    atr,
    confirmed_pivots,
    fit_line_through_pivots,
    touches_on_line,
    compute_tolerance,
    adjusted_bar_volume,
    robust_avg_volume,
    passes_basic_liquidity,
    nearest_overhead_supply,
)


def _select_strong_body_flag_line(
    c_body_vals: List[float],
    c_body_sizes: List[float],
    c_ranges: List[float],
    is_strong: List[bool],
    confirmed_list: List[Tuple[int, float]],
    fit_len: int,
    avg_flag_price: float,
    tolerance: float,
    line_type: str,  # "upper" or "lower"
) -> Optional[Tuple[float, float, float]]:
    """
    Fits an upper or lower flag boundary line strictly from STRONG CANDLE BODIES
    (never wicks), selecting the outer body envelope so normal wicks may protrude
    while real candle bodies stay tightly aligned along the channel boundary.
    """
    body_tol = max(avg_flag_price * 0.0025, min(tolerance * 0.45, avg_flag_price * 0.0045))
    min_span = max(2, fit_len // 3)

    # Prefer strong-body confirmed pivots first, then all confirmed body pivots
    strong_pivs = [p for p in confirmed_list if is_strong[p[0]]]
    cand_indices = sorted({
        idx for idx in range(fit_len)
        if is_strong[idx] or any(p[0] == idx for p in confirmed_list)
    })
    if len(cand_indices) < 2:
        cand_indices = list(range(fit_len))

    # Build candidate pivot list: combine confirmed body pivots with strong-body half-extrema
    best_score = (-1, -1, -1, -1, -1.0)
    best_line: Optional[Tuple[float, float, float]] = None

    for i_idx in range(len(cand_indices) - 1):
        i = cand_indices[i_idx]
        yi = c_body_vals[i]
        for j_idx in range(i_idx + 1, len(cand_indices)):
            j = cand_indices[j_idx]
            dx = j - i
            if dx < min_span:
                continue
            yj = c_body_vals[j]
            s = (yj - yi) / dx
            b = yi - s * i

            norm_s = s / avg_flag_price
            if not (FLAG_SLOPE_NORM_MIN <= norm_s <= FLAG_SLOPE_NORM_MAX):
                continue

            # All candle bodies across the flag must stay bounded by this body line
            if line_type == "upper":
                if any(c_body_vals[k] > (s * k + b + body_tol) for k in range(fit_len)):
                    continue
            else:
                if any(c_body_vals[k] < (s * k + b - body_tol) for k in range(fit_len)):
                    continue

            all_pts = [(k, c_body_vals[k]) for k in range(fit_len)]
            touches = touches_on_line(all_pts, s, b, body_tol)
            if len(touches) < 2:
                continue

            strong_touch_cnt = sum(1 for k, _ in touches if is_strong[k])
            # Refit gently if >= 3 touches exist while maintaining body containment
            r_s, r_b, r_r2, _ = fit_line_through_pivots(touches)
            norm_rs = r_s / avg_flag_price
            if (FLAG_SLOPE_NORM_MIN <= norm_rs <= FLAG_SLOPE_NORM_MAX):
                refit_ok = (
                    not any(c_body_vals[k] > (r_s * k + r_b + body_tol) for k in range(fit_len))
                    if line_type == "upper"
                    else not any(c_body_vals[k] < (r_s * k + r_b - body_tol) for k in range(fit_len))
                )
                if refit_ok:
                    s, b = r_s, r_b
                    r2 = r_r2
                else:
                    r2 = 1.0 if len(touches) == 2 else r_r2
            else:
                r2 = 1.0

            span = touches[-1][0] - touches[0][0]
            both_strong = 1 if (is_strong[i] and is_strong[j]) else 0
            # Prioritize lines anchored on strong bodies, more strong-body touches, wide span, high R²
            score = (both_strong, strong_touch_cnt, len(touches), span, r2)
            if score > best_score:
                best_score = score
                best_line = (s, b, r2)

    if best_line is not None:
        return best_line

    # Fallback: half-split selecting strong-body extrema first, then checking slope & containment
    half = max(1, fit_len // 2)
    left_pool = [k for k in range(half) if is_strong[k]] or list(range(half))
    right_pool = [k for k in range(half, fit_len) if is_strong[k]] or list(range(half, fit_len))
    if line_type == "upper":
        i1 = max(left_pool, key=c_body_vals.__getitem__)
        i2 = max(right_pool, key=c_body_vals.__getitem__)
    else:
        i1 = min(left_pool, key=c_body_vals.__getitem__)
        i2 = min(right_pool, key=c_body_vals.__getitem__)
    if (i2 - i1) < 2:
        return None
    pts = [(i1, c_body_vals[i1]), (i2, c_body_vals[i2])]
    s, b, r2, _ = fit_line_through_pivots(pts)
    norm_s = s / avg_flag_price
    if not (FLAG_SLOPE_NORM_MIN <= norm_s <= FLAG_SLOPE_NORM_MAX):
        return None
    if line_type == "upper":
        if any(c_body_vals[k] > (s * k + b + body_tol) for k in range(fit_len)):
            return None
    else:
        if any(c_body_vals[k] < (s * k + b - body_tol) for k in range(fit_len)):
            return None
    return s, b, r2


def _fit_flag_channel(
    f_opens: List[float],
    f_highs: List[float],
    f_lows: List[float],
    f_closes: List[float],
    f_vols: List[float],
    fit_len: int,
    avg_pole_vol: float,
    min_fit_len: int,
    pole_height: float,
    tolerance: float,
) -> Optional[Tuple[float, float, float, float, float, float, float]]:
    """
    Fits parallel flag channel lines over [0 : fit_len] strictly from STRONG CANDLE BODIES
    (never wicks), validating parallel bounds, non-divergence, channel tightness, and volume dry-up.
    """
    if fit_len < min_fit_len:
        return None

    c_opens = f_opens[:fit_len]
    c_highs = f_highs[:fit_len]
    c_lows = f_lows[:fit_len]
    c_closes = f_closes[:fit_len]
    c_vols = f_vols[:fit_len]

    c_body_highs = [max(o, c) for o, c in zip(c_opens, c_closes)]
    c_body_lows = [min(o, c) for o, c in zip(c_opens, c_closes)]
    c_body_sizes = [abs(c - o) for o, c in zip(c_opens, c_closes)]
    c_ranges = [max(1e-9, h - l) for h, l in zip(c_highs, c_lows)]

    avg_flag_vol = sum(c_vols) / fit_len
    if avg_pole_vol > 0 and avg_flag_vol >= (FLAG_VOL_CONTRACTION_MAX * avg_pole_vol):
        return None

    # Flag body consolidation range should remain tight relative to pole impulse height
    if pole_height > 0 and (max(c_body_highs) - min(c_body_lows)) > (0.50 * pole_height):
        return None

    avg_flag_price = sum(c_closes) / fit_len
    if avg_flag_price <= 0:
        return None

    avg_body = sum(c_body_sizes) / fit_len
    is_strong = [
        (c_body_sizes[k] / c_ranges[k]) >= 0.30 and c_body_sizes[k] >= max(0.25 * avg_body, avg_flag_price * 0.0015)
        for k in range(fit_len)
    ]

    f_pivot_w = 1 if fit_len < 8 else 2
    sh_flag, sl_flag = confirmed_pivots(c_body_highs, c_body_lows, window=f_pivot_w, min_separation=2)

    u_fit = _select_strong_body_flag_line(
        c_body_highs, c_body_sizes, c_ranges, is_strong, sh_flag,
        fit_len, avg_flag_price, tolerance, line_type="upper"
    )
    l_fit = _select_strong_body_flag_line(
        c_body_lows, c_body_sizes, c_ranges, is_strong, sl_flag,
        fit_len, avg_flag_price, tolerance, line_type="lower"
    )
    if u_fit is None or l_fit is None:
        return None

    upper_slope, upper_intercept, upper_r2 = u_fit
    lower_slope, lower_intercept, lower_r2 = l_fit

    norm_upper_slope = upper_slope / avg_flag_price
    norm_lower_slope = lower_slope / avg_flag_price

    if not (FLAG_SLOPE_NORM_MIN <= norm_upper_slope <= FLAG_SLOPE_NORM_MAX):
        return None
    if not (FLAG_SLOPE_NORM_MIN <= norm_lower_slope <= FLAG_SLOPE_NORM_MAX):
        return None
    # Bull flag channel cannot drift noticeably upward overall
    if (norm_upper_slope + norm_lower_slope) > 0.0001:
        return None
    if min(upper_r2, lower_r2) < 0.25 or ((upper_r2 + lower_r2) / 2.0) < FLAG_MIN_R2:
        return None
    if abs(norm_upper_slope - norm_lower_slope) > FLAG_MAX_SLOPE_DIFF_NORM:
        return None

    # Prevent diverging megaphones, collapsing wedges, overly wide boxes, & floating lines
    width_start = upper_intercept - lower_intercept
    width_end = (upper_slope * (fit_len - 1) + upper_intercept) - (lower_slope * (fit_len - 1) + lower_intercept)
    if width_start <= 0 or width_end <= 0:
        return None
    if (width_start / avg_flag_price) > 0.065:
        return None
    if width_end > (1.15 * width_start) or width_end < (0.50 * width_start):
        return None

    # Strict body containment + reject prior failed breakout / breakdown closes inside flag
    body_tol = max(avg_flag_price * 0.0025, min(tolerance * 0.40, avg_flag_price * 0.0045))
    wick_tol = max(avg_flag_price * 0.013, min(tolerance * 2.0, width_start * 1.15))
    for k in range(fit_len):
        u_k = upper_slope * k + upper_intercept
        l_k = lower_slope * k + lower_intercept
        if c_body_highs[k] > (u_k + body_tol) or c_body_lows[k] < (l_k - body_tol):
            return None
        if c_closes[k] > (u_k * (1.0 + FLAG_BREAKOUT_PRICE_BUFFER)) or c_closes[k] < (l_k * 0.998):
            return None
        if c_highs[k] > (u_k + wick_tol) or c_lows[k] < (l_k - wick_tol):
            return None

    # Ensure channel lines remain anchored directly to candle bodies (not floating out in empty space)
    lower_at_end = lower_slope * (fit_len - 1) + lower_intercept
    if lower_at_end < (min(c_body_lows) - tolerance * 1.2):
        return None
    upper_at_end = upper_slope * (fit_len - 1) + upper_intercept
    if upper_at_end > (max(c_body_highs) + tolerance * 1.2):
        return None

    return upper_slope, upper_intercept, upper_r2, lower_slope, lower_intercept, lower_r2, avg_flag_vol


def detect_pole_and_flag(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    collect_diagnostics: bool = False,
    skip_liquidity: bool = False,
) -> Any:
    """
    High-performance Bull Pole & Flag detector.
    Completes in under 0.2ms per stock.
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = (tf_norm == "weekly")
    pole_min_rise = FLAG_WEEKLY_POLE_MIN_RISE if is_weekly else FLAG_DAILY_POLE_MIN_RISE
    pole_min_bars = FLAG_WEEKLY_POLE_MIN_BARS if is_weekly else FLAG_DAILY_POLE_MIN_BARS
    pole_max_bars = FLAG_WEEKLY_POLE_MAX_BARS if is_weekly else FLAG_DAILY_POLE_MAX_BARS
    flag_min_bars = FLAG_WEEKLY_FLAG_MIN_BARS if is_weekly else FLAG_DAILY_FLAG_MIN_BARS
    flag_max_bars = FLAG_WEEKLY_FLAG_MAX_BARS if is_weekly else FLAG_DAILY_FLAG_MAX_BARS
    min_fit_len = 3 if is_weekly else 5

    total_candles = len(candles)
    min_required_bars = (20 if is_weekly else 40)
    diag_reasons: List[str] = []

    if total_candles < min_required_bars:
        reason = f"Insufficient history: {total_candles} bars, requires at least {min_required_bars} bars."
        if collect_diagnostics:
            return None, [reason]
        return None

    if not skip_liquidity:
        liq_ok, liq_err = passes_basic_liquidity(candles, timeframe=timeframe)
        if not liq_ok:
            return (None, [liq_err or "Failed liquidity filter."]) if collect_diagnostics else None

    eval_len = min(total_candles, pole_max_bars + flag_max_bars + 75)
    eval_candles = candles[-eval_len:]
    opens = [float(c[1]) for c in eval_candles]
    highs = [float(c[2]) for c in eval_candles]
    lows = [float(c[3]) for c in eval_candles]
    closes = [float(c[4]) for c in eval_candles]
    volumes = [float(c[5]) for c in eval_candles]
    body_highs = [max(o, c) for o, c in zip(opens, closes)]
    body_lows = [min(o, c) for o, c in zip(opens, closes)]

    cmp_price = closes[-1]
    last_idx = len(eval_candles) - 1

    # When full market history is present, reject downtrending / falling-44-SMA dead-cat bounces
    if total_candles >= 55 and len(closes) >= 54:
        sma44_now = sum(closes[-44:]) / 44.0
        sma44_prev10 = sum(closes[-54:-10]) / 44.0
        if cmp_price <= sma44_now or sma44_now < (sma44_prev10 * 0.998):
            reason = (
                f"Downtrend / falling 44 SMA rejected (CMP ₹{cmp_price:.2f}, "
                f"44 SMA now ₹{sma44_now:.2f} vs 10B ago ₹{sma44_prev10:.2f})."
            )
            return (None, [reason]) if collect_diagnostics else None

    # Fast pre-filter
    look_start = max(0, last_idx - (flag_max_bars + pole_max_bars))
    recent_high = max(highs[look_start:])
    recent_low = min(lows[look_start:])
    if recent_low <= 0 or ((recent_high - recent_low) / recent_low) < pole_min_rise:
        if collect_diagnostics:
            diag_reasons.append(
                f"Recent {flag_max_bars + pole_max_bars}-bar range {((recent_high - recent_low) / recent_low) * 100:.1f}% "
                f"below required {pole_min_rise * 100:.0f}% pole rise."
            )
            return None, diag_reasons
        return None

    cur_atr = atr(eval_candles, period=14)
    tolerance = compute_tolerance(cmp_price, cur_atr)

    # Candidate pole tops (check both body highs and wick highs for strong-body peaks)
    candidate_pole_tops = []
    earliest_top_idx = max(pole_min_bars, last_idx - flag_max_bars)
    latest_top_idx = last_idx - flag_min_bars + 1

    for i in range(earliest_top_idx, latest_top_idx + 1):
        if i >= 10:
            is_h_peak = highs[i] == max(highs[i - 2 : min(len(highs), i + 3)])
            is_b_peak = body_highs[i] == max(body_highs[i - 2 : min(len(body_highs), i + 3)])
            if is_h_peak or is_b_peak:
                candidate_pole_tops.append(i)

    if not candidate_pole_tops and latest_top_idx >= earliest_top_idx:
        slice_bodies = body_highs[earliest_top_idx : latest_top_idx + 1]
        best_i = earliest_top_idx + max(range(len(slice_bodies)), key=slice_bodies.__getitem__)
        candidate_pole_tops.append(best_i)

    best_setup = None
    best_rank = (-1, -1, -999.0)

    for pole_top_idx in candidate_pole_tops:
        pole_top_high = highs[pole_top_idx]
        pole_top_close = closes[pole_top_idx]

        # Ensure pole top is near prior macro highs (filters dead-cat bounces off deeper highs)
        prior_50_high = max(highs[max(0, pole_top_idx - 50) : pole_top_idx + 1])
        prior_90_high = max(highs[max(0, pole_top_idx - 90) : pole_top_idx + 1])
        if (prior_50_high > 0 and pole_top_high < (0.92 * prior_50_high)) or (
            total_candles >= 75 and prior_90_high > 0 and pole_top_close < (0.89 * prior_90_high)
        ):
            if collect_diagnostics:
                diag_reasons.append(
                    f"Pole top ₹{pole_top_high:.2f} is below momentum highs (50B ₹{prior_50_high:.2f} / 90B ₹{prior_90_high:.2f})."
                )
            continue

        # Pole base: lowest low in [pole_min_bars .. pole_max_bars] before pole top
        earliest_base_idx = max(0, pole_top_idx - pole_max_bars)
        latest_base_idx = pole_top_idx - (pole_min_bars - 1)
        if latest_base_idx < earliest_base_idx:
            continue

        base_search_slice = lows[earliest_base_idx : latest_base_idx + 1]
        pole_base_idx = earliest_base_idx + min(range(len(base_search_slice)), key=base_search_slice.__getitem__)
        pole_base_low = lows[pole_base_idx]
        pre_pole_close = closes[pole_base_idx - 1] if pole_base_idx > 0 else opens[pole_base_idx]
        pole_ref_base = min(closes[pole_base_idx], pre_pole_close, opens[pole_base_idx])
        if pole_ref_base <= 0:
            continue

        # Reject large bearish reversal top candle (>1.5% red drop) & excessive overnight gap (>5%)
        if pole_top_close > 0 and ((opens[pole_top_idx] - pole_top_close) / pole_top_close) > 0.015:
            if collect_diagnostics:
                diag_reasons.append("Pole ended on a sharp bearish reversal candle.")
            continue

        has_excessive_gap = False
        for k in range(pole_base_idx + 1, pole_top_idx + 1):
            if closes[k - 1] > 0 and ((opens[k] - closes[k - 1]) / closes[k - 1]) > 0.05:
                has_excessive_gap = True
                break
        if has_excessive_gap:
            if collect_diagnostics:
                diag_reasons.append("Pole contains an excessive overnight gap (> 5%) instead of steady buying impulse.")
            continue

        # 1. Pole rise (plus ATR-normalized impulse check to reject high-beta drift)
        pole_rise = (pole_top_close - pole_ref_base) / pole_ref_base
        pole_height = pole_top_high - pole_base_low
        if pole_rise < pole_min_rise or (cur_atr > 0 and pole_height < (FLAG_POLE_MIN_ATR_MULT * cur_atr)):
            if collect_diagnostics:
                diag_reasons.append(f"Pole rise {pole_rise * 100:.1f}% below required {pole_min_rise * 100:.0f}% / ATR impulse.")
            continue

        # 2. Green candles ratio in pole
        pole_c = closes[pole_base_idx : pole_top_idx + 1]
        pole_o = opens[pole_base_idx : pole_top_idx + 1]
        green_count = sum(1 for c, o in zip(pole_c, pole_o) if c > o)
        if (green_count / len(pole_c)) < FLAG_POLE_GREEN_RATIO:
            if collect_diagnostics:
                diag_reasons.append(f"Pole green bars {(green_count / len(pole_c)) * 100:.0f}% below required 60%.")
            continue

        # 3. Pole volume surge (uses robust 20-bar baseline before pole base)
        pole_vols = volumes[pole_base_idx : pole_top_idx + 1]
        avg_pole_vol = sum(pole_vols) / len(pole_vols)
        avg_pre_vol = robust_avg_volume(volumes, end_idx=pole_base_idx, lookback=20) if pole_base_idx >= 3 else 0.0
        if avg_pre_vol <= 0 or avg_pole_vol < (FLAG_POLE_VOL_MULT * avg_pre_vol):
            if collect_diagnostics:
                diag_reasons.append(f"Pole volume surge {avg_pole_vol / max(1.0, avg_pre_vol):.2f}x below required {FLAG_POLE_VOL_MULT:.2f}x.")
            continue

        # 4. Flag consolidation (starts strictly AFTER pole_top_idx)
        flag_start_idx = pole_top_idx + 1
        flag_candles = eval_candles[flag_start_idx : last_idx + 1]
        flag_len = len(flag_candles)
        if flag_len < flag_min_bars or flag_len > (flag_max_bars + 2):
            continue

        flag_opens = opens[flag_start_idx : last_idx + 1]
        flag_closes = closes[flag_start_idx : last_idx + 1]
        flag_highs = highs[flag_start_idx : last_idx + 1]
        flag_lows = lows[flag_start_idx : last_idx + 1]
        flag_vols = volumes[flag_start_idx : last_idx + 1]

        pole_top_body = body_highs[pole_top_idx]
        pole_base_body = body_lows[pole_base_idx]
        pole_body_height = max(1e-9, pole_top_body - pole_base_body)
        min_flag_low = min(flag_lows)
        min_flag_body_low = min(min(o, c) for o, c in zip(flag_opens, flag_closes))

        # Body retracement <= 50% & extreme wick retracement <= 65% of pole impulse
        retrace = (pole_top_body - min_flag_body_low) / pole_body_height
        wick_retrace = (pole_top_high - min_flag_low) / max(1e-9, pole_height)
        if retrace > FLAG_MAX_RETRACE or wick_retrace > FLAG_MAX_WICK_RETRACE:
            if collect_diagnostics:
                diag_reasons.append(f"Flag retraced {max(retrace, wick_retrace) * 100:.1f}% of pole.")
            continue

        if any(c < pole_base_low for c in flag_closes):
            if collect_diagnostics:
                diag_reasons.append("Close fell below pole base low.")
            continue

        # 5. Evaluate Status (Breakout -> Retest -> Forming), fitting strong-body channel strictly BEFORE breakout
        status = None
        entry_type = None
        breakout_date = None
        channel_fit = None
        fit_used_len = flag_len
        v_flag_20 = robust_avg_volume(volumes, end_idx=len(volumes) - 1, lookback=20) or 1.0
        bo_vol_ratio = round(adjusted_bar_volume(flag_vols[-1], flag_candles[-1][0], timeframe=tf_norm) / max(1.0, v_flag_20), 2)

        # A. Confirmed Breakout in last 2 bars (must hold breakout above upper flag line without failing)
        for b_offset in (1, 2):
            b_idx = flag_len - b_offset
            if b_idx < min_fit_len:
                continue
            fit_res = _fit_flag_channel(
                flag_opens, flag_highs, flag_lows, flag_closes, flag_vols, b_idx,
                avg_pole_vol, min_fit_len, pole_height, tolerance
            )
            if not fit_res:
                continue
            u_slope, u_int, u_r2, l_slope, l_int, l_r2, avg_f_vol = fit_res
            b_upper = u_slope * b_idx + u_int
            upper_now_b = u_slope * (flag_len - 1) + u_int
            lower_now_b = l_slope * (flag_len - 1) + l_int
            b_open = flag_opens[b_idx]
            b_high = flag_highs[b_idx]
            b_low = flag_lows[b_idx]
            b_close = flag_closes[b_idx]
            b_vol = flag_vols[b_idx]
            b_span = b_high - b_low
            b_range = max(1e-9, b_span)
            global_b_idx = flag_start_idx + b_idx
            b_v20 = robust_avg_volume(volumes, end_idx=global_b_idx, lookback=20)
            eff_b_vol = adjusted_bar_volume(b_vol, flag_candles[b_idx][0], timeframe=tf_norm)

            if (
                b_span > 0
                and b_close > b_open
                and ((b_close - b_open) / b_range) >= BREAKOUT_MIN_BODY_RATIO
                and ((b_close - b_low) / b_range) >= BREAKOUT_MIN_CLOSE_POS
                and b_close > (b_upper * (1.0 + FLAG_BREAKOUT_PRICE_BUFFER))
                and b_open <= (b_upper * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
            ):
                if eff_b_vol >= (FLAG_BREAKOUT_VOL_MULT * b_v20) and cmp_price <= (b_upper * (1.0 + FLAG_MAX_CHASE_PCT)):
                    # Subsequent bar (when b_offset == 2) must hold above current flag line cleanly
                    if b_offset == 2:
                        if (
                            cmp_price < (upper_now_b * (1.0 + FLAG_BREAKOUT_PRICE_BUFFER))
                            or flag_lows[-1] < lower_now_b
                            or (cmp_price < flag_opens[-1] and cmp_price < (b_open + b_close) / 2.0)
                        ):
                            continue
                    status = "Pole & Flag Breakout"
                    entry_type = "Flag Breakout Direct"
                    breakout_date = flag_candles[b_idx][0]
                    channel_fit = fit_res
                    fit_used_len = b_idx
                    bo_vol_ratio = round(eff_b_vol / max(1.0, b_v20), 2)
                    break

        # B. Retest Entry (requires volume-confirmed breakout + recent pullback holding above upper body line)
        if not status and flag_len >= (min_fit_len + FLAG_RETEST_LOOKBACK_MIN):
            for r_offset in range(FLAG_RETEST_LOOKBACK_MIN, min(flag_len - min_fit_len, FLAG_RETEST_LOOKBACK_MAX) + 1):
                p_idx = flag_len - 1 - r_offset
                if p_idx < min_fit_len:
                    break
                fit_res = _fit_flag_channel(
                    flag_opens, flag_highs, flag_lows, flag_closes, flag_vols, p_idx,
                    avg_pole_vol, min_fit_len, pole_height, tolerance
                )
                if not fit_res:
                    continue
                u_slope, u_int, u_r2, l_slope, l_int, l_r2, avg_f_vol = fit_res
                p_upper = u_slope * p_idx + u_int
                upper_now_r = u_slope * (flag_len - 1) + u_int

                # Check breakout candle had volume surge too
                global_p_idx = flag_start_idx + p_idx
                p_v20 = robust_avg_volume(volumes, end_idx=global_p_idx, lookback=20)
                eff_p_vol = adjusted_bar_volume(flag_vols[p_idx], flag_candles[p_idx][0], timeframe=tf_norm)
                if eff_p_vol < (FLAG_BREAKOUT_VOL_MULT * p_v20):
                    continue

                p_range = max(1e-9, flag_highs[p_idx] - flag_lows[p_idx])
                if (
                    flag_closes[p_idx] > flag_opens[p_idx]
                    and ((flag_closes[p_idx] - flag_opens[p_idx]) / p_range) >= 0.35
                    and flag_closes[p_idx] > (p_upper * (1.0 + FLAG_BREAKOUT_PRICE_BUFFER))
                    and flag_opens[p_idx] <= (p_upper * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
                ):
                    if any(flag_closes[m] < (u_slope * m + u_int) * 0.996 for m in range(p_idx + 1, flag_len)):
                        continue
                    touched_retest = any(
                        flag_lows[m] <= (u_slope * m + u_int + tolerance)
                        for m in range(p_idx + 1, flag_len)
                    )
                    cur_rng = max(1e-9, flag_highs[-1] - flag_lows[-1])
                    cur_lwick = min(flag_opens[-1], cmp_price) - flag_lows[-1]
                    cur_bullish_react = (cmp_price > flag_opens[-1]) or ((cur_lwick / cur_rng) >= 0.35)
                    if touched_retest and cmp_price >= (upper_now_r * 0.998) and cur_bullish_react:
                        if cmp_price <= (upper_now_r * 1.025):
                            status = "Pole & Flag Retest"
                            entry_type = "Flag Retest Entry"
                            breakout_date = flag_candles[p_idx][0]
                            channel_fit = fit_res
                            fit_used_len = p_idx
                            bo_vol_ratio = round(eff_p_vol / max(1.0, p_v20), 2)
                            break

        # C. Forming Watchlist (coiling cleanly inside strong-body flag channel with NO failed breakout)
        if not status and flag_len <= flag_max_bars:
            fit_res = _fit_flag_channel(
                flag_opens, flag_highs, flag_lows, flag_closes, flag_vols, flag_len,
                avg_pole_vol, min_fit_len, pole_height, tolerance
            )
            if fit_res:
                u_slope, u_int, u_r2, l_slope, l_int, l_r2, avg_f_vol = fit_res
                upper_now_f = u_slope * (flag_len - 1) + u_int
                lower_now_f = l_slope * (flag_len - 1) + l_int
                # Reject failed intraday breakout rejection on final candle or weak close below lower support
                failed_intraday_bo = (
                    (flag_highs[-1] > upper_now_f * 1.005 and cmp_price < flag_opens[-1])
                    or (flag_len >= 2 and flag_closes[-2] > (u_slope * (flag_len - 2) + u_int) and cmp_price < flag_opens[-1])
                )
                if (
                    not failed_intraday_bo
                    and cmp_price >= lower_now_f
                    and (upper_now_f * (1.0 - FLAG_FORMING_BAND_PCT)) <= cmp_price <= (upper_now_f * (1.0 + FLAG_BREAKOUT_PRICE_BUFFER))
                ):
                    status = "Pole & Flag Forming"
                    entry_type = "Flag Forming Watchlist"
                    channel_fit = fit_res
                    fit_used_len = flag_len

        if not status or not channel_fit:
            if collect_diagnostics:
                diag_reasons.append("Flag channel tightness, parallel slope, volume dry-up, or breakout rules were not met.")
            continue

        upper_slope, upper_intercept, upper_r2, lower_slope, lower_intercept, lower_r2, avg_flag_vol = channel_fit
        flag_last_x = flag_len - 1
        line_end_x = fit_used_len - 1
        upper_line_now = upper_slope * flag_last_x + upper_intercept
        lower_line_now = lower_slope * flag_last_x + lower_intercept
        if upper_line_now <= 0:
            continue

        pre_supply_highs = highs[:pole_base_idx]
        overhead = nearest_overhead_supply(pre_supply_highs, upper_line_now, excl_tail=1, min_gap_pct=0.020)
        overhead_gap_pct = round(((overhead - upper_line_now) / upper_line_now) * 100.0, 2) if (overhead and upper_line_now > 0) else None

        avg_flag_p = sum(flag_closes[:fit_used_len]) / max(1, fit_used_len)
        conf = 75
        if (green_count / len(pole_c)) >= 0.70:
            conf += 5
        if avg_flag_vol < (0.65 * avg_pole_vol):
            conf += 5
        if upper_r2 >= 0.70:
            conf += 5
        if avg_flag_p > 0 and (abs(upper_slope - lower_slope) / avg_flag_p) <= 0.0004:
            conf += 5
        if status in ("Pole & Flag Breakout", "Pole & Flag Retest") and bo_vol_ratio >= 1.5:
            conf += 4
        if overhead is not None and overhead < (upper_line_now + 0.55 * pole_height):
            conf -= 4
        if overhead_gap_pct is not None and overhead_gap_pct < 3.0:
            conf -= 3
        conf = max(55, min(98, conf))

        if status == "Pole & Flag Forming" and conf < FLAG_FORMING_MIN_CONFIDENCE:
            if collect_diagnostics:
                diag_reasons.append(f"Forming flag quality {conf}% below {FLAG_FORMING_MIN_CONFIDENCE}% threshold.")
            continue

        # Draw flag body channel lines cleanly across the flag (and through breakout bar when confirmed)
        flag_dates = [str(c[0])[:10] for c in flag_candles]
        draw_end_x = fit_used_len if (status == "Pole & Flag Breakout" and fit_used_len < flag_len) else line_end_x
        u_start_val = round(upper_intercept, 2)
        u_end_val = round(upper_slope * draw_end_x + upper_intercept, 2)
        l_start_val = round(lower_intercept, 2)
        l_end_val = round(lower_slope * draw_end_x + lower_intercept, 2)
        upper_line_points = [
            {"time": flag_dates[0], "value": u_start_val},
            {"time": flag_dates[draw_end_x], "value": u_end_val},
        ]
        lower_line_points = [
            {"time": flag_dates[0], "value": l_start_val},
            {"time": flag_dates[draw_end_x], "value": l_end_val},
        ]
        triangle_overlay = {
            "kind": "pole_and_flag",
            "label": "Bull Flag Channel",
            "fill_color": "rgba(41, 98, 255, 0.14)",
            "stroke_color": "#2962ff",
            "start_time": flag_dates[0],
            "end_time": flag_dates[draw_end_x],
            "upper_start": u_start_val,
            "upper_end": u_end_val,
            "lower_start": l_start_val,
            "lower_end": l_end_val,
            "breakout_level": round(upper_line_now, 2),
        }

        abs_dist = abs(round(((cmp_price - upper_line_now) / upper_line_now) * 100, 2))
        global_pole_base = total_candles - eval_len + pole_base_idx
        global_pole_top = total_candles - eval_len + pole_top_idx

        setup = {
            "symbol": symbol,
            "company": company,
            "pattern": "Pole & Flag",
            "status": status,
            "entry_type": entry_type,
            "cmp": round(cmp_price, 2),
            "confidence": conf,
            "pole_base_price": round(pole_base_low, 2),
            "pole_top_price": round(pole_top_high, 2),
            "pole_base_date": str(candles[global_pole_base][0])[:10],
            "pole_top_date": str(candles[global_pole_top][0])[:10],
            "pole_height": round(pole_height, 2),
            "pole_rise_pct": round(pole_rise * 100, 2),
            "pole_bars": (pole_top_idx - pole_base_idx) + 1,
            "flag_bars": fit_used_len,
            "pattern_bars": ((pole_top_idx - pole_base_idx) + 1) + fit_used_len,
            "flag_high": round(max(flag_highs), 2),
            "flag_low": round(min_flag_low, 2),
            "resistance_level": round(upper_line_now, 2),
            "support_level": round(lower_line_now, 2),
            "vol_ratio": bo_vol_ratio,
            "timeframe": tf_norm.capitalize(),
            "sparkline": [round(c, 2) for c in flag_closes[-12:]],
            "abs_distance": abs_dist,
            "distance_pct": round(((cmp_price - upper_line_now) / upper_line_now) * 100, 2),
            "breakout_date": str(breakout_date)[:10] if breakout_date else None,
            "upper_line_points": upper_line_points,
            "lower_line_points": lower_line_points,
            "flag_upper_line_points": upper_line_points,
            "flag_lower_line_points": lower_line_points,
            "triangle_overlay": triangle_overlay,
            "pole_overlay": {
                "base_time": str(candles[global_pole_base][0])[:10],
                "base_price": round(pole_base_low, 2),
                "top_time": str(candles[global_pole_top][0])[:10],
                "top_price": round(pole_top_high, 2),
                "rise_pct": round(pole_rise * 100, 2),
            },
            "pattern_start_date": str(candles[global_pole_base][0])[:10],
            "pattern_end_date": flag_dates[draw_end_x],
            "overhead_resistance": round(overhead, 2) if overhead is not None else None,
            "overhead_gap_pct": overhead_gap_pct,
            "reject_reasons": [],
        }

        setup_rank = (
            1 if status in ("Pole & Flag Breakout", "Pole & Flag Retest") else 0,
            conf,
            -abs_dist,
        )
        if best_setup is None or setup_rank > best_rank:
            best_rank = setup_rank
            best_setup = setup

    if collect_diagnostics:
        return best_setup, (diag_reasons if not best_setup else [])
    return best_setup


def get_pole_and_flag_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    setup, reasons = detect_pole_and_flag(
        symbol, company, candles, timeframe=timeframe, collect_diagnostics=True
    )
    if setup:
        return {"qualified": True, "setup": setup, "reject_reasons": []}

    seen = set()
    unique_reasons = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            unique_reasons.append(r)

    if not unique_reasons:
        tf_norm = timeframe.lower().strip()
        is_weekly = (tf_norm == "weekly")
        min_rise = FLAG_WEEKLY_POLE_MIN_RISE if is_weekly else FLAG_DAILY_POLE_MIN_RISE
        unique_reasons = [
            f"No qualifying pole & flag found (requires >= {min_rise * 100:.0f}% pole near 50-bar high, "
            f">= 60% green bars, parallel tight flag channel, and volume contraction)."
        ]

    return {"qualified": False, "setup": None, "reject_reasons": unique_reasons}
