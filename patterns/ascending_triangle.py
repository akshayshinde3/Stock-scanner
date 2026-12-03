"""
patterns/ascending_triangle.py — StockEdge-Grade Ascending Triangle Detector
==========================================================================
Detects high-conviction, limited Ascending Triangle Breakouts, Retests, and
Near-to-Breakout coils across Daily (20–190 bars) & Weekly (12–95 bars):
  - Flat horizontal ceiling (swing-high outer boundary with >= 2–3 touches)
  - Rising ascending lower support across higher swing lows (R² >= 0.55)
  - Visibly compressed convergence (final width <= 60% of initial triangle height)
  - Limited, quality results only:
      * Breakout: strong green close above horizontal ceiling + >= 1.30x volume
      * Retest Entry: volume breakout pulling back cleanly to hold ceiling
      * Near to Breakout (Forming): tight coil within 2.2% below ceiling in upper 38%
  - Emits exact common-start / common-end `triangle_overlay` polygon metadata
    so the chart renders StockEdge's green shaded triangle wedge cleanly.
"""

from typing import Optional, Dict, Any, List, Tuple
from patterns.config import (
    DEFAULT_PIVOT_WINDOW,
    ASC_MIN_DAILY_BARS,
    ASC_MAX_DAILY_BARS,
    ASC_MIN_WEEKLY_BARS,
    ASC_MAX_WEEKLY_BARS,
    ASC_PRIOR_LOOKBACK_DAILY,
    ASC_PRIOR_RALLY_LOOKBACK_DAILY,
    ASC_PRIOR_RALLY_MIN_DAILY,
    ASC_PRIOR_RALLY_LOOKBACK_WEEKLY,
    ASC_PRIOR_RALLY_MIN_WEEKLY,
    ASC_RES_MAX_SLOPE_NORM,
    ASC_SUP_MIN_SLOPE_NORM,
    ASC_SUP_MIN_R2,
    ASC_MIN_PIVOT_SEPARATION,
    ASC_MIN_HEIGHT_PCT,
    ASC_MAX_END_HEIGHT_RATIO,
    ASC_APEX_MIN_BARS,
    ASC_APEX_MAX_BARS,
    ASC_BREAKOUT_PRICE_BUFFER,
    ASC_BREAKOUT_VOL_MULT,
    ASC_MAX_CHASE_PCT,
    ASC_RETEST_LOOKBACK_MIN,
    ASC_RETEST_LOOKBACK_MAX,
    ASC_FORMING_BAND_PCT,
    ASC_FORMING_MIN_CONFIDENCE,
    ASC_STOP_ATR_MULT,
    ASC_MIN_RR,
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
    min_sep: int,
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """Combines base and macro swing pivots so long 100–190 bar bases retain major peaks/troughs."""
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


def _has_bullish_prior_context(
    candles: list,
    global_start: int,
    start_close: float,
    pat_len: int,
    is_weekly: bool,
) -> bool:
    """Validates constructive trend or accumulation base context prior to the Ascending Triangle."""
    lookback_pre = min(
        global_start,
        ASC_PRIOR_RALLY_LOOKBACK_WEEKLY if is_weekly else ASC_PRIOR_RALLY_LOOKBACK_DAILY,
    )
    if global_start >= 15 and lookback_pre >= 5:
        pre_high_all = max(float(c[2]) for c in candles[global_start - lookback_pre : global_start])
        if start_close > 0 and pre_high_all > (start_close * 1.36):
            return False

    if pat_len >= 40:
        return True

    min_req_hist = 6 if is_weekly else 12
    if global_start < min_req_hist or lookback_pre < 5:
        return True if pat_len >= 28 else False

    pre_slice = candles[global_start - lookback_pre : global_start]
    min_pre = min(float(c[3]) for c in pre_slice)
    max_pre = max(float(c[2]) for c in pre_slice)
    if start_close > 0 and max_pre > (start_close * 1.25):
        return False

    min_rally = ASC_PRIOR_RALLY_MIN_WEEKLY if is_weekly else ASC_PRIOR_RALLY_MIN_DAILY
    if min_pre > 0 and ((start_close - min_pre) / min_pre) >= min_rally:
        return True

    base_len = 12 if is_weekly else (ASC_PRIOR_LOOKBACK_DAILY // 2)
    if global_start >= base_len:
        mid_pre = (max_pre + min_pre) / 2.0
        if start_close >= (mid_pre * 0.98):
            return True

    return False


def _validate_ascending_structure(
    sh_in_pat: List[Tuple[int, float]],
    sl_in_pat: List[Tuple[int, float]],
    res_touches: List[Tuple[int, float]],
    sup_touches: List[Tuple[int, float]],
    res_slope: float,
    res_level: float,
    sup_slope: float,
    sup_intercept: float,
    avg_price: float,
    pat_len: int,
    tolerance: float,
    cur_atr: float,
    window_closes: List[float],
    window_highs: List[float],
    window_lows: List[float],
    max_pivot_idx: Optional[int] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Validates crisp Ascending Triangle geometry:
      - Flat horizontal ceiling with >= 2 well-spaced touches
      - Rising lower support with >= 2 ascending swing lows (higher lows)
      - Alternating price swings enclosed inside the shaded triangle wedge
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
        return False, "Fewer than 2 confirmed touches on each boundary prior to breakout."

    min_line_span = max(6, int(pat_len * 0.25))
    if (r_touches[-1][0] - r_touches[0][0]) < min_line_span:
        return False, "Resistance touches too tightly clustered across pattern width."
    if (s_touches[-1][0] - s_touches[0][0]) < min_line_span:
        return False, "Support touches too tightly clustered across pattern width."

    r_start, r_end = r_touches[0][0], r_touches[-1][0]
    s_start, s_end = s_touches[0][0], s_touches[-1][0]
    if r_end <= s_start or s_end <= r_start:
        return False, "Swing highs and swing lows do not overlap into a coherent ascending triangle."

    has_mid_s = any(r_start < sx < r_end for sx, _ in s_touches)
    has_mid_r = any(s_start < rx < s_end for rx, _ in r_touches)
    if not (has_mid_s or has_mid_r):
        return False, "Swing highs and swing lows do not alternate cleanly inside the triangle."

    # Horizontal ceiling consistency
    res_touch_tol = max(tolerance * 1.45, res_level * 0.016)
    for _, px in r_touches:
        if abs(px - res_level) > res_touch_tol:
            return False, "Resistance touches deviate inconsistently from horizontal ceiling."

    res_spread = max(p[1] for p in r_touches) - min(p[1] for p in r_touches)
    if res_spread > max(2.2 * tolerance, 0.032 * res_level):
        return False, "Upper highs span too wide to qualify as horizontal resistance."

    # Distinguish horizontal resistance from diagonal Symmetrical Triangle or Rising Channel
    norm_res_abs = abs(res_slope / avg_price) if avg_price > 0 else 0.0
    if res_slope < 0 and norm_res_abs > (0.65 * ASC_RES_MAX_SLOPE_NORM) and (abs(res_slope) / max(1e-9, sup_slope)) > 0.55:
        return False, "Upper boundary slopes downward symmetrically rather than holding flat horizontal resistance."
    if res_slope > 0 and sup_slope <= (res_slope * 1.5):
        return False, "Boundaries move nearly parallel rather than converging toward horizontal resistance."

    # Progressively higher swing lows
    if s_touches[-1][1] <= s_touches[0][1]:
        return False, "Lower support touches do not establish progressively higher swing lows."

    step_tol = tolerance * 0.85
    for idx_k in range(1, len(s_touches)):
        if s_touches[idx_k][1] < s_touches[idx_k - 1][1] - step_tol:
            return False, "Higher-low sequence failed along lower rising support."

    # Envelope containment up to check_end so StockEdge polygon wraps cleanly around price bars
    bound_tol = max(tolerance * 1.35, avg_price * 0.012)
    wick_tol = max(tolerance * 2.1, avg_price * 0.018)
    start_x = min(r_start, s_start)
    for k in range(start_x, check_end):
        sup_k = line_value(sup_slope, sup_intercept, k)
        if window_closes[k] < (sup_k - tolerance * 0.9):
            return False, "Price closed below rising support trendline inside pattern."
        if window_lows[k] < (sup_k - wick_tol):
            return False, "Lower wick pierced below rising support envelope."
        if window_highs[k] > (res_level + wick_tol):
            return False, "Upper wick spiked above horizontal ceiling."

    for _, px in sh_eval:
        if px > res_level + bound_tol:
            return False, "Interior swing high breaks above horizontal resistance ceiling."
    for idx, px in sl_eval:
        if px < line_value(sup_slope, sup_intercept, idx) - bound_tol:
            return False, "Interior swing low breaks below rising support trendline."

    # Reject shallow micro-noise relative to ATR
    local_height = res_level - min(p[1] for p in s_touches)
    if local_height < max(0.01, 0.85 * cur_atr):
        return False, "Pattern vertical height too small relative to ATR noise."
    if (res_level - line_value(sup_slope, sup_intercept, s_touches[0][0])) < max(0.01, 0.50 * cur_atr):
        return False, "Swing amplitude too shallow relative to ATR noise."

    return True, None


def detect_ascending_triangle(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    pivot_window: int = DEFAULT_PIVOT_WINDOW,
    collect_diagnostics: bool = False,
) -> Any:
    """
    Detects high-conviction Ascending Triangle Breakouts, Retests, and tight
    Near-to-Breakout coils, outputting StockEdge-exact shaded polygon geometry.
    """
    tf_norm = timeframe.lower().strip()
    is_weekly = (tf_norm == "weekly")
    min_bars = ASC_MIN_WEEKLY_BARS if is_weekly else ASC_MIN_DAILY_BARS
    max_bars = ASC_MAX_WEEKLY_BARS if is_weekly else ASC_MAX_DAILY_BARS

    total_candles = len(candles) if candles else 0
    diag_reasons: List[str] = []

    if total_candles < (min_bars + 10):
        reason = f"Insufficient history: {total_candles} bars, requires at least {min_bars + 10} bars."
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

    # Pre-filter: only quality names near or breaking resistance & not in bear crash
    recent_high = max(eval_highs[-min(len(eval_highs), max_bars):])
    if recent_high > 0 and (recent_high - cmp_price) / recent_high > 0.14:
        reason = f"Price is {((recent_high - cmp_price) / recent_high) * 100:.1f}% below recent high (> 14% away from resistance)."
        return (None, [reason]) if collect_diagnostics else None

    if len(candles) >= 50:
        ma_c = eval_closes if len(eval_closes) >= 54 else [float(c[4]) for c in candles]
        ma44_now = sum(ma_c[-44:]) / 44.0
        ma44_prev = sum(ma_c[-54:-10]) / 44.0 if len(ma_c) >= 54 else ma44_now
        if ma44_now < (ma44_prev * 0.985) and cmp_price < ma44_now * 0.97:
            reason = "Prior context rejected: severe bear downtrend (falling 44 MA above price)."
            return (None, [reason]) if collect_diagnostics else None

    all_sh, all_sl = _merge_multiscale_pivots(
        eval_highs, eval_lows, base_window=pivot_window, min_sep=ASC_MIN_PIVOT_SEPARATION
    )
    if len(all_sh) < 2 or len(all_sl) < 2:
        reason = (
            f"Not enough confirmed swing pivots (found {len(all_sh)} highs, {len(all_sl)} lows; "
            f"minimum 2 each required)."
        )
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

        global_start = total_candles - eval_slice_len + start_idx
        start_close = eval_closes[start_idx]
        if not _has_bullish_prior_context(candles, global_start, start_close, pat_len, is_weekly):
            if collect_diagnostics:
                diag_reasons.append("Prior context rejected: severe bear downtrend or crash before pattern.")
            continue

        window_opens = eval_opens[start_idx:]
        window_highs = eval_highs[start_idx:]
        window_lows = eval_lows[start_idx:]
        window_closes = eval_closes[start_idx:]
        window_volumes = eval_volumes[start_idx:]

        sh_in_pat = [(idx - start_idx, px) for idx, px in all_sh if idx >= start_idx]
        sl_in_pat = [(idx - start_idx, px) for idx, px in all_sl if idx >= start_idx]
        if len(sh_in_pat) < 2 or len(sl_in_pat) < 2:
            continue

        avg_price = sum(window_closes) / pat_len
        if avg_price <= 0:
            continue
        min_line_span = max(6, int(pat_len * 0.25))

        # 1. Flat horizontal ceiling on swing highs (pre-filtered by horizontal slope)
        r_max_s = ASC_RES_MAX_SLOPE_NORM * avg_price
        res_sh = sh_in_pat
        res_slope, res_intercept, _, _, res_touches = select_boundary_pivots(
            res_sh,
            window_closes,
            tolerance,
            line_type="upper",
            min_span=min_line_span,
            min_r2=0.0,
            upper_close_limit_idx=max(0, pat_len - 3),
            min_slope=-r_max_s,
            max_slope=r_max_s,
        )
        norm_res_slope = res_slope / avg_price

        # Prevent breakout/post-breakout bars near tail from distorting the pre-breakout horizontal ceiling
        tail_cut = pat_len - ASC_RETEST_LOOKBACK_MAX - 1
        if pat_len >= (ASC_RETEST_LOOKBACK_MAX + 5):
            pre_sh = [p for p in sh_in_pat if p[0] < tail_cut]
            if len(pre_sh) >= 2:
                need_tail_fit = (
                    (abs(norm_res_slope) > ASC_RES_MAX_SLOPE_NORM)
                    or (len(res_touches) < 2)
                    or (len(sh_in_pat) >= 3 and sh_in_pat[-1][0] >= tail_cut)
                )
                if need_tail_fit:
                    p_slope, p_int, _, _, p_touches = select_boundary_pivots(
                        pre_sh,
                        window_closes,
                        tolerance,
                        line_type="upper",
                        min_span=min_line_span,
                        min_r2=0.0,
                        upper_close_limit_idx=tail_cut,
                        min_slope=-r_max_s,
                        max_slope=r_max_s,
                    )
                    if len(p_touches) >= 2 and abs(p_slope / avg_price) <= ASC_RES_MAX_SLOPE_NORM:
                        p_res = sum(p[1] for p in p_touches) / len(p_touches)
                        tail_has_bo = any(
                            window_closes[k] > (p_res * (1.0 + ASC_BREAKOUT_PRICE_BUFFER))
                            for k in range(tail_cut, max(tail_cut, pat_len - ASC_RETEST_LOOKBACK_MIN + 1))
                        )
                        if tail_has_bo:
                            res_sh = pre_sh
                            res_slope, res_intercept = p_slope, p_int
                            norm_res_slope = res_slope / avg_price
                            res_touches = p_touches

        if abs(norm_res_slope) > ASC_RES_MAX_SLOPE_NORM:
            if collect_diagnostics:
                diag_reasons.append(f"Resistance not horizontal (slope {norm_res_slope * 100:+.3f}%/bar).")
            continue

        if len(res_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append("Fewer than 2 horizontal ceiling touches.")
            continue

        # Anchor flat ceiling strictly to the average/outer touch cluster
        res_level = sum(p[1] for p in res_touches) / len(res_touches)
        if res_level <= 0:
            continue

        # 2. Rising ascending lower trendline
        sup_slope, sup_intercept, sup_r2, sup_valid, sup_touches = select_boundary_pivots(
            sl_in_pat,
            window_closes,
            tolerance,
            line_type="lower",
            min_span=min_line_span,
            min_r2=ASC_SUP_MIN_R2,
            min_slope=ASC_SUP_MIN_SLOPE_NORM * avg_price,
        )
        norm_sup_slope = sup_slope / avg_price
        if norm_sup_slope < ASC_SUP_MIN_SLOPE_NORM or sup_r2 < ASC_SUP_MIN_R2 or not sup_valid or len(sup_touches) < 2:
            if collect_diagnostics:
                diag_reasons.append("Lower support did not form a clean ascending higher-low trendline.")
            continue

        # 3. Triangle Height & Global Apex Position
        polygon_start_x = min(res_touches[0][0], sup_touches[0][0])
        lower_at_start = line_value(sup_slope, sup_intercept, polygon_start_x)
        triangle_height = res_level - min(p[1] for p in sl_in_pat)
        width_start = res_level - lower_at_start
        if triangle_height <= 0 or width_start <= 0 or (triangle_height / res_level) < ASC_MIN_HEIGHT_PCT:
            if collect_diagnostics:
                diag_reasons.append("Ascending triangle height below 3.5% minimum.")
            continue

        x_apex = (res_level - sup_intercept) / sup_slope
        if x_apex <= (polygon_start_x + 12):
            continue

        bars_to_apex = x_apex - (pat_len - 1)
        lower_now = line_value(sup_slope, sup_intercept, pat_len - 1)
        width_now = res_level - lower_now

        pattern_window = eval_candles[start_idx:]
        cur_close = window_closes[-1]
        cur_open = window_opens[-1]
        cur_low = window_lows[-1]
        cur_high = window_highs[-1]
        cur_vol = window_volumes[-1]
        v_20 = (sum(window_volumes[-21:-1]) / 20.0) if pat_len >= 21 else (sum(window_volumes[:-1] or window_volumes) / max(1, pat_len - 1))

        if cur_close < lower_now and cur_close < res_level:
            if collect_diagnostics:
                diag_reasons.append(f"Invalidated: Close ₹{cur_close:.2f} broke below rising support ₹{lower_now:.2f}.")
            continue

        status = None
        development_stage = None
        entry_type = None
        entry_price = None
        stop_loss = None
        breakout_date = None
        draw_end_x = pat_len - 1
        bo_vol_ratio = round(adjusted_bar_volume(cur_vol, pattern_window[-1][0], timeframe=tf_norm) / max(1.0, v_20), 2)

        # A. Confirmed Breakout (last 1–3 completed bars, strong green candle + >= 1.30x volume)
        for b_offset in (1, 2, 3):
            b_idx = pat_len - b_offset
            if b_idx < 5 or b_idx <= (polygon_start_x + 3) or b_idx >= x_apex:
                continue
            width_at_b = res_level - line_value(sup_slope, sup_intercept, b_idx)
            if width_at_b <= 0 or (width_at_b / width_start) > ASC_MAX_END_HEIGHT_RATIO:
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
                or b_close <= (res_level * (1.0 + ASC_BREAKOUT_PRICE_BUFFER))
                or b_open > (res_level * (1.0 + MAX_BREAKOUT_GAP_OPEN_PCT))
            ):
                continue

            if eff_b_vol < (ASC_BREAKOUT_VOL_MULT * b_v20):
                if collect_diagnostics:
                    diag_reasons.append("Breakout lacked >= 1.30x volume confirmation.")
                continue

            if cmp_price > (res_level * (1.0 + ASC_MAX_CHASE_PCT)):
                if collect_diagnostics:
                    diag_reasons.append("Price already extended > 6% above horizontal resistance.")
                continue

            # Subsequent bars must hold above broken resistance (reject failed breakouts)
            if any(window_closes[m] < (res_level * 0.992) for m in range(b_idx, pat_len)):
                continue
            if b_offset >= 2 and cur_close < cur_open and cur_close < ((b_open + b_close) / 2.0):
                continue

            pre_ok, _ = _validate_ascending_structure(
                res_sh, sl_in_pat, res_touches, sup_touches,
                res_slope, res_level, sup_slope, sup_intercept,
                avg_price, pat_len, tolerance, cur_atr,
                window_closes, window_highs, window_lows,
                max_pivot_idx=b_idx,
            )
            if not pre_ok:
                continue
            if any(c > (res_level + tolerance) for c in window_closes[polygon_start_x:b_idx]):
                continue

            status = "Confirmed Breakout"
            development_stage = "Confirmed Bullish Breakout"
            entry_type = "Direct Breakout Entry"
            entry_price = round(cur_close, 2)
            stop_loss = round(min(sl_in_pat[-1][1], b_low) - (ASC_STOP_ATR_MULT * cur_atr), 2)
            breakout_date = pattern_window[b_idx][0]
            draw_end_x = b_idx
            bo_vol_ratio = round(eff_b_vol / max(1.0, b_v20), 2)
            break

        # B. Bullish Breakout Retest Entry (e.g. NUVOCO-style breakout & pullback test of horizontal ceiling)
        if not status and pat_len >= (ASC_RETEST_LOOKBACK_MAX + 4):
            for r_offset in range(ASC_RETEST_LOOKBACK_MIN, min(pat_len - 4, ASC_RETEST_LOOKBACK_MAX) + 1):
                prior_idx = pat_len - 1 - r_offset
                if prior_idx < 5 or prior_idx <= (polygon_start_x + 3) or prior_idx >= x_apex:
                    continue
                width_at_p = res_level - line_value(sup_slope, sup_intercept, prior_idx)
                if width_at_p <= 0 or (width_at_p / width_start) > ASC_MAX_END_HEIGHT_RATIO:
                    continue
                p_open = window_opens[prior_idx]
                p_high = window_highs[prior_idx]
                p_low = window_lows[prior_idx]
                p_close = window_closes[prior_idx]
                p_span = p_high - p_low
                p_start = max(0, prior_idx - 20)
                p_v20 = sum(window_volumes[p_start:prior_idx]) / max(1, prior_idx - p_start)
                eff_p_vol = adjusted_bar_volume(window_volumes[prior_idx], pattern_window[prior_idx][0], timeframe=tf_norm)

                if p_span <= 0 or p_close <= p_open or p_close <= (res_level * (1.0 + ASC_BREAKOUT_PRICE_BUFFER)):
                    continue
                if eff_p_vol < (ASC_BREAKOUT_VOL_MULT * p_v20):
                    continue
                if any(c > (res_level + tolerance) for c in window_closes[polygon_start_x:prior_idx]):
                    continue

                pre_ok, _ = _validate_ascending_structure(
                    res_sh, sl_in_pat, res_touches, sup_touches,
                    res_slope, res_level, sup_slope, sup_intercept,
                    avg_price, pat_len, tolerance, cur_atr,
                    window_closes, window_highs, window_lows,
                    max_pivot_idx=prior_idx,
                )
                if not pre_ok:
                    continue

                retest_low = min(window_lows[prior_idx + 1 :])
                touched_res = retest_low <= (res_level + tolerance)
                held_support = (min(window_closes[prior_idx + 1 :]) >= max(res_level * 0.985, min(res_level * 0.99, lower_now)))
                in_retest_band = (res_level * 0.985) <= cur_close <= (res_level * (1.0 + ASC_MAX_CHASE_PCT))
                cur_rng = max(1e-9, cur_high - cur_low)
                bullish_hold = (cur_close >= cur_open) or ((min(cur_open, cur_close) - cur_low) / cur_rng >= 0.35)
                if touched_res and held_support and in_retest_band and bullish_hold:
                    status = "Retest Entry"
                    development_stage = "Bullish Breakout Retest"
                    entry_type = "Retest Entry"
                    entry_price = round(cur_close, 2)
                    stop_loss = round(min(retest_low, lower_now) - (ASC_STOP_ATR_MULT * cur_atr), 2)
                    breakout_date = pattern_window[prior_idx][0]
                    draw_end_x = prior_idx
                    bo_vol_ratio = round(eff_p_vol / max(1.0, p_v20), 2)
                    break

        # C. Near to Breakout (Forming — tight upper-third coiling near flat ceiling)
        if not status:
            if not (ASC_APEX_MIN_BARS <= bars_to_apex <= ASC_APEX_MAX_BARS) or width_now <= 0:
                if collect_diagnostics:
                    diag_reasons.append(f"Apex distance {bars_to_apex:.1f} bars outside forming window.")
                continue
            struct_ok_f, struct_err_f = _validate_ascending_structure(
                res_sh, sl_in_pat, res_touches, sup_touches,
                res_slope, res_level, sup_slope, sup_intercept,
                avg_price, pat_len, tolerance, cur_atr,
                window_closes, window_highs, window_lows,
            )
            if not struct_ok_f:
                if collect_diagnostics and struct_err_f:
                    diag_reasons.append(struct_err_f)
                continue
            if any(c > (res_level + tolerance) for c in window_closes[polygon_start_x:]):
                if collect_diagnostics:
                    diag_reasons.append("Ceiling previously violated without holding breakout.")
                continue

            cur_rng = max(1e-9, cur_high - cur_low)
            failed_intraday = (cur_high > res_level * 1.005 and cur_close < cur_open)
            heavy_red = (cur_close < cur_open and ((cur_open - cur_close) / max(1e-9, cur_open) >= 0.015 or (cur_close - cur_low) / cur_rng < 0.35))
            pos_in_wedge = (cur_close - lower_now) / max(1e-9, width_now)
            tight_squeeze = (width_now / width_start) <= 0.55

            if (
                not failed_intraday
                and not heavy_red
                and tight_squeeze
                and pos_in_wedge >= 0.62
                and (res_level * (1.0 - ASC_FORMING_BAND_PCT)) <= cur_close < (res_level * (1.0 + ASC_BREAKOUT_PRICE_BUFFER))
            ):
                status = "Forming"
                development_stage = "Near to Breakout"
                entry_type = "Near to Breakout (BO Zone)"
                entry_price = round(res_level * 1.002, 2)
                stop_loss = round(sl_in_pat[-1][1] - (ASC_STOP_ATR_MULT * cur_atr), 2)
                draw_end_x = pat_len - 1

        if not status:
            if collect_diagnostics:
                dist_from_res = ((res_level - cur_close) / res_level) * 100.0
                diag_reasons.append(
                    f"Price ₹{cur_close:.2f} is {dist_from_res:.1f}% below flat ceiling ₹{res_level:.2f} "
                    f"(requires <= {ASC_FORMING_BAND_PCT * 100:.1f}% tight squeeze or confirmed breakout)."
                )
            continue

        # Target & Risk:Reward
        target = round(entry_price + triangle_height, 2)
        risk = entry_price - stop_loss
        if risk <= 0:
            continue
        rr = round((target - entry_price) / risk, 2)
        if rr < ASC_MIN_RR:
            if collect_diagnostics:
                diag_reasons.append(f"R:R 1:{rr:.2f} below 1:{ASC_MIN_RR} threshold.")
            continue

        # Confidence Scoring
        conf_score = 72
        if len(res_touches) >= 3:
            conf_score += 8
        if len(sup_touches) >= 3:
            conf_score += 8
        if sup_r2 >= 0.75:
            conf_score += 6
        if (width_now / width_start) <= 0.45:
            conf_score += 3
        if status == "Confirmed Breakout" and bo_vol_ratio >= 1.5:
            conf_score += 4
        conf_score = min(98, conf_score)

        # Gate Forming list to strictly limited high-quality setups
        if status == "Forming" and conf_score < ASC_FORMING_MIN_CONFIDENCE:
            if collect_diagnostics:
                diag_reasons.append(f"Forming quality score {conf_score}% below {ASC_FORMING_MIN_CONFIDENCE}% selectivity threshold.")
            continue

        dates_in_pattern = [str(c[0])[:10] for c in pattern_window]
        start_time = dates_in_pattern[polygon_start_x]
        end_time = dates_in_pattern[draw_end_x]
        lower_start_val = round(line_value(sup_slope, sup_intercept, polygon_start_x), 2)
        lower_end_val = round(line_value(sup_slope, sup_intercept, draw_end_x), 2)
        res_round = round(res_level, 2)

        upper_line_points = [
            {"time": start_time, "value": res_round},
            {"time": end_time, "value": res_round},
        ]
        lower_line_points = [
            {"time": start_time, "value": lower_start_val},
            {"time": end_time, "value": lower_end_val},
        ]
        triangle_overlay = {
            "kind": "ascending",
            "fill_color": "rgba(8, 153, 129, 0.14)",
            "stroke_color": "#089981",
            "start_time": start_time,
            "end_time": end_time,
            "upper_start": res_round,
            "upper_end": res_round,
            "lower_start": lower_start_val,
            "lower_end": lower_end_val,
            "breakout_level": res_round,
        }

        upper_touch_points = [
            {"time": dates_in_pattern[idx], "price": round(price, 2), "index": idx}
            for idx, price in res_touches
        ]
        lower_touch_points = [
            {"time": dates_in_pattern[idx], "price": round(price, 2), "index": idx}
            for idx, price in sup_touches
        ]

        abs_dist = abs(round(((cur_close - res_level) / res_level) * 100.0, 2))
        effective_bars = draw_end_x - polygon_start_x + 1

        setup = {
            "symbol": symbol,
            "company": company,
            "pattern": "Ascending Triangle",
            "direction": "BULLISH_BUY_ONLY",
            "status": status,
            "development_stage": development_stage,
            "entry_type": entry_type,
            "cmp": round(cur_close, 2),
            "resistance_level": res_round,
            "support_level": round(lower_end_val, 2),
            "triangle_height": round(triangle_height, 2),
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
            "apex_bars_away": round(bars_to_apex, 1),
            "timeframe": timeframe.capitalize(),
            "sparkline": [round(c, 2) for c in window_closes[-12:]],
            "abs_distance": abs_dist,
            "distance_pct": round(((cur_close - res_level) / res_level) * 100.0, 2),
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


def get_ascending_triangle_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Helper for debug endpoint /api/debug/<symbol>?strategy=ascending."""
    setup, reasons = detect_ascending_triangle(
        symbol, company, candles, timeframe=timeframe, collect_diagnostics=True
    )
    if setup:
        return {"qualified": True, "setup": setup, "reject_reasons": []}

    seen = set()
    unique_reasons = [r for r in reasons if not (r in seen or seen.add(r))]
    if not unique_reasons:
        unique_reasons = [
            f"No qualifying Ascending Triangle found (requires horizontal ceiling, ascending higher-low support "
            f"with R² >= {ASC_SUP_MIN_R2}, strong squeeze, and breakout or tight near-breakout coil)."
        ]
    return {"qualified": False, "setup": None, "reject_reasons": unique_reasons}
