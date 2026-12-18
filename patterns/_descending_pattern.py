"""
patterns/_descending_pattern.py — Shared StockEdge Descending Boundary Detector
=============================================================================
Unified high-precision geometry & signal engine powering:
  - Falling Wedge (`kind="falling_wedge"`, StockEdge mint-green converging wedge)
  - Downward Channel (`kind="downward_channel"`, StockEdge purple parallel channel)

Both patterns track downward-sloping outer upper & lower boundaries with
common-start / common-end `triangle_overlay` coordinates, strict liquidity and
breakout quality gates, and exact bullish upward breakout/retest/near-breakout
signals.
"""

from typing import Optional, Dict, Any, List, Tuple
from patterns.config import (
    DEFAULT_PIVOT_WINDOW,
    MAX_BREAKOUT_GAP_OPEN_PCT,
    BREAKOUT_MIN_BODY_RATIO,
    BREAKOUT_MIN_CLOSE_POS,
)
from patterns.geometry import (
    atr,
    merge_multiscale_pivots,
    select_boundary_pivots,
    line_value,
    compute_tolerance,
    adjusted_bar_volume,
    robust_avg_volume,
    passes_basic_liquidity,
    nearest_overhead_supply,
)


def _wedge_contraction_ok(
    window_highs: List[float],
    window_lows: List[float],
    coil_start: int,
    coil_end: int,
    max_ratio: float,
) -> bool:
    """Checks range contraction strictly over pre-breakout bars [coil_start : coil_end)."""
    s = max(0, coil_start)
    e = min(len(window_highs), coil_end)
    coil_len = e - s
    if coil_len < 9:
        return True
    half_len = max(3, coil_len // 2)
    third_len = coil_len // 3
    if third_len < 3:
        return True
    avg_r_first = sum(window_highs[i] - window_lows[i] for i in range(s, s + half_len)) / half_len
    avg_r_last = sum(window_highs[i] - window_lows[i] for i in range(e - third_len, e)) / third_len
    if avg_r_first <= 0:
        return False
    return (avg_r_last / avg_r_first) <= max_ratio


def _has_orderly_prior_context(
    candles: list,
    global_start: int,
    start_close: float,
    pat_len: int,
    is_weekly: bool,
    pattern_min_low: float,
) -> bool:
    """
    Allows both uptrend pullbacks (POWERINDIA, NETWEB, BLS) and orderly bottoming
    bases (EMAMILTD, CENTRALBK, BALKRISIND) while rejecting catastrophic crashes.
    """
    if global_start < 6:
        return pat_len >= 26

    lookback = min(global_start, 24 if is_weekly else 80)
    pre_slice = candles[global_start - lookback : global_start]
    pre_high = max(float(c[2]) for c in pre_slice)

    if pattern_min_low > 0 and pre_high > (pattern_min_low * 1.80):
        return False
    if start_close > 0 and pre_high > (start_close * 1.62):
        return False
    return True


def _validate_descending_touches(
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
    allow_flat_lower: bool,
    max_pivot_idx: Optional[int] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Validates alternating outer-envelope touches and StockEdge polygon containment
    across [min(r_start, s_start) .. check_end).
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
        return False, "Upper resistance touches too tightly clustered across pattern width."
    if (s_touches[-1][0] - s_touches[0][0]) < min_line_span:
        return False, "Lower support touches too tightly clustered across pattern width."

    r_start, r_end = r_touches[0][0], r_touches[-1][0]
    s_start, s_end = s_touches[0][0], s_touches[-1][0]
    if r_end <= s_start or s_end <= r_start:
        return False, "Swing highs and lows do not overlap into a single structure."

    span_bars = max(1, check_end - min(r_start, s_start))
    max_start_lag = max(6, int(span_bars * 0.28))
    if abs(r_start - s_start) > max_start_lag:
        return False, "Upper and lower boundaries start too far apart for a cohesive structure."
    min_wall_span = max(6, int(span_bars * 0.40))
    if (r_end - r_start) < min_wall_span or (s_end - s_start) < min_wall_span:
        return False, "Trendline touches cover too little of pattern width."

    has_mid_s = any(r_start < sx < r_end for sx, _ in s_touches)
    has_mid_r = any(s_start < rx < s_end for rx, _ in r_touches)
    if not (has_mid_s or has_mid_r):
        return False, "Upper and lower swings do not alternate cleanly inside structure."

    if r_touches[-1][1] >= r_touches[0][1]:
        return False, "Upper resistance does not form descending lower highs."

    lower_diff = s_touches[-1][1] - s_touches[0][1]
    if not allow_flat_lower and lower_diff >= 0:
        return False, "Lower channel wall does not slope downward."
    if allow_flat_lower and lower_diff >= 0:
        return False, "Lower wedge support must slope downward (rejects horizontal descending triangles)."

    step_tol = tolerance * 0.90
    for idx_k in range(1, len(r_touches)):
        if r_touches[idx_k][1] > r_touches[idx_k - 1][1] + step_tol:
            return False, "Upper resistance contains a higher-high violation."
    for idx_k in range(1, len(s_touches)):
        limit_up = s_touches[idx_k - 1][1] + (step_tol * (1.0 if allow_flat_lower else 0.7))
        if s_touches[idx_k][1] > limit_up:
            return False, "Lower support contains an inconsistent higher-low step."

    # Envelope containment across the entire StockEdge polygon [polygon_start_x .. check_end)
    poly_start = min(r_start, s_start)
    close_tol = max(tolerance * 0.95, cur_atr * 0.40)
    wick_tol = max(tolerance * 2.25, cur_atr * 1.25)
    for k in range(poly_start, check_end):
        u_k = line_value(res_slope, res_intercept, k)
        l_k = line_value(sup_slope, sup_intercept, k)
        if window_closes[k] > (u_k + close_tol):
            return False, "Close violated upper descending line prior to breakout."
        if window_highs[k] > (u_k + wick_tol):
            return False, "Upper wick spiked far above upper boundary."
        if window_closes[k] < (l_k - close_tol):
            return False, "Close broke below lower support boundary inside structure."
        if window_lows[k] < (l_k - wick_tol):
            return False, "Lower wick pierced below lower boundary."

    bound_tol = tolerance * 1.60
    for idx, px in sh_eval:
        if idx >= poly_start and px > line_value(res_slope, res_intercept, idx) + bound_tol:
            return False, "Interior swing high exceeded upper trendline."
    for idx, px in sl_eval:
        if idx >= poly_start and px < line_value(sup_slope, sup_intercept, idx) - bound_tol:
            return False, "Interior swing low fell below lower trendline."

    min_amp = max(0.01, 0.55 * cur_atr)
    for idx, px in r_touches:
        if (px - line_value(sup_slope, sup_intercept, idx)) < min_amp:
            return False, "Vertical swing height too narrow relative to ATR noise."

    return True, None


def _shape_passes(
    res_slope: float,
    sup_slope: float,
    avg_price: float,
    width_ratio: float,
    cfg: Dict[str, Any],
) -> Tuple[bool, Optional[str]]:
    """Checks pattern-specific slope convergence (Falling Wedge) vs parallelism (Downward Channel)."""
    norm_res = res_slope / avg_price
    norm_sup = sup_slope / avg_price

    if not (cfg["res_slope_min"] <= norm_res <= cfg["res_slope_max"]):
        return False, f"Upper slope {norm_res * 100:+.3f}%/bar outside allowed descending range."
    if not (cfg["sup_slope_min"] <= norm_sup <= cfg["sup_slope_max"]):
        return False, f"Lower slope {norm_sup * 100:+.3f}%/bar outside allowed range."

    if cfg["kind"] == "falling_wedge":
        if (norm_sup - norm_res) < cfg["min_slope_conv_diff"]:
            return False, "Lines are too parallel for a converging Falling Wedge."
        if sup_slope < 0 and abs(res_slope) < (1.45 * abs(sup_slope)):
            return False, "Upper boundary is not sufficiently steeper than lower boundary."
        if not (cfg["min_width_ratio"] <= width_ratio <= cfg["max_width_ratio"]):
            return False, f"Width convergence ratio {width_ratio:.2f} outside [{cfg['min_width_ratio']}, {cfg['max_width_ratio']}]."
        return True, None

    # Downward parallel channel
    max_diff = max(cfg["max_slope_diff_abs"], 0.42 * max(abs(norm_res), abs(norm_sup)))
    if abs(norm_res - norm_sup) > max_diff:
        return False, "Upper and lower lines diverge from parallel channel geometry."
    if not (cfg["min_width_ratio"] <= width_ratio <= cfg["max_width_ratio"]):
        return False, f"Channel width ratio {width_ratio:.2f} outside parallel band [{cfg['min_width_ratio']}, {cfg['max_width_ratio']}]."
    return True, None


def detect_descending_pattern(
    symbol: str,
    company: str,
    candles: list,
    cfg: Dict[str, Any],
    timeframe: str = "daily",
    pivot_window: int = DEFAULT_PIVOT_WINDOW,
    collect_diagnostics: bool = False,
    skip_liquidity: bool = False,
) -> Any:
    """
    Shared parameterized detector for StockEdge Falling Wedge & Downward Channel setups.
    Returns setup dict (or `(setup, reject_reasons)` when `collect_diagnostics=True`).
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = (tf_norm == "weekly")
    min_bars = cfg["min_weekly_bars"] if is_weekly else cfg["min_daily_bars"]
    max_bars = cfg["max_weekly_bars"] if is_weekly else cfg["max_daily_bars"]

    total_candles = len(candles) if candles else 0
    diag_reasons: List[str] = []

    if total_candles < (min_bars + 5):
        reason = f"Insufficient history: {total_candles} bars, requires at least {min_bars + 5} bars."
        return (None, [reason]) if collect_diagnostics else None

    if not skip_liquidity:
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

    # Exclude deeply beaten stocks still > 35% below window peak
    recent_high = max(eval_highs[-min(len(eval_highs), max_bars):])
    if recent_high > 0 and (recent_high - cmp_price) / recent_high > 0.35:
        reason = f"Price is {((recent_high - cmp_price) / recent_high) * 100:.1f}% below peak (> 35%)."
        return (None, [reason]) if collect_diagnostics else None

    all_sh, all_sl = merge_multiscale_pivots(
        eval_highs, eval_lows, base_window=pivot_window, min_sep=3
    )
    if len(all_sh) < 2 or len(all_sl) < 2:
        reason = f"Not enough confirmed swing pivots ({len(all_sh)} highs, {len(all_sl)} lows; min 2 each)."
        return (None, [reason]) if collect_diagnostics else None

    last_idx = len(eval_candles) - 1
    candidate_starts = sorted({
        p_idx for p_idx, _ in (all_sh + all_sl)
        if (min_bars - 1) <= (last_idx - p_idx) < max_bars
    })
    if not candidate_starts:
        reason = f"No confirmed swing pivots within {min_bars}–{max_bars} bar window."
        return (None, [reason]) if collect_diagnostics else None

    best_setup = None
    best_rank = (-1, -1, -1.0)
    is_wedge = (cfg["kind"] == "falling_wedge")
    min_r2 = cfg["min_r2"]
    retest_min = cfg["retest_lookback_min"]
    retest_max = cfg["retest_lookback_max"]
    bo_buf = cfg["bo_buffer"]

    severe_downtrend = False
    if len(eval_closes) >= 60:
        sma50_now = sum(eval_closes[-50:]) / 50.0
        sma50_prev = sum(eval_closes[-60:-10]) / 50.0
        if sma50_now < (sma50_prev * 0.985) and cmp_price < (sma50_now * 0.97):
            severe_downtrend = True
    req_bo_vol_mult = max(cfg["bo_vol_mult"], 1.50) if severe_downtrend else cfg["bo_vol_mult"]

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
        if not _has_orderly_prior_context(
            candles, global_start, window_closes[0], pat_len, is_weekly, min(window_lows)
        ):
            if collect_diagnostics:
                diag_reasons.append("Prior context rejected: severe crash before structure.")
            continue

        sh_in_pat = [(idx - start_idx, px) for idx, px in all_sh if idx >= start_idx]
        sl_in_pat = [(idx - start_idx, px) for idx, px in all_sl if idx >= start_idx]
        if len(sh_in_pat) < 2 or len(sl_in_pat) < 2:
            continue

        avg_price = sum(window_closes) / pat_len
        if avg_price <= 0:
            continue
        min_line_span = max(6, int(pat_len * 0.25))

        # 1. Fit descending outer resistance (pre-filtered by slope bounds)
        r_min_s = cfg["res_slope_min"] * avg_price
        r_max_s = cfg["res_slope_max"] * avg_price
        res_sh = sh_in_pat
        res_slope, res_intercept, res_r2, _, res_touches = select_boundary_pivots(
            res_sh,
            window_closes,
            tolerance,
            line_type="upper",
            min_span=min_line_span,
            min_r2=min_r2,
            upper_close_limit_idx=max(0, pat_len - 3),
            min_slope=r_min_s,
            max_slope=r_max_s,
        )
        norm_res_slope = res_slope / avg_price

        # Prevent post-breakout tail swing highs from tilting pre-breakout resistance
        tail_cut = pat_len - retest_max - 1
        if pat_len >= (retest_max + 5):
            pre_sh = [p for p in sh_in_pat if p[0] < tail_cut]
            if len(pre_sh) >= 2:
                need_tail_fit = (
                    (not (cfg["res_slope_min"] <= norm_res_slope <= cfg["res_slope_max"]))
                    or (res_r2 < min_r2)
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
                        min_r2=min_r2,
                        upper_close_limit_idx=tail_cut,
                        min_slope=r_min_s,
                        max_slope=r_max_s,
                    )
                    p_norm = p_slope / avg_price
                    if len(p_touches) >= 2 and p_r2 >= min_r2 and (cfg["res_slope_min"] <= p_norm <= cfg["res_slope_max"]):
                        tail_has_bo = any(
                            window_closes[k] > (line_value(p_slope, p_int, k) * (1.0 + bo_buf))
                            for k in range(tail_cut, max(tail_cut, pat_len - retest_min + 1))
                        )
                        if tail_has_bo:
                            res_sh = pre_sh
                            res_slope, res_intercept, res_r2 = p_slope, p_int, p_r2
                            norm_res_slope = p_norm
                            res_touches = p_touches

        if res_r2 < min_r2 or len(res_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append("Upper descending resistance failed R² or minimum touch requirement.")
            continue

        # 2. Fit outer lower support (pre-filtered by slope bounds)
        sup_slope, sup_intercept, sup_r2, sup_valid, sup_touches = select_boundary_pivots(
            sl_in_pat,
            window_closes,
            tolerance,
            line_type="lower",
            min_span=min_line_span,
            min_r2=min_r2,
            min_slope=cfg["sup_slope_min"] * avg_price,
            max_slope=cfg["sup_slope_max"] * avg_price,
        )
        if sup_r2 < min_r2 or not sup_valid or len(sup_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append("Lower support failed R² or outer touch requirement.")
            continue

        # 3. Shared StockEdge left vertical edge & height checks
        polygon_start_x = min(res_touches[0][0], sup_touches[0][0])
        y_res_start = line_value(res_slope, res_intercept, polygon_start_x)
        y_sup_start = line_value(sup_slope, sup_intercept, polygon_start_x)
        base_height = y_res_start - y_sup_start
        if base_height <= 0:
            continue
        base_height_pct = base_height / avg_price
        if not (cfg["min_base_height_pct"] <= base_height_pct <= cfg["max_base_height_pct"]):
            if collect_diagnostics:
                diag_reasons.append(f"Pattern height {base_height_pct * 100:.1f}% outside configured range.")
            continue

        upper_now = line_value(res_slope, res_intercept, pat_len - 1)
        lower_now = line_value(sup_slope, sup_intercept, pat_len - 1)
        width_now = upper_now - lower_now
        if upper_now <= 0 or width_now <= 0:
            continue

        # Apex constraint for converging Falling Wedge
        x_apex = float("inf")
        if is_wedge:
            slope_diff = sup_slope - res_slope
            if slope_diff <= 1e-9:
                continue
            x_apex = (res_intercept - sup_intercept) / slope_diff
            if x_apex <= (polygon_start_x + 12):
                continue

        pattern_window = eval_candles[start_idx:]
        cur_close = window_closes[-1]
        cur_open = window_opens[-1]
        cur_low = window_lows[-1]
        cur_high = window_highs[-1]
        cur_vol = window_volumes[-1]
        v_20 = robust_avg_volume(window_volumes, end_idx=pat_len - 1, lookback=20) or 1.0

        # Reject breakdown below lower boundary
        if cur_close < lower_now and cur_close < upper_now:
            if collect_diagnostics:
                diag_reasons.append(f"Invalidated: Close ₹{cur_close:.2f} below lower wall ₹{lower_now:.2f}.")
            continue

        status = None
        development_stage = None
        entry_type = None
        breakout_date = None
        breakout_bar_idx = None
        draw_end_x = pat_len - 1
        bo_vol_ratio = round(adjusted_bar_volume(cur_vol, pattern_window[-1][0], timeframe=tf_norm) / max(1.0, v_20), 2)
        close_viol_tol = max(cur_atr * 0.30, avg_price * 0.003)

        # A. Confirmed Breakout (last 1–2 completed bars, strictly holding upper wall + >= 1.30x volume)
        for b_offset in (1, 2):
            b_idx = pat_len - b_offset
            if b_idx < 5 or b_idx <= (polygon_start_x + 3) or b_idx >= x_apex:
                continue
            b_upper = line_value(res_slope, res_intercept, b_idx)
            b_lower = line_value(sup_slope, sup_intercept, b_idx)
            width_at_b = b_upper - b_lower
            if b_upper <= 0 or width_at_b <= 0:
                continue

            width_ratio_b = width_at_b / base_height
            shape_ok, _ = _shape_passes(res_slope, sup_slope, avg_price, width_ratio_b, cfg)
            if not shape_ok:
                continue
            if is_wedge and not _wedge_contraction_ok(window_highs, window_lows, polygon_start_x, b_idx, cfg["range_contraction_max"]):
                continue

            b_open = window_opens[b_idx]
            b_high = window_highs[b_idx]
            b_low = window_lows[b_idx]
            b_close = window_closes[b_idx]
            b_span = b_high - b_low
            b_v20 = robust_avg_volume(window_volumes, end_idx=b_idx, lookback=20)
            eff_b_vol = adjusted_bar_volume(window_volumes[b_idx], pattern_window[b_idx][0], timeframe=tf_norm)

            if (
                b_span <= 0
                or b_close <= b_open
                or ((b_close - b_open) / b_span) < BREAKOUT_MIN_BODY_RATIO
                or ((b_close - b_low) / b_span) < BREAKOUT_MIN_CLOSE_POS
                or b_close <= (b_upper * (1.0 + bo_buf))
                or b_open > (b_upper * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
            ):
                continue

            if eff_b_vol < (req_bo_vol_mult * b_v20):
                if collect_diagnostics:
                    diag_reasons.append(f"Breakout lacked >= {req_bo_vol_mult:.2f}x volume confirmation.")
                continue

            if cur_close > (b_upper * (1.0 + cfg["max_chase_pct"])):
                if collect_diagnostics:
                    diag_reasons.append(f"Extended > {cfg['max_chase_pct'] * 100:.1f}% above breakout boundary.")
                continue

            if any(window_closes[m] < (line_value(res_slope, res_intercept, m) * 0.998) for m in range(b_idx, pat_len)) or cur_close < (upper_now * 0.998):
                continue
            if b_offset >= 2 and cur_close < cur_open and cur_close < ((b_open + b_close) / 2.0):
                continue

            touches_ok, _ = _validate_descending_touches(
                res_sh, sl_in_pat, res_touches, sup_touches,
                res_slope, res_intercept, sup_slope, sup_intercept,
                window_closes, window_highs, window_lows,
                pat_len, tolerance, cur_atr,
                allow_flat_lower=is_wedge, max_pivot_idx=b_idx,
            )
            if not touches_ok:
                continue
            if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(polygon_start_x, b_idx)):
                continue

            status = "Confirmed Breakout"
            development_stage = "Confirmed Bullish Breakout"
            entry_type = "Direct Breakout Entry"
            breakout_date = pattern_window[b_idx][0]
            breakout_bar_idx = b_idx
            draw_end_x = b_idx
            bo_vol_ratio = round(eff_b_vol / max(1.0, b_v20), 2)
            break

        # B. Bullish Breakout Retest / Follow-Through Entry (dynamic sloping wall test)
        if not status and pat_len >= (retest_max + 4):
            for r_offset in range(retest_min, min(pat_len - 4, retest_max) + 1):
                prior_idx = pat_len - 1 - r_offset
                if prior_idx < 5 or prior_idx <= (polygon_start_x + 3) or prior_idx >= x_apex:
                    continue
                p_upper = line_value(res_slope, res_intercept, prior_idx)
                p_lower = line_value(sup_slope, sup_intercept, prior_idx)
                width_at_p = p_upper - p_lower
                if p_upper <= 0 or width_at_p <= 0:
                    continue

                shape_ok, _ = _shape_passes(res_slope, sup_slope, avg_price, width_at_p / base_height, cfg)
                if not shape_ok:
                    continue
                if is_wedge and not _wedge_contraction_ok(window_highs, window_lows, polygon_start_x, prior_idx, cfg["range_contraction_max"]):
                    continue

                p_open = window_opens[prior_idx]
                p_high = window_highs[prior_idx]
                p_low = window_lows[prior_idx]
                p_close = window_closes[prior_idx]
                p_span = p_high - p_low
                p_v20 = robust_avg_volume(window_volumes, end_idx=prior_idx, lookback=20)
                eff_p_vol = adjusted_bar_volume(window_volumes[prior_idx], pattern_window[prior_idx][0], timeframe=tf_norm)

                if (
                    p_span <= 0
                    or p_close <= p_open
                    or ((p_close - p_open) / p_span) < 0.35
                    or p_close <= (p_upper * (1.0 + bo_buf))
                    or p_open > (p_upper * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
                ):
                    continue
                if eff_p_vol < (req_bo_vol_mult * p_v20):
                    continue
                if cur_close > (p_upper * (1.0 + cfg["max_chase_pct"])):
                    continue

                touches_ok, _ = _validate_descending_touches(
                    res_sh, sl_in_pat, res_touches, sup_touches,
                    res_slope, res_intercept, sup_slope, sup_intercept,
                    window_closes, window_highs, window_lows,
                    pat_len, tolerance, cur_atr,
                    allow_flat_lower=is_wedge, max_pivot_idx=prior_idx,
                )
                if not touches_ok:
                    continue
                if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(polygon_start_x, prior_idx)):
                    continue

                touched_res = any(
                    window_lows[m] <= (line_value(res_slope, res_intercept, m) + tolerance)
                    for m in range(prior_idx + 1, pat_len)
                )
                held_res = True
                for m in range(prior_idx + 1, pat_len):
                    u_m = line_value(res_slope, res_intercept, m)
                    l_m = line_value(sup_slope, sup_intercept, m)
                    max_retest_dip = max(tolerance * 1.5, u_m * 0.015)
                    if (
                        window_closes[m] < (u_m * 0.995)
                        or window_lows[m] < (u_m - max_retest_dip)
                        or window_lows[m] < (u_m - 0.50 * max(0.0, u_m - l_m))
                    ):
                        held_res = False
                        break
                cur_rng = max(1e-9, cur_high - cur_low)
                cur_lwick = min(cur_open, cur_close) - cur_low
                bullish_hold = (cur_close >= cur_open) or ((cur_lwick / cur_rng) >= 0.35)
                if bullish_hold and touched_res and held_res and cur_close >= (upper_now * 0.998):
                    status = "Retest Entry"
                    development_stage = "Bullish Breakout Retest"
                    entry_type = "Breakout Retest Entry"
                    breakout_date = pattern_window[prior_idx][0]
                    breakout_bar_idx = prior_idx
                    draw_end_x = prior_idx
                    bo_vol_ratio = round(eff_p_vol / max(1.0, p_v20), 2)
                    break

        # C. Near to Breakout (Forming — tight upper coil right under descending wall)
        if not status:
            if x_apex <= (pat_len - 2):
                if collect_diagnostics:
                    diag_reasons.append("Apex already passed before breakout.")
                continue
            width_ratio_now = width_now / base_height
            shape_ok_f, shape_err_f = _shape_passes(res_slope, sup_slope, avg_price, width_ratio_now, cfg)
            if not shape_ok_f:
                if collect_diagnostics and shape_err_f:
                    diag_reasons.append(shape_err_f)
                continue
            if is_wedge and not _wedge_contraction_ok(window_highs, window_lows, polygon_start_x, pat_len - 1, cfg["range_contraction_max"]):
                if collect_diagnostics:
                    diag_reasons.append("Range contraction failed inside falling wedge tip.")
                continue

            touches_ok_f, touch_err_f = _validate_descending_touches(
                res_sh, sl_in_pat, res_touches, sup_touches,
                res_slope, res_intercept, sup_slope, sup_intercept,
                window_closes, window_highs, window_lows,
                pat_len, tolerance, cur_atr,
                allow_flat_lower=is_wedge,
            )
            if not touches_ok_f:
                if collect_diagnostics and touch_err_f:
                    diag_reasons.append(touch_err_f)
                continue

            if any(window_closes[k] > line_value(res_slope, res_intercept, k) + close_viol_tol for k in range(polygon_start_x, pat_len)):
                if collect_diagnostics:
                    diag_reasons.append("Upper wall previously violated without holding breakout.")
                continue

            cur_rng = max(1e-9, cur_high - cur_low)
            failed_intraday = (cur_high > upper_now * 1.005 and cur_close < cur_open)
            heavy_red = (cur_close < cur_open and ((cur_open - cur_close) / max(1e-9, cur_open) >= 0.015 or (cur_close - cur_low) / cur_rng < 0.35))
            pos_in_box = (cur_close - lower_now) / max(1e-9, width_now)
            forming_floor = upper_now * (1.0 - cfg["forming_band_pct"])

            if (
                not failed_intraday
                and not heavy_red
                and pos_in_box >= cfg["min_pos_in_box"]
                and forming_floor <= cur_close <= (upper_now * (1.0 + bo_buf))
            ):
                status = "Forming"
                development_stage = "Near to Breakout"
                entry_type = "Near to Breakout (BO Zone)"
                breakout_bar_idx = pat_len - 1
                draw_end_x = pat_len - 1

        if not status:
            if collect_diagnostics:
                dist_below = ((upper_now - cur_close) / upper_now) * 100.0
                diag_reasons.append(
                    f"Price ₹{cur_close:.2f} is {dist_below:.1f}% below descending boundary ₹{upper_now:.2f} "
                    f"(requires <= {cfg['forming_band_pct'] * 100:.1f}% near breakout or confirmed volume breakout)."
                )
            continue

        pre_supply_highs = eval_highs[: start_idx + polygon_start_x]
        overhead = nearest_overhead_supply(pre_supply_highs, upper_now, excl_tail=1, min_gap_pct=0.020)
        overhead_gap_pct = round(((overhead - upper_now) / upper_now) * 100.0, 2) if (overhead and upper_now > 0) else None

        # Confidence Scoring
        conf_score = 72
        if len(res_touches) >= 3:
            conf_score += 8
            if res_r2 >= 0.70:
                conf_score += 3
        if len(sup_touches) >= 3:
            conf_score += 8
            if sup_r2 >= 0.70:
                conf_score += 3
        if is_wedge and (width_now / base_height) <= 0.50:
            conf_score += 3
        if (not is_wedge) and (0.78 <= (width_now / base_height) <= 1.10):
            conf_score += 3
        if status in ("Confirmed Breakout", "Retest Entry") and bo_vol_ratio >= 1.5:
            conf_score += 4
        if overhead is not None and overhead < (upper_now + 0.55 * base_height):
            conf_score -= 4
        if overhead_gap_pct is not None and overhead_gap_pct < 3.0:
            conf_score -= 3
        if severe_downtrend:
            conf_score -= 6
        conf_score = max(50, min(98, conf_score))

        # Keep Near-to-Breakout list limited to highest quality setups
        if status == "Forming" and conf_score < cfg["forming_min_conf"]:
            if collect_diagnostics:
                diag_reasons.append(f"Forming quality {conf_score}% below {cfg['forming_min_conf']}% selectivity threshold.")
            continue

        # Exact StockEdge common left-edge & right-edge shaded polygon geometry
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
            "kind": cfg["kind"],
            "label": cfg["pattern_name"],
            "fill_color": cfg["fill_color"],
            "stroke_color": cfg["stroke_color"],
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

        ref_res = line_value(res_slope, res_intercept, breakout_bar_idx) if status in ("Confirmed Breakout", "Retest Entry") else upper_now
        if ref_res <= 0:
            ref_res = upper_now
        dist_pct = round(((cur_close - ref_res) / ref_res) * 100.0, 2)
        abs_dist = abs(dist_pct)
        effective_bars = draw_end_x - polygon_start_x + 1

        setup = {
            "symbol": symbol,
            "company": company,
            "pattern": cfg["pattern_name"],
            "direction": "BULLISH_BUY_ONLY",
            "status": status,
            "development_stage": development_stage,
            "entry_type": entry_type,
            "cmp": round(cur_close, 2),
            "resistance_level": round(u_end_val, 2),
            "support_level": round(l_end_val, 2),
            "triangle_height": round(base_height, 2),
            "base_height": round(base_height, 2),
            "touches": len(res_touches) + len(sup_touches),
            "upper_touches_count": len(res_touches),
            "lower_touches_count": len(sup_touches),
            "vol_ratio": bo_vol_ratio,
            "confidence": conf_score,
            "timeframe": timeframe.capitalize(),
            "sparkline": [round(c, 2) for c in window_closes[-12:]],
            "abs_distance": abs_dist,
            "distance_pct": dist_pct,
            "breakout_date": breakout_date,
            "upper_touches": upper_touch_points,
            "lower_touches": lower_touch_points,
            "upper_line_points": upper_line_points,
            "lower_line_points": lower_line_points,
            "triangle_overlay": triangle_overlay,
            "pattern_start_date": start_time,
            "pattern_end_date": end_time,
            "pattern_bars": effective_bars,
            "overhead_resistance": round(overhead, 2) if overhead is not None else None,
            "overhead_gap_pct": overhead_gap_pct,
            "reject_reasons": [],
        }

        duration_bonus = min(effective_bars, 75) / 25.0
        rank = (
            1 if status in ("Confirmed Breakout", "Retest Entry") else 0,
            round(conf_score + duration_bonus, 2),
            len(res_touches) + len(sup_touches),
            round(-abs_dist, 2),
        )
        if rank > best_rank:
            best_rank = rank
            best_setup = setup

    if collect_diagnostics:
        return best_setup, (diag_reasons if not best_setup else [])
    return best_setup


def get_descending_pattern_debug(
    symbol: str,
    company: str,
    candles: list,
    cfg: Dict[str, Any],
    timeframe: str = "daily",
) -> Dict[str, Any]:
    """Shared diagnostics helper returning exact rejection reasons for Falling Wedge & Downward Channel."""
    setup, reasons = detect_descending_pattern(
        symbol, company, candles, cfg=cfg, timeframe=timeframe, collect_diagnostics=True
    )
    if setup:
        return {"qualified": True, "setup": setup, "reject_reasons": []}

    seen = set()
    unique_reasons = [r for r in reasons if not (r in seen or seen.add(r))]
    if not unique_reasons:
        unique_reasons = [
            f"No qualifying {cfg['pattern_name']} found matching StockEdge geometry and breakout quality gates."
        ]
    return {"qualified": False, "setup": None, "reject_reasons": unique_reasons}
