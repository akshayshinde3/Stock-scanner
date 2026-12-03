"""
patterns/symmetrical_triangle.py — StockEdge-Grade Symmetrical Triangle Detector
================================================================================
Matches crisp Daily (20–165 bars) & Weekly (12–95 bars) Symmetrical Triangles
with exact outer-envelope polygon geometry matching StockEdge purple shaded wedges:
  - Upper descending trendline across swing highs (slope <= -0.04%/bar, R² >= 0.55)
  - Lower ascending trendline across swing lows (slope >= +0.04%/bar, R² >= 0.55)
  - Orderly context (allows both prior rallies and clean consolidation pullbacks like ENRIN,
    while strictly rejecting severe bear-market crashes)
  - Limited, high-quality results only:
      * Confirmed Breakout / Retest Entry: strong green close + >= 1.25x volume
      * Near to Breakout (Forming): tight upper-half coil within 2.0% of upper trendline
        and triangle width compressed <= 58% of start height
  - Emits `triangle_overlay` with exact common left & right boundaries (`rgba(139, 92, 246, 0.14)`).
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
    SYM_MAX_END_HEIGHT_RATIO,
    SYM_RANGE_CONTRACTION_MAX,
    SYM_VOLUME_DRYUP_MAX,
    SYM_MIN_BASE_HEIGHT_PCT,
    SYM_BREAKOUT_PRICE_BUFFER,
    SYM_BREAKOUT_VOL_MULT,
    SYM_MAX_CHASE_PCT,
    SYM_RETEST_LOOKBACK_MIN,
    SYM_RETEST_LOOKBACK_MAX,
    SYM_FORMING_BAND_PCT,
    SYM_FORMING_MIN_CONFIDENCE,
    SYM_STOP_ATR_MULT,
    SYM_MIN_RR,
    MAX_BREAKOUT_GAP_OPEN_PCT,
)
from patterns.geometry import (
    atr,
    confirmed_pivots,
    select_boundary_pivots,
    line_value,
    compute_tolerance,
    adjusted_bar_volume,
    passes_basic_liquidity,
)


def _merge_multiscale_pivots(
    highs: List[float],
    lows: List[float],
    base_window: int,
    min_sep: int = 3,
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """Combines base and macro pivots so 6M–1Y wedges (e.g. CHOICEIN 1Y) retain major outer bounds."""
    sh2, sl2 = confirmed_pivots(highs, lows, window=base_window, min_separation=min_sep)
    sh4, sl4 = confirmed_pivots(highs, lows, window=max(3, base_window + 2), min_separation=max(4, min_sep + 2))

    def _dedup(items: List[Tuple[int, float]], is_high: bool) -> List[Tuple[int, float]]:
        merged: Dict[int, float] = {}
        for idx, px in items:
            merged[idx] = px
        ordered = sorted(merged.items(), key=lambda x: x[0])
        out: List[Tuple[int, float]] = []
        for idx, px in ordered:
            if out and (idx - out[-1][0]) < min_sep:
                if (is_high and px > out[-1][1]) or ((not is_high) and px < out[-1][1]):
                    out[-1] = (idx, px)
            else:
                out.append((idx, px))
        return out

    return _dedup(sh2 + sh4, is_high=True), _dedup(sl2 + sl4, is_high=False)


def _has_constructive_context(
    candles: list,
    global_start: int,
    start_close: float,
    pat_len: int,
    is_weekly: bool,
    coil_min_low: float,
    cur_close: float,
) -> bool:
    """
    Permits both prior uptrend continuations (CHOICEIN) and orderly mid-trend
    consolidations (ENRIN) while strictly rejecting severe crashes and deep bear trends.
    """
    if global_start < 6:
        return pat_len >= 28

    lookback = min(global_start, 20 if is_weekly else 60)
    pre_slice = candles[global_start - lookback : global_start]
    pre_low = min(float(c[3]) for c in pre_slice)
    pre_high = max(float(c[2]) for c in pre_slice)

    # Always reject severe overhead crashes (> 32% above coil low)
    if coil_min_low > 0 and pre_high > (coil_min_low * 1.32):
        return False
    if start_close > 0 and pre_high > (start_close * 1.24):
        return False

    # Allow prior uptrend OR orderly pullback into a mature coil (>= 24 bars)
    min_rally = 0.08 if is_weekly else 0.06
    if pre_low > 0 and ((start_close - pre_low) / pre_low) >= min_rally:
        return True

    return pat_len >= (14 if is_weekly else 24)


def _validate_symmetrical_touches(
    sh_in_pat: List[Tuple[int, float]],
    sl_in_pat: List[Tuple[int, float]],
    res_touches: List[Tuple[int, float]],
    sup_touches: List[Tuple[int, float]],
    res_slope: float,
    res_intercept: float,
    sup_slope: float,
    sup_intercept: float,
    window_closes: List[float],
    window_highs: List[float],
    window_lows: List[float],
    pat_len: int,
    tolerance: float,
    cur_atr: float,
    max_pivot_idx: Optional[int] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Validates Symmetrical Triangle outer-envelope geometry:
      - Enforces >= 2 confirmed touches on each converging boundary
      - Alternating oscillation (interleaved highs and lows)
      - Strictly descending upper touches & ascending lower touches
      - Price enclosed cleanly inside the StockEdge shaded wedge.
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
        return False, "Fewer than 2 confirmed touches on each trendline prior to breakout."

    min_line_span = max(6, int(pat_len * 0.25))
    if (r_touches[-1][0] - r_touches[0][0]) < min_line_span:
        return False, "Resistance touches too tightly clustered across pattern width."
    if (s_touches[-1][0] - s_touches[0][0]) < min_line_span:
        return False, "Support touches too tightly clustered across pattern width."

    r_start, r_end = r_touches[0][0], r_touches[-1][0]
    s_start, s_end = s_touches[0][0], s_touches[-1][0]
    if r_end <= s_start or s_end <= r_start:
        return False, "Swing highs and swing lows do not overlap into a coherent triangle."

    has_mid_s = any(r_start < sx < r_end for sx, _ in s_touches)
    has_mid_r = any(s_start < rx < s_end for rx, _ in r_touches)
    if not (has_mid_s or has_mid_r):
        return False, "Touches do not alternate inside a converging triangle."

    if r_touches[-1][1] >= r_touches[0][1]:
        return False, "Upper resistance touches do not form lower highs."
    if s_touches[-1][1] <= s_touches[0][1]:
        return False, "Lower support touches do not form higher lows."

    step_tol = tolerance * 0.85
    for idx_k in range(1, len(r_touches)):
        if r_touches[idx_k][1] > r_touches[idx_k - 1][1] + step_tol:
            return False, "Upper trendline contains a higher-high violation."
    for idx_k in range(1, len(s_touches)):
        if s_touches[idx_k][1] < s_touches[idx_k - 1][1] - step_tol:
            return False, "Lower trendline contains a lower-low violation."

    # Close and outer wick containment so shaded triangle wraps price cleanly
    close_tol = max(tolerance * 0.90, cur_atr * 0.35)
    wick_tol = max(tolerance * 2.10, cur_atr * 1.15)
    for k in range(r_start, check_end):
        u_k = line_value(res_slope, res_intercept, k)
        if window_closes[k] > (u_k + close_tol):
            return False, "Close broke above upper descending trendline inside coil."
        if window_highs[k] > (u_k + wick_tol):
            return False, "Extreme upper wick spikes above upper trendline."
    for k in range(s_start, check_end):
        l_k = line_value(sup_slope, sup_intercept, k)
        if window_closes[k] < (l_k - close_tol):
            return False, "Close broke below lower ascending trendline inside coil."
        if window_lows[k] < (l_k - wick_tol):
            return False, "Extreme lower wick drops below lower trendline."

    bound_tol = tolerance * 1.55
    for idx, px in sh_eval:
        if px > line_value(res_slope, res_intercept, idx) + bound_tol:
            return False, "Interior swing high breaks above upper resistance trendline."
    for idx, px in sl_eval:
        if px < line_value(sup_slope, sup_intercept, idx) - bound_tol:
            return False, "Interior swing low breaks below lower support trendline."

    min_swing_amp = max(0.01, 0.55 * cur_atr)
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
    Detects high-conviction Symmetrical Triangle Breakouts, Retests, and tight
    Near-to-Breakout coils, outputting StockEdge-exact purple polygon geometry.
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = (tf_norm == "weekly")
    min_bars = SYM_MIN_WEEKLY_BARS if is_weekly else SYM_MIN_DAILY_BARS
    max_bars = SYM_MAX_WEEKLY_BARS if is_weekly else SYM_MAX_DAILY_BARS

    total_candles = len(candles) if candles else 0
    diag_reasons: List[str] = []

    if total_candles < (min_bars + 5):
        reason = f"Insufficient history: {total_candles} bars, requires at least {min_bars + 5} bars."
        return (None, [reason]) if collect_diagnostics else None

    liq_ok, liq_err = passes_basic_liquidity(candles, timeframe=tf_norm)
    if not liq_ok:
        return (None, [liq_err or "Failed liquidity filter."]) if collect_diagnostics else None

    cur_atr = atr(candles, period=14)
    cmp_price = float(candles[-1][4])
    tolerance = compute_tolerance(cmp_price, cur_atr)

    eval_slice_len = min(total_candles, max_bars + 15)
    eval_candles = candles[-eval_slice_len:]
    eval_opens = [float(c[1]) for c in eval_candles]
    eval_highs = [float(c[2]) for c in eval_candles]
    eval_lows = [float(c[3]) for c in eval_candles]
    eval_closes = [float(c[4]) for c in eval_candles]
    eval_volumes = [float(c[5]) for c in eval_candles]

    # Pre-filter: exclude deep downtrend collapses (> 22% below peak or deep bear 44 MA)
    recent_high = max(eval_highs[-min(len(eval_highs), max_bars):])
    if recent_high > 0 and (recent_high - cmp_price) / recent_high > 0.22:
        reason = f"Price is {((recent_high - cmp_price) / recent_high) * 100:.1f}% below recent peak (> 22%)."
        return (None, [reason]) if collect_diagnostics else None

    if len(candles) >= 54:
        ma_c = eval_closes if len(eval_closes) >= 54 else [float(c[4]) for c in candles]
        ma44_now = sum(ma_c[-44:]) / 44.0
        ma44_prev = sum(ma_c[-54:-10]) / 44.0
        if ma44_now < (ma44_prev * 0.985) and cmp_price < (ma44_now * 0.96):
            reason = "Context check failed: sustained bear downtrend (falling 44 MA above price)."
            return (None, [reason]) if collect_diagnostics else None

    all_sh, all_sl = _merge_multiscale_pivots(
        eval_highs, eval_lows, base_window=pivot_window, min_sep=3
    )
    if len(all_sh) < 2 or len(all_sl) < 2:
        reason = f"Not enough confirmed swing pivots: found {len(all_sh)} highs, {len(all_sl)} lows (min 2 each)."
        return (None, [reason]) if collect_diagnostics else None

    last_idx = len(eval_candles) - 1
    candidate_starts = sorted({
        p_idx for p_idx, _ in (all_sh + all_sl)
        if (min_bars - 1) <= (last_idx - p_idx) < max_bars
    })
    if not candidate_starts:
        reason = f"No confirmed swing pivots within consolidation range ({min_bars}–{max_bars} bars)."
        return (None, [reason]) if collect_diagnostics else None

    best_setup = None
    best_rank = (-1, -1, -1.0)

    for start_idx in candidate_starts:
        pat_len = eval_slice_len - start_idx
        if pat_len < min_bars or pat_len > max_bars:
            continue

        window_opens = eval_opens[start_idx:]
        window_highs = eval_highs[start_idx:]
        window_lows = eval_lows[start_idx:]
        window_closes = eval_closes[start_idx:]
        window_volumes = eval_volumes[start_idx:]

        global_start = total_candles - eval_slice_len + start_idx
        coil_min_low = min(window_lows)
        if not _has_constructive_context(
            candles, global_start, window_closes[0], pat_len, is_weekly, coil_min_low, cmp_price
        ):
            if collect_diagnostics:
                diag_reasons.append("Context check failed: severe crash or sustained bear trend.")
            continue

        sh_in_pat = [(idx - start_idx, px) for idx, px in all_sh if idx >= start_idx]
        sl_in_pat = [(idx - start_idx, px) for idx, px in all_sl if idx >= start_idx]
        if len(sh_in_pat) < 2 or len(sl_in_pat) < 2:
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
                    diag_reasons.append("Range contraction failed: late coil volatility not narrowing.")
                continue

            avg_vol_first = sum(window_volumes[:half_len]) / half_len
            avg_vol_last = sum(window_volumes[coil_len - third_len : coil_len]) / third_len
            if avg_vol_first > 0 and (avg_vol_last / avg_vol_first) >= SYM_VOLUME_DRYUP_MAX:
                if collect_diagnostics:
                    diag_reasons.append("Volume dry-up failed inside pre-breakout coil.")
                continue

        avg_price = sum(window_closes) / pat_len
        if avg_price <= 0:
            continue
        min_line_span = max(6, int(pat_len * 0.25))

        # 2. Upper descending outer boundary on swing highs (pre-filtered by slope)
        r_max_s = SYM_RES_MAX_SLOPE_NORM * avg_price
        res_sh = sh_in_pat
        res_slope, res_intercept, res_r2, _, res_touches = select_boundary_pivots(
            res_sh,
            window_closes,
            tolerance,
            line_type="upper",
            min_span=min_line_span,
            min_r2=SYM_MIN_R2,
            upper_close_limit_idx=max(0, pat_len - 3),
            max_slope=r_max_s,
        )
        norm_res_slope = res_slope / avg_price

        # Prevent breakout/post-breakout bars near tail from distorting descending resistance line
        tail_cut = pat_len - SYM_RETEST_LOOKBACK_MAX - 1
        if pat_len >= (SYM_RETEST_LOOKBACK_MAX + 5):
            pre_sh = [p for p in sh_in_pat if p[0] < tail_cut]
            if len(pre_sh) >= 2:
                need_tail_fit = (
                    (norm_res_slope > SYM_RES_MAX_SLOPE_NORM)
                    or (res_r2 < SYM_MIN_R2)
                    or (len(res_touches) < 2)
                    or (len(sh_in_pat) >= 3 and sh_in_pat[-1][0] >= tail_cut)
                )
                if need_tail_fit:
                    p_slope, p_int, p_r2, _, p_touches = select_boundary_pivots(
                        pre_sh,
                        window_closes,
                        tolerance,
                        line_type="upper",
                        min_span=min_line_span,
                        min_r2=SYM_MIN_R2,
                        upper_close_limit_idx=tail_cut,
                        max_slope=r_max_s,
                    )
                    if len(p_touches) >= 2 and p_r2 >= SYM_MIN_R2 and (p_slope / avg_price) <= SYM_RES_MAX_SLOPE_NORM:
                        tail_has_bo = any(
                            window_closes[k] > (line_value(p_slope, p_int, k) * (1.0 + SYM_BREAKOUT_PRICE_BUFFER))
                            for k in range(tail_cut, max(tail_cut, pat_len - SYM_RETEST_LOOKBACK_MIN + 1))
                        )
                        if tail_has_bo:
                            res_sh = pre_sh
                            res_slope, res_intercept, res_r2 = p_slope, p_int, p_r2
                            norm_res_slope = res_slope / avg_price
                            res_touches = p_touches

        if norm_res_slope > SYM_RES_MAX_SLOPE_NORM or res_r2 < SYM_MIN_R2 or len(res_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append("Upper descending resistance failed slope, R², or touch criteria.")
            continue

        # 3. Lower ascending outer boundary on swing lows (pre-filtered by slope)
        sup_slope, sup_intercept, sup_r2, sup_valid, sup_touches = select_boundary_pivots(
            sl_in_pat,
            window_closes,
            tolerance,
            line_type="lower",
            min_span=min_line_span,
            min_r2=SYM_MIN_R2,
            min_slope=SYM_SUP_MIN_SLOPE_NORM * avg_price,
        )
        norm_sup_slope = sup_slope / avg_price
        if norm_sup_slope < SYM_SUP_MIN_SLOPE_NORM or sup_r2 < SYM_MIN_R2 or not sup_valid or len(sup_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append("Lower ascending support failed slope, R², or touch criteria.")
            continue

        # 4. Base height at triangle common left vertical edge
        polygon_start_x = min(res_touches[0][0], sup_touches[0][0])
        y_res_start = line_value(res_slope, res_intercept, polygon_start_x)
        y_sup_start = line_value(sup_slope, sup_intercept, polygon_start_x)
        base_height = y_res_start - y_sup_start
        if base_height <= 0 or (base_height / avg_price) < SYM_MIN_BASE_HEIGHT_PCT or (base_height / avg_price) > 0.30:
            if collect_diagnostics:
                diag_reasons.append("Triangle base height outside [4.5%, 30.0%] range.")
            continue

        # 5. Apex calculation & Symmetrical Alignment
        slope_diff = res_slope - sup_slope
        if abs(slope_diff) < 1e-9 or res_slope >= 0 or sup_slope <= 0:
            continue

        x_apex = (sup_intercept - res_intercept) / slope_diff
        if x_apex <= (polygon_start_x + 12):
            continue

        y_apex = line_value(res_slope, res_intercept, x_apex)
        apex_vertical_ratio = (y_apex - y_sup_start) / base_height if base_height > 0 else 0.5
        if not (0.15 <= apex_vertical_ratio <= 0.85):
            if collect_diagnostics:
                diag_reasons.append("Asymmetric / wedge-like apex alignment rejected.")
            continue

        pattern_window = eval_candles[start_idx:]
        cur_close = window_closes[-1]
        cur_open = window_opens[-1]
        cur_low = window_lows[-1]
        cur_high = window_highs[-1]
        cur_vol = window_volumes[-1]
        v_20 = (sum(window_volumes[-21:-1]) / 20.0) if pat_len >= 21 else (sum(window_volumes[:-1] or window_volumes) / max(1, pat_len - 1))

        upper_now = line_value(res_slope, res_intercept, pat_len - 1)
        lower_now = line_value(sup_slope, sup_intercept, pat_len - 1)
        width_now = upper_now - lower_now
        if upper_now <= 0:
            continue

        if cur_close < lower_now and cur_close < upper_now:
            if collect_diagnostics:
                diag_reasons.append(f"Invalidated: Close ₹{cur_close:.2f} broke below ascending support ₹{lower_now:.2f}.")
            continue

        status = None
        development_stage = None
        entry_type = None
        entry_price = None
        stop_loss = None
        breakout_date = None
        breakout_bar_idx = None
        draw_end_x = pat_len - 1
        bo_vol_ratio = round(adjusted_bar_volume(cur_vol, pattern_window[-1][0], timeframe=tf_norm) / max(1.0, v_20), 2)

        # A. Confirmed Breakout (last 1–3 completed bars with strong green close + >= 1.25x volume)
        close_viol_tol = max(cur_atr * 0.25, avg_price * 0.0025)
        for b_offset in (1, 2, 3):
            b_idx = pat_len - b_offset
            if b_idx < 5 or b_idx <= (polygon_start_x + 3) or b_idx >= x_apex:
                continue
            b_upper = line_value(res_slope, res_intercept, b_idx)
            b_lower = line_value(sup_slope, sup_intercept, b_idx)
            width_at_b = b_upper - b_lower
            if width_at_b <= 0 or (width_at_b / base_height) > SYM_MAX_END_HEIGHT_RATIO:
                continue
            b_open = window_opens[b_idx]
            b_high = window_highs[b_idx]
            b_low = window_lows[b_idx]
            b_close = window_closes[b_idx]
            b_span = b_high - b_low
            b_vol = window_volumes[b_idx]
            b_start = max(0, b_idx - 20)
            b_v20 = sum(window_volumes[b_start:b_idx]) / max(1, b_idx - b_start)
            eff_b_vol = adjusted_bar_volume(b_vol, pattern_window[b_idx][0], timeframe=tf_norm)

            if (
                b_span <= 0
                or b_close <= b_open
                or ((b_close - b_open) / b_span) < 0.35
                or ((b_close - b_low) / b_span) < 0.50
                or b_close <= (b_upper * (1.0 + SYM_BREAKOUT_PRICE_BUFFER))
                or b_open > (b_upper * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
            ):
                continue
            if eff_b_vol < (SYM_BREAKOUT_VOL_MULT * b_v20):
                if collect_diagnostics:
                    diag_reasons.append("Symmetrical breakout lacked >= 1.25x volume confirmation.")
                continue
            if cur_close > (b_upper * (1.0 + SYM_MAX_CHASE_PCT)):
                if collect_diagnostics:
                    diag_reasons.append("Price already extended > 6% above breakout level.")
                continue
            if any(window_closes[m] < (line_value(res_slope, res_intercept, m) * 0.994) for m in range(b_idx, pat_len)):
                continue
            if b_offset >= 2 and cur_close < cur_open and cur_close < ((b_open + b_close) / 2.0):
                continue

            pre_ok, _ = _validate_symmetrical_touches(
                res_sh, sl_in_pat, res_touches, sup_touches,
                res_slope, res_intercept, sup_slope, sup_intercept,
                window_closes, window_highs, window_lows,
                pat_len, tolerance, cur_atr, max_pivot_idx=b_idx,
            )
            if not pre_ok:
                continue
            if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(polygon_start_x, b_idx)):
                continue

            apex_progress = (b_idx - polygon_start_x) / max(1.0, (x_apex - polygon_start_x))
            if SYM_APEX_PROGRESS_MIN <= apex_progress <= SYM_APEX_PROGRESS_MAX:
                status = "Confirmed Breakout"
                development_stage = "Confirmed Bullish Breakout"
                entry_type = "Coil Breakout Entry"
                entry_price = round(cur_close, 2)
                breakout_date = pattern_window[b_idx][0]
                breakout_bar_idx = b_idx
                draw_end_x = b_idx
                bo_vol_ratio = round(eff_b_vol / max(1.0, b_v20), 2)
                break

        # B. Bullish Breakout Retest Entry
        if not status and pat_len >= (SYM_RETEST_LOOKBACK_MAX + 4):
            for r_offset in range(SYM_RETEST_LOOKBACK_MIN, min(pat_len - 4, SYM_RETEST_LOOKBACK_MAX) + 1):
                prior_idx = pat_len - 1 - r_offset
                if prior_idx < 5 or prior_idx <= (polygon_start_x + 3) or prior_idx >= x_apex:
                    continue
                p_upper = line_value(res_slope, res_intercept, prior_idx)
                p_lower = line_value(sup_slope, sup_intercept, prior_idx)
                width_at_p = p_upper - p_lower
                if width_at_p <= 0 or (width_at_p / base_height) > SYM_MAX_END_HEIGHT_RATIO:
                    continue
                p_open = window_opens[prior_idx]
                p_high = window_highs[prior_idx]
                p_low = window_lows[prior_idx]
                p_close = window_closes[prior_idx]
                p_span = p_high - p_low
                p_start = max(0, prior_idx - 20)
                p_v20 = sum(window_volumes[p_start:prior_idx]) / max(1, prior_idx - p_start)
                eff_p_vol = adjusted_bar_volume(window_volumes[prior_idx], pattern_window[prior_idx][0], timeframe=tf_norm)

                if p_span <= 0 or p_close <= p_open or p_close <= (p_upper * (1.0 + SYM_BREAKOUT_PRICE_BUFFER)):
                    continue
                if eff_p_vol < (SYM_BREAKOUT_VOL_MULT * p_v20):
                    continue
                pre_ok, _ = _validate_symmetrical_touches(
                    res_sh, sl_in_pat, res_touches, sup_touches,
                    res_slope, res_intercept, sup_slope, sup_intercept,
                    window_closes, window_highs, window_lows,
                    pat_len, tolerance, cur_atr, max_pivot_idx=prior_idx,
                )
                if not pre_ok:
                    continue
                if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(polygon_start_x, prior_idx)):
                    continue
                if any(window_closes[m] < line_value(res_slope, res_intercept, m) * 0.992 for m in range(prior_idx + 1, pat_len)):
                    continue

                apex_progress = (prior_idx - polygon_start_x) / max(1.0, (x_apex - polygon_start_x))
                if SYM_APEX_PROGRESS_MIN <= apex_progress <= SYM_APEX_PROGRESS_MAX:
                    retest_low = min(window_lows[prior_idx + 1 :])
                    touched_res = retest_low <= (p_upper + tolerance)
                    held_res = retest_low >= (min(upper_now, p_upper) - tolerance)
                    if touched_res and held_res and cur_close >= upper_now and cur_close <= (p_upper * (1.0 + SYM_MAX_CHASE_PCT)):
                        cur_rng = max(1e-9, cur_high - cur_low)
                        cur_lower_wick = min(cur_open, cur_close) - cur_low
                        bullish_react = (cur_close >= cur_open) or ((cur_lower_wick / cur_rng) >= 0.35 and cur_close >= upper_now)
                        if bullish_react:
                            status = "Retest Entry"
                            development_stage = "Bullish Breakout Retest"
                            entry_type = "Coil Retest Entry"
                            entry_price = round(cur_close, 2)
                            breakout_date = pattern_window[prior_idx][0]
                            breakout_bar_idx = prior_idx
                            draw_end_x = prior_idx
                            stop_loss = round(retest_low - (SYM_STOP_ATR_MULT * cur_atr), 2)
                            bo_vol_ratio = round(eff_p_vol / max(1.0, p_v20), 2)
                            break

        # C. Near to Breakout (Forming — tight squeeze in upper half of coil right at apex doorstep)
        if not status:
            if x_apex <= (pat_len - 2) or width_now <= 0 or (width_now / base_height) > SYM_MAX_END_HEIGHT_RATIO:
                if collect_diagnostics:
                    diag_reasons.append("Triangle not converging into valid forming tip.")
                continue
            touches_ok_f, touch_err_f = _validate_symmetrical_touches(
                res_sh, sl_in_pat, res_touches, sup_touches,
                res_slope, res_intercept, sup_slope, sup_intercept,
                window_closes, window_highs, window_lows,
                pat_len, tolerance, cur_atr,
            )
            if not touches_ok_f:
                if collect_diagnostics and touch_err_f:
                    diag_reasons.append(touch_err_f)
                continue
            if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(polygon_start_x, pat_len)):
                if collect_diagnostics:
                    diag_reasons.append("Upper descending line previously violated without holding breakout.")
                continue
            cur_rng = max(1e-9, cur_high - cur_low)
            failed_intraday = (cur_high > upper_now * 1.005 and cur_close < cur_open)
            heavy_red = (cur_close < cur_open and ((cur_open - cur_close) / max(1e-9, cur_open) >= 0.015 or (cur_close - cur_low) / cur_rng < 0.35))
            pos_in_coil = (cur_close - lower_now) / max(1e-9, width_now)
            current_progress = (pat_len - 1 - polygon_start_x) / max(1.0, (x_apex - polygon_start_x))
            if (
                not failed_intraday
                and not heavy_red
                and pos_in_coil >= 0.55
                and (0.50 <= current_progress <= SYM_APEX_PROGRESS_MAX)
                and (upper_now * (1.0 - SYM_FORMING_BAND_PCT)) <= cur_close < upper_now
            ):
                status = "Forming"
                development_stage = "Near to Breakout"
                entry_type = "Near to Breakout (BO Zone)"
                entry_price = round(upper_now * 1.002, 2)
                breakout_bar_idx = pat_len - 1
                draw_end_x = pat_len - 1

        if not status:
            if collect_diagnostics:
                dist_to_upper = ((upper_now - cur_close) / upper_now) * 100.0
                diag_reasons.append(f"Price ₹{cur_close:.2f} is {dist_to_upper:.1f}% below descending resistance ₹{upper_now:.2f}.")
            continue

        # Target & Risk:Reward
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
        if (res_r2 + sup_r2) / 2.0 >= 0.72:
            conf_score += 6
        if (width_now / base_height) <= 0.45:
            conf_score += 3
        if status == "Confirmed Breakout" and bo_vol_ratio >= 1.4:
            conf_score += 4
        conf_score = min(98, conf_score)

        # Keep Near-to-Breakout list limited to highest quality setups
        if status == "Forming" and conf_score < SYM_FORMING_MIN_CONFIDENCE:
            if collect_diagnostics:
                diag_reasons.append(f"Forming quality {conf_score}% below {SYM_FORMING_MIN_CONFIDENCE}% selectivity threshold.")
            continue

        # Exact StockEdge common left-edge & right-edge shaded purple triangle geometry
        dates_in_pattern = [str(c[0])[:10] for c in pattern_window]
        start_time = dates_in_pattern[polygon_start_x]
        end_time = dates_in_pattern[draw_end_x]
        u_start_val = round(line_value(res_slope, res_intercept, polygon_start_x), 2)
        u_end_val = round(line_value(res_slope, res_intercept, draw_end_x), 2)
        l_start_val = round(line_value(sup_slope, sup_intercept, polygon_start_x), 2)
        l_end_val = round(line_value(sup_slope, sup_intercept, draw_end_x), 2)

        upper_line_points = [
            {"time": start_time, "value": u_start_val},
            {"time": end_time, "value": u_end_val},
        ]
        lower_line_points = [
            {"time": start_time, "value": l_start_val},
            {"time": end_time, "value": l_end_val},
        ]
        triangle_overlay = {
            "kind": "symmetrical",
            "fill_color": "rgba(139, 92, 246, 0.14)",
            "stroke_color": "#7e57c2",
            "start_time": start_time,
            "end_time": end_time,
            "upper_start": u_start_val,
            "upper_end": u_end_val,
            "lower_start": l_start_val,
            "lower_end": l_end_val,
            "breakout_level": u_end_val,
        }

        upper_touch_points = [
            {"time": dates_in_pattern[idx], "price": round(price, 2), "index": idx}
            for idx, price in res_touches
        ]
        lower_touch_points = [
            {"time": dates_in_pattern[idx], "price": round(price, 2), "index": idx}
            for idx, price in sup_touches
        ]

        abs_dist = abs(round(((cur_close - upper_now) / upper_now) * 100.0, 2))
        effective_bars = draw_end_x - polygon_start_x + 1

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
            "resistance_level": round(u_end_val, 2),
            "support_level": round(l_end_val, 2),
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
            "vol_ratio": bo_vol_ratio,
            "confidence": conf_score,
            "apex_bars_away": round(x_apex - (pat_len - 1), 1),
            "timeframe": timeframe.capitalize(),
            "sparkline": [round(c, 2) for c in window_closes[-12:]],
            "abs_distance": abs_dist,
            "distance_pct": round(((cur_close - upper_now) / upper_now) * 100.0, 2),
            "breakout_date": breakout_date,
            "upper_touches": upper_touch_points,
            "lower_touches": lower_touch_points,
            "upper_line_points": upper_line_points,
            "lower_line_points": lower_line_points,
            "triangle_overlay": triangle_overlay,
            "pattern_start_date": start_time,
            "pattern_end_date": end_time,
            "pattern_bars": effective_bars,
            "reject_reasons": [],
        }

        rank = (
            1 if status in ("Confirmed Breakout", "Retest Entry") else 0,
            conf_score,
            round(len(res_touches) + len(sup_touches) - abs_dist, 2),
        )
        if rank > best_rank:
            best_rank = rank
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
    unique_reasons = [r for r in reasons if not (r in seen or seen.add(r))]
    if not unique_reasons:
        unique_reasons = [
            f"No qualifying Symmetrical Triangle found (requires descending resistance & ascending support "
            f"with R² >= {SYM_MIN_R2}, strong squeeze, and breakout or tight near-breakout coil)."
        ]
    return {"qualified": False, "setup": None, "reject_reasons": unique_reasons}
