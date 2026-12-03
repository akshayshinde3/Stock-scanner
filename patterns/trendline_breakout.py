"""
patterns/trendline_breakout.py — Weekly-Only Strong-Body Trendline Breakout Detector
======================================================================================
Strictly operates on the WEEKLY timeframe (excludes Daily):
  - Anchors downward-sloping trendlines strictly to STRONG CANDLE BODIES
    (max(open, close)), ignoring hollow pin-bar wicks and spinning tops
  - Enforces clean multi-month descending trendline structure (>= 14 weeks span,
    >= 8% decline, all intermediate candle bodies bounded below the trendline)
  - Detects:
      * 'Trendline Breakout': strong bullish green weekly candle closing above
        the descending strong-body trendline with volume confirmation
      * 'Trendline Retest': post-breakout pullback testing the broken trendline
        from above and bouncing with a green weekly candle
      * 'Near Trendline Breakout': coiling within 4.5% below the trendline trigger
"""

from typing import Optional, Dict, Any, List, Tuple
from patterns.config import (
    TL_MIN_WEEKLY_BARS,
    TL_MAX_LOOKBACK_WEEKS,
    TL_MIN_SPAN_WEEKS,
    TL_MIN_TOUCHES,
    TL_MIN_ANCHOR_GAP_WEEKS,
    TL_MIN_TOUCH_SPAN_RATIO,
    TL_PIVOT_WINDOW,
    TL_PIVOT_MIN_SEPARATION,
    TL_STRONG_BODY_MIN_RATIO,
    TL_STRONG_BODY_MAX_UPPER_WICK_RATIO,
    TL_SLOPE_NORM_MIN,
    TL_SLOPE_NORM_MAX,
    TL_MIN_DECLINE_PCT,
    TL_MIN_R2,
    TL_BREAKOUT_BUFFER,
    TL_BREAKOUT_MIN_BODY_RATIO,
    TL_BREAKOUT_VOL_MULT,
    TL_MAX_CHASE_PCT,
    TL_FORMING_BAND_PCT,
    TL_RETEST_LOOKBACK_MIN,
    TL_RETEST_LOOKBACK_MAX,
)
from patterns.geometry import (
    atr,
    confirmed_pivots,
    fit_line_through_pivots,
    touches_on_line,
    line_value,
    adjusted_bar_volume,
    passes_basic_liquidity,
)


def _extract_strong_body_high_pivots(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    body_highs: List[float],
    body_lows: List[float],
) -> Tuple[List[Tuple[int, float]], List[bool]]:
    """
    Identifies confirmed swing highs anchored strictly on candle bodies (max(O, C)),
    filtering for STRONG BODIES (ignoring upper wicks and weak pin/doji spikes).
    """
    n = len(closes)
    body_sizes = [abs(c - o) for o, c in zip(opens, closes)]
    ranges = [max(1e-9, h - l) for h, l in zip(highs, lows)]
    upper_wicks = [max(0.0, h - bh) for h, bh in zip(highs, body_highs)]

    sorted_bodies = sorted(body_sizes)
    median_body = sorted_bodies[len(sorted_bodies) // 2] if sorted_bodies else 0.0

    def is_strong(idx: int) -> bool:
        b = body_sizes[idx]
        rng = ranges[idx]
        uw = upper_wicks[idx]
        px = closes[idx]
        if (b / rng) < TL_STRONG_BODY_MIN_RATIO:
            return False
        if (uw / rng) > TL_STRONG_BODY_MAX_UPPER_WICK_RATIO:
            return False
        if b < max(0.35 * median_body, px * 0.004):
            return False
        return True

    strong_flags = [is_strong(i) for i in range(n)]

    sh_w2, _ = confirmed_pivots(
        body_highs, body_lows, window=TL_PIVOT_WINDOW, min_separation=TL_PIVOT_MIN_SEPARATION
    )
    sh_w4, _ = confirmed_pivots(
        body_highs, body_lows, window=4, min_separation=6
    )

    merged: Dict[int, float] = {}
    for idx, px in sh_w2 + sh_w4:
        if strong_flags[idx]:
            merged[idx] = px
        else:
            # If the peak bar itself is a tiny doji adjacent to a strong body within 0.6%,
            # anchor strictly to that adjacent strong body instead of discarding or using wicks
            for nb in (idx - 1, idx + 1):
                if 0 <= nb < n and strong_flags[nb] and body_highs[nb] >= px * 0.994:
                    merged[nb] = body_highs[nb]
                    break

    strong_sh = sorted(merged.items(), key=lambda x: x[0])
    # De-duplicate closely clustered shifts keeping higher strong body
    deduped: List[Tuple[int, float]] = []
    for idx, px in strong_sh:
        if deduped and (idx - deduped[-1][0]) < TL_PIVOT_MIN_SEPARATION:
            if px > deduped[-1][1]:
                deduped[-1] = (idx, px)
        else:
            deduped.append((idx, px))

    return deduped, strong_flags


def _select_independent_touches(
    raw_touches: List[Tuple[int, float]],
    slope: float,
    intercept: float,
    closes: List[float],
    min_gap: int,
) -> List[Tuple[int, float]]:
    """
    Filters touches along a descending trendline so every counted touch is an
    independent descending swing high (>= min_gap weeks apart with a >= 2.5% dip below).
    """
    if not raw_touches:
        return []
    distinct = [raw_touches[0]]
    for pt in raw_touches[1:]:
        prev_x, prev_y = distinct[-1]
        cur_x, cur_y = pt
        if (cur_x - prev_x) < min_gap:
            continue
        if cur_y >= prev_y * 0.996:
            continue
        mid_low = min(closes[prev_x + 1 : cur_x]) if (cur_x - prev_x) > 1 else closes[prev_x]
        mid_line = line_value(slope, intercept, (prev_x + cur_x) // 2)
        if mid_line > 0 and mid_low > (mid_line * 0.975):
            continue
        distinct.append(pt)
    return distinct


def detect_trendline_breakout(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "weekly",
    collect_diagnostics: bool = False,
) -> Any:
    """
    Detects Weekly-only downward-sloping Trendline Breakouts & Retests drawn strictly
    across strong candle bodies (max(open, close)), ignoring wicks.
    Returns None immediately for non-weekly timeframes.
    """
    tf_norm = timeframe.lower().strip()
    if tf_norm != "weekly":
        reason = "Trendline Breakout is strictly Weekly-only (Daily timeframe is excluded)."
        return (None, [reason]) if collect_diagnostics else None

    total = len(candles) if candles else 0
    if total < TL_MIN_WEEKLY_BARS:
        reason = f"Insufficient weekly history: {total} bars, requires at least {TL_MIN_WEEKLY_BARS}."
        return (None, [reason]) if collect_diagnostics else None

    eval_len = min(total, TL_MAX_LOOKBACK_WEEKS)
    eval_candles = candles[-eval_len:]
    n = len(eval_candles)

    dates = [str(c[0])[:10] for c in eval_candles]
    opens = [float(c[1]) for c in eval_candles]
    highs = [float(c[2]) for c in eval_candles]
    lows = [float(c[3]) for c in eval_candles]
    closes = [float(c[4]) for c in eval_candles]
    vols = [float(c[5]) for c in eval_candles]

    cmp_price = closes[-1]
    liq_ok, liq_err = passes_basic_liquidity(candles, timeframe="weekly")
    if not liq_ok:
        return (None, [liq_err or "Failed weekly liquidity filter."]) if collect_diagnostics else None

    body_highs = [max(o, c) for o, c in zip(opens, closes)]
    body_lows = [min(o, c) for o, c in zip(opens, closes)]
    body_sizes = [abs(c - o) for o, c in zip(opens, closes)]
    ranges = [max(1e-9, h - l) for h, l in zip(highs, lows)]

    cur_atr = atr(eval_candles, period=14)
    strong_sh, strong_flags = _extract_strong_body_high_pivots(
        opens, highs, lows, closes, body_highs, body_lows
    )

    if len(strong_sh) < TL_MIN_TOUCHES:
        reason = (
            f"Found only {len(strong_sh)} strong-body weekly swing high(s); "
            f"minimum {TL_MIN_TOUCHES}–4 descending strong-body touches are required (wicks excluded)."
        )
        return (None, [reason]) if collect_diagnostics else None

    diag_reasons: List[str] = []
    best_setup = None
    best_score = (-1, -1, -1, -1, -999.0)

    for i in range(len(strong_sh) - 1):
        xi, yi = strong_sh[i]
        # Reject mid-crash lower bounce trendlines starting far below prior macro highs
        pre_26_high = max(highs[max(0, xi - 26) : xi + 1])
        if pre_26_high > 0 and yi < (0.85 * pre_26_high):
            continue

        for j in range(i + 1, len(strong_sh)):
            xj, yj = strong_sh[j]
            if (xj - xi) < TL_MIN_ANCHOR_GAP_WEEKS:
                continue
            if yi <= yj:
                continue

            # Ensure final index is sufficiently far from first strong-body peak
            if (n - 1 - xi) < TL_MIN_SPAN_WEEKS:
                continue

            s = (yj - yi) / float(xj - xi)
            b = yi - s * xi

            avg_px = sum(closes[xi:]) / max(1, n - xi)
            if avg_px <= 0:
                continue

            norm_s = s / avg_px
            if not (TL_SLOPE_NORM_MIN <= norm_s <= TL_SLOPE_NORM_MAX):
                continue

            anchor_tol = max(avg_px * 0.012, cur_atr * 0.50)
            body_tol = max(avg_px * 0.009, cur_atr * 0.40)
            wick_cap = max(avg_px * 0.060, cur_atr * 2.50)

            raw_touches = touches_on_line(strong_sh[i:], s, b, anchor_tol)
            if not raw_touches or raw_touches[0][0] != xi:
                continue

            anchor_touches = _select_independent_touches(raw_touches, s, b, closes, TL_MIN_ANCHOR_GAP_WEEKS)
            if len(anchor_touches) < TL_MIN_TOUCHES:
                continue

            rs, rb, rr2, _ = fit_line_through_pivots(anchor_touches)
            r_norm = rs / avg_px
            if rr2 < TL_MIN_R2 or not (TL_SLOPE_NORM_MIN <= r_norm <= TL_SLOPE_NORM_MAX):
                continue

            refit_raw = touches_on_line(strong_sh[i:], rs, rb, anchor_tol)
            refit_touches = _select_independent_touches(refit_raw, rs, rb, closes, TL_MIN_ANCHOR_GAP_WEEKS)
            if len(refit_touches) < TL_MIN_TOUCHES:
                continue

            tl_slope, tl_int, tl_r2 = rs, rb, rr2
            anchor_touches = refit_touches

            first_x = anchor_touches[0][0]
            first_y = body_highs[first_x]
            last_touch_x = anchor_touches[-1][0]
            if (last_touch_x - first_x) < (TL_MIN_ANCHOR_GAP_WEEKS * 2):
                continue

            # Candidate evaluation across (Breakout -> Retest -> Forming Watchlist)
            status = None
            is_confirmed = False
            breakout_idx = None
            breakout_date = None
            markers: List[Dict[str, Any]] = []
            tl_at_n = line_value(tl_slope, tl_int, n - 1)
            if tl_at_n <= 0:
                continue

            # Helper to verify clean body containment prior to bar_limit (wicks permitted up to wick_cap)
            def _bodies_contained_until(bar_limit: int) -> bool:
                for k in range(first_x, bar_limit):
                    tl_k = line_value(tl_slope, tl_int, k)
                    if tl_k <= 0:
                        return False
                    if body_highs[k] > (tl_k + body_tol):
                        return False
                    if highs[k] > (tl_k + wick_cap) and not strong_flags[k]:
                        return False
                return True

            # Helper: validate touches cover >= 45% of line span (no long floating empty tail)
            def _touches_well_distributed(end_x: int) -> bool:
                line_span = end_x - first_x
                touch_span = last_touch_x - first_x
                if line_span < TL_MIN_SPAN_WEEKS or touch_span < int(line_span * TL_MIN_TOUCH_SPAN_RATIO):
                    return False
                if (end_x - last_touch_x) > max(22, int(line_span * 0.42)):
                    return False
                return True

            # A. Confirmed Breakout (strong green weekly candle in last 1-3 weeks)
            for b_offset in (1, 2, 3):
                b_idx = n - b_offset
                if b_idx <= last_touch_x or not _touches_well_distributed(b_idx):
                    continue
                b_line = line_value(tl_slope, tl_int, b_idx)
                if b_line <= 0 or first_y <= 0:
                    continue
                if ((first_y - b_line) / first_y) < TL_MIN_DECLINE_PCT:
                    continue
                if not _bodies_contained_until(b_idx):
                    continue

                b_open = opens[b_idx]
                b_close = closes[b_idx]
                b_vol = vols[b_idx]
                b_body_ratio = body_sizes[b_idx] / ranges[b_idx]

                if highs[b_idx] <= lows[b_idx] or b_close <= b_open or b_body_ratio < TL_BREAKOUT_MIN_BODY_RATIO:
                    continue
                if b_close <= (b_line * (1.0 + TL_BREAKOUT_BUFFER)):
                    continue
                if b_open > (b_line * 1.03):
                    continue

                v_start = max(0, b_idx - 12)
                avg_12_vol = sum(vols[v_start:b_idx]) / max(1, b_idx - v_start)
                eff_b_vol = adjusted_bar_volume(b_vol, dates[b_idx], timeframe="weekly")
                if avg_12_vol > 0 and eff_b_vol < (TL_BREAKOUT_VOL_MULT * avg_12_vol):
                    diag_reasons.append("Weekly breakout lacked >= 1.15x volume confirmation.")
                    continue

                # Subsequent weeks must hold above broken trendline (no failed breakout) and not chase > 18%
                if any(closes[m] < line_value(tl_slope, tl_int, m) for m in range(b_idx, n)):
                    continue
                if b_offset >= 2 and cmp_price < opens[-1] and cmp_price < (b_open + b_close) / 2.0:
                    continue
                if cmp_price > (b_line * (1.0 + TL_MAX_CHASE_PCT)):
                    diag_reasons.append(f"Price ₹{cmp_price:.2f} already extended > 18% above trendline breakout.")
                    continue

                status = "Trendline Breakout"
                is_confirmed = True
                breakout_idx = b_idx
                breakout_date = dates[b_idx]
                markers = [{
                    "time": dates[b_idx],
                    "position": "belowBar",
                    "color": "#089981",
                    "shape": "arrowUp",
                    "text": "TL BO",
                    "size": 2,
                }]
                break

            # B. Bullish Trendline Retest (broke out 3-10 weeks ago, retested trendline & bounced green)
            if status is None and n > (TL_RETEST_LOOKBACK_MAX + 5):
                for r_off in range(TL_RETEST_LOOKBACK_MIN, TL_RETEST_LOOKBACK_MAX + 1):
                    p_idx = n - 1 - r_off
                    if p_idx <= last_touch_x or not _touches_well_distributed(p_idx):
                        continue
                    p_line = line_value(tl_slope, tl_int, p_idx)
                    if p_line <= 0 or ((first_y - p_line) / first_y) < TL_MIN_DECLINE_PCT:
                        continue
                    if not _bodies_contained_until(p_idx):
                        continue

                    p_close = closes[p_idx]
                    p_open = opens[p_idx]
                    p_body_ratio = body_sizes[p_idx] / ranges[p_idx]
                    if p_close <= p_open or p_body_ratio < TL_BREAKOUT_MIN_BODY_RATIO:
                        continue
                    if p_close <= (p_line * (1.0 + TL_BREAKOUT_BUFFER)) or p_open > (p_line * 1.03):
                        continue

                    v_start = max(0, p_idx - 12)
                    avg_12_vol = sum(vols[v_start:p_idx]) / max(1, p_idx - v_start)
                    eff_p_vol = adjusted_bar_volume(vols[p_idx], dates[p_idx], timeframe="weekly")
                    if avg_12_vol > 0 and eff_p_vol < (TL_BREAKOUT_VOL_MULT * avg_12_vol):
                        continue

                    # Post-breakout bars hold above trendline & recently kissed near broken trendline
                    retest_band = max(avg_px * 0.025, cur_atr * 0.85)
                    retested = any(
                        lows[m] <= (line_value(tl_slope, tl_int, m) + retest_band)
                        for m in range(p_idx + 1, n)
                    )
                    held_all = all(
                        closes[m] >= (line_value(tl_slope, tl_int, m) * 0.992)
                        for m in range(p_idx + 1, n)
                    )
                    cur_green = cmp_price > opens[-1] and cmp_price >= tl_at_n
                    if retested and held_all and cur_green and cmp_price <= (p_line * (1.0 + TL_MAX_CHASE_PCT)):
                        status = "Trendline Retest"
                        is_confirmed = True
                        breakout_idx = p_idx
                        breakout_date = dates[p_idx]
                        markers = [{
                            "time": dates[p_idx],
                            "position": "belowBar",
                            "color": "#089981",
                            "shape": "arrowUp",
                            "text": "TL BO",
                            "size": 1,
                        }, {
                            "time": dates[-1],
                            "position": "belowBar",
                            "color": "#2962ff",
                            "shape": "arrowUp",
                            "text": "RETEST",
                            "size": 2,
                        }]
                        break

            # C. Near Trendline Breakout (Forming Watchlist - reject failed breakouts)
            if status is None and (n - 1) > last_touch_x and _touches_well_distributed(n - 1):
                if (
                    ((first_y - tl_at_n) / first_y) >= TL_MIN_DECLINE_PCT
                    and _bodies_contained_until(n)
                    and not any(closes[k] > line_value(tl_slope, tl_int, k) * (1.0 + TL_BREAKOUT_BUFFER) for k in range(first_x, n))
                ):
                    approaching_rally = cmp_price >= (min(lows[max(first_x, n - 8) : n]) * 1.04)
                    failed_intraday_tl = (highs[-1] > tl_at_n * 1.006 and cmp_price < opens[-1])
                    if approaching_rally and not failed_intraday_tl and (tl_at_n * (1.0 - TL_FORMING_BAND_PCT)) <= cmp_price < tl_at_n:
                        status = "Near Trendline"
                        is_confirmed = False
                        breakout_idx = n - 1

            if status is None:
                continue

            span_weeks = (n - 1) - first_x
            anchor_end_line = line_value(tl_slope, tl_int, breakout_idx if breakout_idx is not None else n - 1)
            decline_pct = round(((first_y - anchor_end_line) / first_y) * 100.0, 2)
            dist_pct = round(((cmp_price - tl_at_n) / tl_at_n) * 100.0, 2)

            v_ref_idx = breakout_idx if (is_confirmed and breakout_idx is not None) else (n - 1)
            v_s = max(0, v_ref_idx - 12)
            avg_ref_vol = sum(vols[v_s:v_ref_idx]) / max(1, v_ref_idx - v_s)
            eff_ref_vol = adjusted_bar_volume(vols[v_ref_idx], dates[v_ref_idx], timeframe="weekly")
            vol_ratio = round(eff_ref_vol / max(1.0, avg_ref_vol), 2)

            conf = 72
            if len(anchor_touches) >= 4:
                conf += 12
            elif len(anchor_touches) >= 3:
                conf += 7
            if span_weeks >= 30:
                conf += 6
            if tl_r2 >= 0.80:
                conf += 4
            if is_confirmed and vol_ratio >= 1.4:
                conf += 5
            conf = min(98, conf)

            upper_line_points = [
                {"time": dates[first_x], "value": round(line_value(tl_slope, tl_int, first_x), 2)},
                {"time": dates[-1], "value": round(tl_at_n, 2)},
            ]

            touch_points = [
                {"time": dates[idx], "price": round(body_highs[idx], 2), "index": idx}
                for idx, _ in anchor_touches
            ]

            setup = {
                "symbol": symbol,
                "company": company,
                "pattern": "Trendline Breakout",
                "status": status,
                "is_confirmed": is_confirmed,
                "timeframe": "Weekly",
                "cmp": round(cmp_price, 2),
                "tl_level": round(tl_at_n, 2),
                "resistance_level": round(tl_at_n, 2),
                "first_peak_price": round(first_y, 2),
                "first_peak_date": dates[first_x],
                "decline_pct": decline_pct,
                "distance_pct": dist_pct,
                "abs_distance": abs(dist_pct),
                "touches": len(anchor_touches),
                "span_weeks": span_weeks,
                "pattern_bars": span_weeks,
                "vol_ratio": vol_ratio,
                "confidence": conf,
                "atr": round(cur_atr, 2),
                "breakout_date": breakout_date,
                "pattern_start_date": dates[first_x],
                "pattern_end_date": dates[-1],
                "sparkline": [round(c, 2) for c in closes[-12:]],
                "upper_touches": touch_points,
                "upper_line_points": upper_line_points,
                "lower_line_points": [],
                "markers": markers,
                "reject_reasons": [],
            }

            score = (
                1 if is_confirmed else 0,
                1 if len(anchor_touches) >= 4 else 0,
                len(anchor_touches),
                min(span_weeks, 120),
                float(conf) - abs(dist_pct),
            )
            if score > best_score:
                best_score = score
                best_setup = setup

    if best_setup is None and collect_diagnostics:
        if not diag_reasons:
            diag_reasons.append(
                f"No qualifying Weekly strong-body descending Trendline Breakout found "
                f"(requires >= {TL_MIN_TOUCHES}–4 descending strong-body weekly touches spanning >= {TL_MIN_SPAN_WEEKS}W "
                f"with >= {TL_MIN_DECLINE_PCT * 100:.0f}% decline and body-contained ceiling)."
            )
        return None, diag_reasons

    return (best_setup, []) if collect_diagnostics else best_setup


def get_trendline_breakout_debug(
    symbol: str, company: str, candles: list, timeframe: str = "weekly"
) -> Dict[str, Any]:
    """Diagnostics helper for /api/debug/<symbol>?strategy=trendline_breakout&timeframe=weekly."""
    setup, reasons = detect_trendline_breakout(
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
    return {"qualified": False, "setup": None, "reject_reasons": unique_reasons}
