"""
patterns/symmetrical_triangle.py — Body-Anchored Symmetrical Triangle Detector
==============================================================================
Matches clean Daily (20-90 bars) & Weekly (12-95 bars) Symmetrical Coils:
  - Anchors swing highs & swing lows strictly on CANDLE BODIES (max(O,C) / min(O,C))
    so trendlines are drawn from candle bodies rather than extreme wicks
  - Upper descending body line: normalized slope <= -0.04%/bar, R² >= 0.50, >= 2 touches
  - Lower ascending body line: normalized slope >= +0.04%/bar, R² >= 0.50, >= 2 touches
  - Strictly excludes downtrend crashes and V-bottom rebounds
  - Range contraction & coil volume dry-up measured prior to breakout
  - Apex convergence: breakout or BO Zone occurs between 40% and 95% of distance to apex
"""

from typing import Optional, Dict, Any, List, Tuple
from patterns.config import (
    DEFAULT_PIVOT_WINDOW,
    SYM_MIN_DAILY_BARS,
    SYM_MAX_DAILY_BARS,
    SYM_MIN_WEEKLY_BARS,
    SYM_MAX_WEEKLY_BARS,
    SYM_RES_MAX_SLOPE_NORM,
    SYM_SUP_MIN_SLOPE_NORM,
    SYM_MIN_R2,
    SYM_APEX_PROGRESS_MIN,
    SYM_APEX_PROGRESS_MAX,
    SYM_RANGE_CONTRACTION_MAX,
    SYM_VOLUME_DRYUP_MAX,
    SYM_MIN_BASE_HEIGHT_PCT,
    SYM_BREAKOUT_PRICE_BUFFER,
    SYM_BREAKOUT_VOL_MULT,
    SYM_MAX_CHASE_PCT,
    SYM_RETEST_LOOKBACK_MIN,
    SYM_RETEST_LOOKBACK_MAX,
    SYM_FORMING_BAND_PCT,
    SYM_STOP_ATR_MULT,
    SYM_MIN_RR,
)
from patterns.geometry import (
    atr,
    confirmed_pivots,
    select_boundary_pivots,
    line_value,
    compute_tolerance,
)


def _has_bullish_trend_context(
    candles: list,
    global_start: int,
    start_close: float,
    pat_len: int,
    is_weekly: bool,
    coil_min_body_low: float,
    cur_close: float,
) -> bool:
    """
    Validates bullish continuation context before the Symmetrical Triangle:
      - Rejects downtrend crashes, falling-MA bear bounces, and V-bottom collapses
      - Ensures price entered the coil from a prior bullish rally or stable higher base.
    """
    if global_start < 6:
        return pat_len >= 35

    lookback = min(global_start, 20 if is_weekly else 60)
    pre_slice = candles[global_start - lookback : global_start]
    pre_low = min(float(c[3]) for c in pre_slice)
    pre_high = max(float(c[2]) for c in pre_slice)

    # Reject overhead crashes regardless of pat_len (prevents DMART/CGPOWER/UBL style bear bounces)
    if start_close > 0 and pre_high > (start_close * 1.18):
        return False
    if coil_min_body_low > 0 and pre_high > (coil_min_body_low * 1.24):
        return False

    # Reject coils currently sitting deep in a declining 44-period moving average downtrend
    if len(candles) >= 46:
        all_closes = [float(c[4]) for c in candles]
        ma44_now = sum(all_closes[-44:]) / 44.0
        ma44_prev = sum(all_closes[-54:-10]) / 44.0 if len(all_closes) >= 54 else ma44_now
        if ma44_now < (ma44_prev * 0.992) and cur_close < ma44_now:
            return False

    min_rally = 0.10 if is_weekly else 0.08
    if pre_low > 0 and (start_close - pre_low) / pre_low >= min_rally:
        return True

    # Allow flat-to-rising stabilized pre-base if price holds upper half of prior range
    mid_pre = (pre_high + pre_low) / 2.0
    return start_close >= mid_pre


def _validate_symmetrical_touches(
    sh_in_pat: List[Tuple[int, float]],
    sl_in_pat: List[Tuple[int, float]],
    res_touches: List[Tuple[int, float]],
    sup_touches: List[Tuple[int, float]],
    res_slope: float,
    res_intercept: float,
    sup_slope: float,
    sup_intercept: float,
    window_body_highs: List[float],
    window_body_lows: List[float],
    window_highs: List[float],
    window_lows: List[float],
    pat_len: int,
    tolerance: float,
    cur_atr: float,
    max_pivot_idx: Optional[int] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Validates body-based symmetrical triangle swing structure and touch quality:
      - Enforces >= 2 confirmed body touches on each boundary with meaningful span
      - Enforces interleaved alternating oscillation (rejects V-bottom crash-and-bounce)
      - Enforces lower-high bodies on resistance & higher-low bodies on support
      - Ensures all candle bodies stay strictly bounded inside the trendlines.
    """
    check_end = pat_len if max_pivot_idx is None else max_pivot_idx
    if max_pivot_idx is not None:
        r_touches = [p for p in res_touches if p[0] < max_pivot_idx]
        s_touches = [p for p in sup_touches if p[0] < max_pivot_idx]
        sh_eval = [p for p in sh_in_pat if p[0] < max_pivot_idx]
        sl_eval = [p for p in sl_in_pat if p[0] < max_pivot_idx]
    else:
        r_touches = res_touches
        s_touches = sup_touches
        sh_eval = sh_in_pat
        sl_eval = sl_in_pat

    if len(r_touches) < 2 or len(s_touches) < 2:
        return False, "Fewer than 2 confirmed body touches on each trendline prior to breakout."

    min_line_span = max(6, int(pat_len * 0.25))
    if (r_touches[-1][0] - r_touches[0][0]) < min_line_span:
        return False, "Resistance touches too tightly clustered across pattern width."
    if (s_touches[-1][0] - s_touches[0][0]) < min_line_span:
        return False, "Support touches too tightly clustered across pattern width."

    r_start, r_end = r_touches[0][0], r_touches[-1][0]
    s_start, s_end = s_touches[0][0], s_touches[-1][0]
    if r_end <= s_start or s_end <= r_start:
        return False, "Swing highs and swing lows do not overlap into a coherent triangle."

    # Enforce alternating oscillation (at least 1 touch interleaved between the other boundary's first & last touch)
    has_mid_s = any(r_start < sx < r_end for sx, _ in s_touches)
    has_mid_r = any(s_start < rx < s_end for rx, _ in r_touches)
    if not (has_mid_s or has_mid_r):
        return False, "Touches do not alternate inside a converging triangle."

    # Enforce lower highs on resistance body line and higher lows on support body line
    if r_touches[-1][1] >= r_touches[0][1]:
        return False, "Upper resistance body touches do not form lower highs."
    if s_touches[-1][1] <= s_touches[0][1]:
        return False, "Lower support body touches do not form higher lows."

    step_tol = tolerance * 0.85
    for idx_k in range(1, len(r_touches)):
        if r_touches[idx_k][1] > r_touches[idx_k - 1][1] + step_tol:
            return False, "Upper trendline contains a higher-high body violation."
    for idx_k in range(1, len(s_touches)):
        if s_touches[idx_k][1] < s_touches[idx_k - 1][1] - step_tol:
            return False, "Lower trendline contains a lower-low body violation."

    # Body containment across the coil (rejects lines cutting straight through candle bodies)
    body_tol = tolerance * 0.85
    for k in range(r_start, check_end):
        u_k = line_value(res_slope, res_intercept, k)
        if window_body_highs[k] > (u_k + body_tol):
            return False, "Candle bodies break above the upper body trendline inside the coil."
    for k in range(s_start, check_end):
        l_k = line_value(sup_slope, sup_intercept, k)
        if window_body_lows[k] < (l_k - body_tol):
            return False, "Candle bodies break below the lower body trendline inside the coil."

    # Reject extreme interior wick spikes far outside the triangle
    spike_tol = tolerance * 2.80
    for k in range(r_start, check_end):
        if window_highs[k] > (line_value(res_slope, res_intercept, k) + spike_tol):
            return False, "Extreme rogue upper wick spikes outside upper trendline."
    for k in range(s_start, check_end):
        if window_lows[k] < (line_value(sup_slope, sup_intercept, k) - spike_tol):
            return False, "Extreme rogue lower wick drops outside lower trendline."

    # Interior confirmed body pivots must remain bounded
    bound_tol = tolerance * 1.40
    for idx, px in sh_eval:
        if px > line_value(res_slope, res_intercept, idx) + bound_tol:
            return False, "Interior swing high body breaks above upper resistance trendline."
    for idx, px in sl_eval:
        if px < line_value(sup_slope, sup_intercept, idx) - bound_tol:
            return False, "Interior swing low body breaks below lower support trendline."

    # Reject insignificant flat noise relative to ATR
    min_swing_amp = max(0.01, 0.50 * cur_atr)
    for idx, px in r_touches:
        if (px - line_value(sup_slope, sup_intercept, idx)) < min_swing_amp:
            return False, "Swing amplitude too small relative to ATR noise."

    return True, None


def detect_symmetrical_triangle(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    pivot_window: int = DEFAULT_PIVOT_WINDOW,
    collect_diagnostics: bool = False,
) -> Any:
    """
    Detects a body-anchored Symmetrical Triangle (Coil) matching descending lower-high
    bodies and ascending higher-low bodies.
    """
    is_weekly = (timeframe.lower() == "weekly")
    min_bars = SYM_MIN_WEEKLY_BARS if is_weekly else SYM_MIN_DAILY_BARS
    max_bars = SYM_MAX_WEEKLY_BARS if is_weekly else SYM_MAX_DAILY_BARS

    total_candles = len(candles)
    diag_reasons: List[str] = []

    if total_candles < (min_bars + 5):
        reason = f"Insufficient history: {total_candles} bars, requires at least {min_bars + 5} bars."
        if collect_diagnostics:
            return None, [reason]
        return None

    cur_atr = atr(candles, period=14)
    cmp_price = float(candles[-1][4])
    tolerance = compute_tolerance(cmp_price, cur_atr)

    eval_slice_len = min(total_candles, max_bars + 10)
    eval_candles = candles[-eval_slice_len:]
    eval_opens = [float(c[1]) for c in eval_candles]
    eval_highs = [float(c[2]) for c in eval_candles]
    eval_lows = [float(c[3]) for c in eval_candles]
    eval_closes = [float(c[4]) for c in eval_candles]
    eval_volumes = [float(c[5]) for c in eval_candles]

    # Body highs and body lows (trendlines are anchored strictly on candle bodies, NOT wicks)
    eval_body_highs = [max(o, c) for o, c in zip(eval_opens, eval_closes)]
    eval_body_lows = [min(o, c) for o, c in zip(eval_opens, eval_closes)]

    # Pre-filter: exclude deep downtrend stocks (> 22% below recent peak)
    recent_high = max(eval_body_highs[-min(len(eval_body_highs), max_bars):])
    if recent_high > 0 and (recent_high - cmp_price) / recent_high > 0.22:
        if collect_diagnostics:
            diag_reasons.append(
                f"Price is {((recent_high - cmp_price) / recent_high) * 100:.1f}% below recent body high (> 22%)."
            )
            return None, diag_reasons
        return None

    # Confirmed pivots on CANDLE BODIES
    all_sh, all_sl = confirmed_pivots(
        eval_body_highs, eval_body_lows, window=pivot_window, min_separation=3
    )

    if len(all_sh) < 2 or len(all_sl) < 2:
        reason = f"Not enough confirmed body swing pivots: found {len(all_sh)} highs, {len(all_sl)} lows (minimum 2 each required)."
        if collect_diagnostics:
            return None, [reason]
        return None

    last_idx = len(eval_candles) - 1
    candidate_starts = []
    for p_idx, _ in all_sh + all_sl:
        bars_back = last_idx - p_idx
        if (min_bars - 1) <= bars_back < max_bars:
            candidate_starts.append(p_idx)

    if not candidate_starts:
        reason = f"No confirmed body pivots located within consolidation lookback range ({min_bars}–{max_bars} bars)."
        if collect_diagnostics:
            return None, [reason]
        return None

    candidate_starts = sorted(set(candidate_starts))
    best_setup = None

    for start_idx in candidate_starts:
        pat_len = eval_slice_len - start_idx
        if pat_len < min_bars or pat_len > max_bars:
            continue

        window_opens = eval_opens[start_idx:]
        window_highs = eval_highs[start_idx:]
        window_lows = eval_lows[start_idx:]
        window_closes = eval_closes[start_idx:]
        window_volumes = eval_volumes[start_idx:]
        window_body_highs = eval_body_highs[start_idx:]
        window_body_lows = eval_body_lows[start_idx:]

        global_start = total_candles - eval_slice_len + start_idx
        coil_min_body_low = min(window_body_lows)
        if not _has_bullish_trend_context(
            candles, global_start, window_closes[0], pat_len, is_weekly, coil_min_body_low, cmp_price
        ):
            if collect_diagnostics:
                diag_reasons.append("Prior trend check failed: Downtrend, falling 44 MA, or overhead crash rejected.")
            continue

        sh_in_pat = [(idx - start_idx, px) for idx, px in all_sh if idx >= start_idx]
        sl_in_pat = [(idx - start_idx, px) for idx, px in all_sl if idx >= start_idx]

        if len(sh_in_pat) < 2 or len(sl_in_pat) < 2:
            if collect_diagnostics:
                diag_reasons.append(f"Insufficient body pivots in consolidation window: {len(sh_in_pat)} highs, {len(sl_in_pat)} lows.")
            continue

        # 1. Range contraction & coil volume dry-up
        coil_len = max(9, pat_len - 2)
        half_len = max(3, coil_len // 2)
        third_len = coil_len // 3
        if third_len >= 3:
            avg_range_first = sum(window_highs[i] - window_lows[i] for i in range(half_len)) / half_len
            avg_range_last = sum(window_highs[i] - window_lows[i] for i in range(coil_len - third_len, coil_len)) / third_len

            if avg_range_first <= 0 or (avg_range_last / avg_range_first) > SYM_RANGE_CONTRACTION_MAX:
                if collect_diagnostics:
                    diag_reasons.append(
                        f"Range contraction failed: late coil range is "
                        f"{(avg_range_last / max(1e-9, avg_range_first)) * 100:.1f}% of early coil (must be <= {SYM_RANGE_CONTRACTION_MAX * 100:.0f}%)."
                    )
                continue

            avg_vol_first = sum(window_volumes[:half_len]) / half_len
            avg_vol_last = sum(window_volumes[coil_len - third_len : coil_len]) / third_len
            if avg_vol_first > 0 and (avg_vol_last / avg_vol_first) >= SYM_VOLUME_DRYUP_MAX:
                if collect_diagnostics:
                    diag_reasons.append(
                        f"Volume dry-up failed: pre-breakout coil volume is {(avg_vol_last / avg_vol_first) * 100:.1f}% "
                        f"of early volume (must be < {SYM_VOLUME_DRYUP_MAX * 100:.0f}%)."
                    )
                continue

        avg_price = sum(window_closes) / pat_len
        min_line_span = max(6, int(pat_len * 0.25))

        # 2. Upper descending body line via outer boundary selection on body highs
        res_sh = sh_in_pat
        res_slope, res_intercept, res_r2, _, res_touches = select_boundary_pivots(
            res_sh,
            window_body_highs,
            tolerance,
            line_type="upper",
            min_span=min_line_span,
            min_r2=SYM_MIN_R2,
            upper_close_limit_idx=max(0, pat_len - 2),
        )
        norm_res_slope = res_slope / avg_price

        tail_cut = pat_len - SYM_RETEST_LOOKBACK_MAX - 1
        if pat_len >= (SYM_RETEST_LOOKBACK_MAX + 3) and len(sh_in_pat) >= 3 and sh_in_pat[-1][0] >= tail_cut:
            pre_sh = [p for p in sh_in_pat if p[0] < tail_cut]
            if len(pre_sh) >= 2:
                p_slope, p_int, p_r2, _, p_touches = select_boundary_pivots(
                    pre_sh,
                    window_body_highs,
                    tolerance,
                    line_type="upper",
                    min_span=min_line_span,
                    min_r2=SYM_MIN_R2,
                    upper_close_limit_idx=tail_cut,
                )
                if len(p_touches) >= 2 and p_r2 >= SYM_MIN_R2 and (p_slope / avg_price) <= SYM_RES_MAX_SLOPE_NORM:
                    tail_has_bo = any(
                        window_closes[k] > (line_value(p_slope, p_int, k) + tolerance)
                        for k in range(tail_cut, max(tail_cut, pat_len - SYM_RETEST_LOOKBACK_MIN))
                    )
                    if tail_has_bo and sh_in_pat[-1][1] > (line_value(p_slope, p_int, sh_in_pat[-1][0]) + tolerance):
                        res_sh = pre_sh
                        res_slope, res_intercept, res_r2 = p_slope, p_int, p_r2
                        norm_res_slope = res_slope / avg_price
                        res_touches = p_touches

        if norm_res_slope > SYM_RES_MAX_SLOPE_NORM:
            if collect_diagnostics:
                diag_reasons.append(
                    f"Upper body line not descending: slope is {norm_res_slope * 100:+.3f}% per bar."
                )
            continue

        if res_r2 < SYM_MIN_R2:
            if collect_diagnostics:
                diag_reasons.append(f"Upper body line fit quality R² = {res_r2:.2f} (below required {SYM_MIN_R2:.2f}).")
            continue

        if len(res_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append(f"Upper descending body line touches: {len(res_touches)} (minimum 2 required).")
            continue

        # 3. Lower ascending body line via outer boundary selection on body lows
        sup_slope, sup_intercept, sup_r2, sup_valid, sup_touches = select_boundary_pivots(
            sl_in_pat,
            window_body_lows,
            tolerance,
            line_type="lower",
            min_span=min_line_span,
            min_r2=SYM_MIN_R2,
        )
        norm_sup_slope = sup_slope / avg_price

        if norm_sup_slope < SYM_SUP_MIN_SLOPE_NORM:
            if collect_diagnostics:
                diag_reasons.append(
                    f"Lower body line not ascending: slope is {norm_sup_slope * 100:+.3f}% per bar."
                )
            continue

        if sup_r2 < SYM_MIN_R2:
            if collect_diagnostics:
                diag_reasons.append(f"Lower body line fit quality R² = {sup_r2:.2f} (below required {SYM_MIN_R2:.2f}).")
            continue

        if not sup_valid:
            if collect_diagnostics:
                diag_reasons.append("Invalidated pattern: Candle body closed below lower ascending support trendline.")
            continue

        if len(sup_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append(f"Lower ascending body line touches: {len(sup_touches)} (minimum 2 required).")
            continue

        touches_ok, touch_err = _validate_symmetrical_touches(
            res_sh,
            sl_in_pat,
            res_touches,
            sup_touches,
            res_slope,
            res_intercept,
            sup_slope,
            sup_intercept,
            window_body_highs,
            window_body_lows,
            window_highs,
            window_lows,
            pat_len,
            tolerance,
            cur_atr,
        )
        if not touches_ok:
            if collect_diagnostics and touch_err:
                diag_reasons.append(touch_err)
            continue

        # 4. Base height at triangle start
        earliest_px = min(res_touches[0][0], sup_touches[0][0])
        y_res_start = line_value(res_slope, res_intercept, earliest_px)
        y_sup_start = line_value(sup_slope, sup_intercept, earliest_px)
        base_height = y_res_start - y_sup_start

        if base_height <= 0 or (base_height / avg_price) < SYM_MIN_BASE_HEIGHT_PCT or (base_height / avg_price) > 0.28:
            if collect_diagnostics:
                diag_reasons.append(f"Base height is {(base_height / avg_price) * 100:.1f}% of price (must stay between 4.0% and 28.0%).")
            continue

        # 5. Apex calculation & Symmetrical Alignment
        slope_diff = res_slope - sup_slope
        if abs(slope_diff) < 1e-9 or res_slope >= 0 or sup_slope <= 0:
            continue

        x_apex = (sup_intercept - res_intercept) / slope_diff
        if x_apex <= (pat_len - 2):
            if collect_diagnostics:
                diag_reasons.append("Lines already crossed past apex before current setup.")
            continue

        y_apex = line_value(res_slope, res_intercept, x_apex)
        apex_vertical_ratio = (y_apex - y_sup_start) / base_height if base_height > 0 else 0.5
        if not (0.14 <= apex_vertical_ratio <= 0.86):
            if collect_diagnostics:
                diag_reasons.append(
                    f"Asymmetric / wedge-like apex alignment ({apex_vertical_ratio * 100:.0f}% of base height)."
                )
            continue

        # 6. Status Classification (Strict Bullish BUY-Only)
        pattern_window = eval_candles[start_idx:]
        cur_close = window_closes[-1]
        cur_open = window_opens[-1]
        cur_low = window_lows[-1]
        cur_high = window_highs[-1]
        cur_vol = window_volumes[-1]
        v_20 = (sum(window_volumes[-21:-1]) / 20.0) if pat_len >= 21 else (sum(window_volumes[:-1] or window_volumes) / max(1, pat_len - 1))

        upper_now = line_value(res_slope, res_intercept, pat_len - 1)
        lower_now = line_value(sup_slope, sup_intercept, pat_len - 1)

        if upper_now <= lower_now:
            continue
        if (upper_now - lower_now) > 0.90 * base_height:
            if collect_diagnostics:
                diag_reasons.append("Insufficient trendline convergence toward apex.")
            continue

        if cur_close < lower_now:
            if collect_diagnostics:
                diag_reasons.append(
                    f"Invalidated pattern: Close ₹{cur_close:.2f} broke below lower ascending support ₹{lower_now:.2f}."
                )
            continue

        status = None
        development_stage = None
        entry_type = None
        entry_price = None
        stop_loss = None
        breakout_date = None
        breakout_bar_idx = None

        # Check Confirmed Bullish Breakout in last 2 completed bars (no failed breakouts)
        close_viol_tol = max(cur_atr * 0.20, avg_price * 0.002)
        for b_offset in (1, 2):
            b_idx = pat_len - b_offset
            if b_idx < 4:
                continue
            b_close = window_closes[b_idx]
            b_open = window_opens[b_idx]
            b_range = max(1e-9, window_highs[b_idx] - window_lows[b_idx])
            b_vol = window_volumes[b_idx]
            b_upper = line_value(res_slope, res_intercept, b_idx)
            b_start = max(0, b_idx - 20)
            b_v20 = sum(window_volumes[b_start:b_idx]) / max(1, b_idx - b_start)

            if (
                b_close > b_open
                and ((b_close - b_open) / b_range) >= 0.30
                and b_close > (b_upper * (1.0 + SYM_BREAKOUT_PRICE_BUFFER))
            ):
                if b_vol >= (SYM_BREAKOUT_VOL_MULT * b_v20) and cur_close <= (b_upper * (1.0 + SYM_MAX_CHASE_PCT)):
                    if b_offset == 2:
                        if (
                            cur_close < max(upper_now, b_upper) * (1.0 + SYM_BREAKOUT_PRICE_BUFFER)
                            or (cur_close < cur_open and cur_close < (b_open + b_close) / 2.0)
                        ):
                            continue
                    pre_ok, _ = _validate_symmetrical_touches(
                        res_sh, sl_in_pat, res_touches, sup_touches,
                        res_slope, res_intercept, sup_slope, sup_intercept,
                        window_body_highs, window_body_lows, window_highs, window_lows,
                        pat_len, tolerance, cur_atr, max_pivot_idx=b_idx,
                    )
                    if not pre_ok:
                        continue
                    if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(res_touches[0][0], b_idx)):
                        continue
                    apex_progress = b_idx / x_apex
                    if SYM_APEX_PROGRESS_MIN <= apex_progress <= SYM_APEX_PROGRESS_MAX:
                        status = "Confirmed Breakout"
                        development_stage = "Confirmed Bullish Breakout"
                        entry_type = "Coil Breakout Entry"
                        entry_price = round(cur_close, 2)
                        breakout_date = pattern_window[b_idx][0]
                        breakout_bar_idx = b_idx
                        break

        # Check Bullish Breakout Retest Entry
        if not status and pat_len >= (SYM_RETEST_LOOKBACK_MAX + 3):
            for r_offset in range(SYM_RETEST_LOOKBACK_MIN, min(pat_len - 3, SYM_RETEST_LOOKBACK_MAX) + 1):
                prior_idx = pat_len - 1 - r_offset
                if prior_idx < 4:
                    break
                p_close = window_closes[prior_idx]
                p_open = window_opens[prior_idx]
                p_vol = window_volumes[prior_idx]
                p_upper = line_value(res_slope, res_intercept, prior_idx)
                p_start = max(0, prior_idx - 20)
                p_v20 = sum(window_volumes[p_start:prior_idx]) / max(1, prior_idx - p_start)

                if p_close > p_open and p_close > (p_upper * (1.0 + SYM_BREAKOUT_PRICE_BUFFER)):
                    if p_vol < (SYM_BREAKOUT_VOL_MULT * p_v20):
                        continue
                    pre_ok, _ = _validate_symmetrical_touches(
                        res_sh, sl_in_pat, res_touches, sup_touches,
                        res_slope, res_intercept, sup_slope, sup_intercept,
                        window_body_highs, window_body_lows, window_highs, window_lows,
                        pat_len, tolerance, cur_atr, max_pivot_idx=prior_idx,
                    )
                    if not pre_ok:
                        continue
                    if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(res_touches[0][0], prior_idx)):
                        continue
                    if any(window_closes[m] < line_value(res_slope, res_intercept, m) * 0.995 for m in range(prior_idx + 1, pat_len)):
                        continue
                    apex_progress = prior_idx / x_apex
                    if SYM_APEX_PROGRESS_MIN <= apex_progress <= SYM_APEX_PROGRESS_MAX:
                        retest_low = min(window_lows[prior_idx + 1 :])
                        touched_res = retest_low <= (p_upper + tolerance)
                        held_res = retest_low >= (min(upper_now, p_upper) - tolerance)
                        if touched_res and held_res and cur_close >= upper_now and cur_close <= (p_upper * (1.0 + SYM_MAX_CHASE_PCT)):
                            cur_rng = cur_high - cur_low
                            cur_lower_wick = min(cur_open, cur_close) - cur_low
                            bullish_react = (cur_close > cur_open) or (cur_rng > 0 and (cur_lower_wick / cur_rng) >= 0.35 and cur_close >= upper_now)
                            if bullish_react:
                                status = "Retest Entry"
                                development_stage = "Bullish Breakout Retest"
                                entry_type = "Coil Retest Entry"
                                entry_price = round(cur_close, 2)
                                breakout_date = pattern_window[prior_idx][0]
                                breakout_bar_idx = prior_idx
                                stop_loss = round(retest_low - (SYM_STOP_ATR_MULT * cur_atr), 2)
                                break

        # Check Forming (Bullish Breakout Watch near apex, rejecting failed breakouts)
        if not status:
            if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(res_touches[0][0], pat_len)):
                if collect_diagnostics:
                    diag_reasons.append("Upper descending body line violated (failed breakout) prior to forming zone.")
                continue
            failed_intraday_bo = (cur_high > upper_now * 1.005 and cur_close < cur_open)
            if not failed_intraday_bo and (upper_now * (1.0 - SYM_FORMING_BAND_PCT)) <= cur_close < upper_now:
                current_progress = (pat_len - 1) / x_apex
                if SYM_APEX_PROGRESS_MIN <= current_progress <= SYM_APEX_PROGRESS_MAX:
                    status = "Forming"
                    development_stage = "Bullish Breakout Watch"
                    entry_type = "Coil Forming Watchlist (BO Zone)"
                    entry_price = round(upper_now * 1.002, 2)
                    breakout_bar_idx = pat_len - 1

        if not status:
            if collect_diagnostics:
                dist_to_upper = ((upper_now - cur_close) / upper_now) * 100
                diag_reasons.append(
                    f"Price ₹{cur_close:.2f} is {dist_to_upper:.1f}% below upper body line ₹{upper_now:.2f}."
                )
            continue

        # 7. Stop Loss & Target (kept for backend API/test compatibility; not shown in UI)
        b_idx_eval = breakout_bar_idx if breakout_bar_idx is not None else (pat_len - 1)
        lower_line_at_breakout = line_value(sup_slope, sup_intercept, b_idx_eval)
        last_sl_price = sl_in_pat[-1][1]

        if stop_loss is None:
            tighter_support = max(last_sl_price, lower_line_at_breakout)
            raw_stop = tighter_support - (SYM_STOP_ATR_MULT * cur_atr)
            breakout_low = window_lows[b_idx_eval]
            if raw_stop >= breakout_low:
                raw_stop = breakout_low - (SYM_STOP_ATR_MULT * cur_atr)
            stop_loss = round(raw_stop, 2)

        target = round(entry_price + base_height, 2)
        risk = entry_price - stop_loss
        if risk <= 0:
            continue

        rr = round((target - entry_price) / risk, 2)
        if rr < SYM_MIN_RR:
            if collect_diagnostics:
                diag_reasons.append(f"Risk:Reward ratio 1:{rr:.2f} below 1:{SYM_MIN_RR} threshold.")
            continue

        conf_score = 72
        if len(res_touches) >= 3:
            conf_score += 8
        if len(sup_touches) >= 3:
            conf_score += 8
        if (res_r2 + sup_r2) / 2 >= 0.75:
            conf_score += 8
        if status == "Confirmed Breakout" and cur_vol >= (1.3 * v_20):
            conf_score += 4
        conf_score = min(98, conf_score)

        # Draw trendlines strictly from body touches (u_start_x / l_start_x) to end of coil
        dates_in_pattern = [c[0] for c in pattern_window]
        u_start_x = res_touches[0][0]
        l_start_x = sup_touches[0][0]
        upper_line_points = [
            {"time": dates_in_pattern[u_start_x], "value": round(res_slope * u_start_x + res_intercept, 2)},
            {"time": dates_in_pattern[-1], "value": round(res_slope * (pat_len - 1) + res_intercept, 2)},
        ]
        lower_line_points = [
            {"time": dates_in_pattern[l_start_x], "value": round(sup_slope * l_start_x + sup_intercept, 2)},
            {"time": dates_in_pattern[-1], "value": round(sup_slope * (pat_len - 1) + sup_intercept, 2)},
        ]
        upper_touch_points = [
            {"time": dates_in_pattern[idx], "price": round(price, 2), "index": idx}
            for idx, price in res_touches
        ]
        lower_touch_points = [
            {"time": dates_in_pattern[idx], "price": round(price, 2), "index": idx}
            for idx, price in sup_touches
        ]

        abs_dist = abs(round(((cur_close - upper_now) / upper_now) * 100, 2))
        effective_bars = (pat_len - 1) - min(u_start_x, l_start_x) + 1

        setup = {
            "symbol": symbol,
            "company": company,
            "pattern": "Symmetrical Triangle",
            "direction": "BULLISH_BUY_ONLY",
            "status": status,
            "development_stage": development_stage,
            "entry_type": entry_type,
            "apex_midpoint_ratio": round(apex_vertical_ratio, 3),
            "cmp": round(cur_close, 2),
            "resistance_level": round(upper_now, 2),
            "support_level": round(lower_now, 2),
            "triangle_height": round(base_height, 2),
            "base_height": round(base_height, 2),
            "buy_price": entry_price,
            "stop_loss": stop_loss,
            "target": target,
            "risk_reward": f"1:{rr}",
            "rr_ratio": rr,
            "touches": len(res_touches) + len(sup_touches),
            "upper_touches_count": len(res_touches),
            "lower_touches_count": len(sup_touches),
            "confidence": conf_score,
            "apex_bars_away": round(x_apex - (pat_len - 1), 1),
            "timeframe": timeframe.capitalize(),
            "sparkline": [round(c, 2) for c in window_closes[-12:]],
            "abs_distance": abs_dist,
            "distance_pct": round(((cur_close - upper_now) / upper_now) * 100, 2),
            "breakout_date": breakout_date,
            "upper_touches": upper_touch_points,
            "lower_touches": lower_touch_points,
            "upper_line_points": upper_line_points,
            "lower_line_points": lower_line_points,
            "pattern_start_date": dates_in_pattern[min(u_start_x, l_start_x)],
            "pattern_end_date": dates_in_pattern[-1],
            "pattern_bars": effective_bars,
            "reject_reasons": [],
        }

        if best_setup is None or (setup["confidence"], setup["touches"]) > (best_setup["confidence"], best_setup["touches"]):
            best_setup = setup

    if collect_diagnostics:
        return best_setup, (diag_reasons if not best_setup else [])
    return best_setup


def get_symmetrical_triangle_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Helper for debug endpoint /api/debug/<symbol> showing exact granular reject reasons."""
    setup, reasons = detect_symmetrical_triangle(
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
        unique_reasons = [
            f"No qualifying body-anchored Symmetrical Triangle found (requires bullish context, descending body highs, "
            f"ascending body lows with R² >= {SYM_MIN_R2}, contraction <= {SYM_RANGE_CONTRACTION_MAX * 100:.0f}%, "
            f"apex progress {SYM_APEX_PROGRESS_MIN * 100:.0f}–{SYM_APEX_PROGRESS_MAX * 100:.0f}%)."
        ]

    return {"qualified": False, "setup": None, "reject_reasons": unique_reasons}
