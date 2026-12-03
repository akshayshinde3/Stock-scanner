"""
patterns/liquidity.py — Video-Based Bullish Liquidity Trading Strategy Engine
===========================================================================
Implements the institutional bullish liquidity framework ("The ONLY Liquidity
Trading Guide You'll EVER Need!") adapted cleanly for liquid Indian NSE stocks:

  A. Liquidity Identification:
     - Buy-Side Liquidity (BSL) & Sell-Side Liquidity (SSL)
     - Equal Highs (EQH) & Equal Lows (EQL)
     - Previous significant swing highs/lows & previous HTF highs/lows

  B. Liquidity Sweep / Liquidity Grab:
     - Price pierces an established SSL level (stops taken)
     - Rejects and reclaims back above the swept level (not a bearish breakdown)

  C. Trendline Liquidity:
     - Descending trendlines with >= 2-3 confirmed touches
     - Liquidity resting above trendline highs & boundary sweeps/reversals

  D. Fair Value Gap (FVG):
     - Bullish 3-candle FVG (Candle 1 High < Candle 3 Low)
     - Tracks upper/lower boundaries and Fresh / Partially Filled / Fully Filled status
     - Tracks FVG retracement and bullish reaction confirmation

  E. Internal Range Liquidity (IRL) & F. External Range Liquidity (ERL):
     - Maps established dealing range, internal consolidation highs/lows, and
       external range highs/lows for upside BSL targets

  G. Higher-Timeframe (HTF) & Lower-Timeframe (LTF) Confluence:
     - Weekly HTF context + Daily LTF execution (or Monthly HTF + Weekly LTF)
     - Strictly non-repainting, completed-candle evaluation (zero look-ahead)

Two-Stage Bullish Signal System:
  - STAGE 1: PRE-SETUP BUY (Watchlist)
      1. Liquidity Identified
      2. Approaching Liquidity
      3. Potential Liquidity Sweep
      4. Liquidity Swept – Awaiting Confirmation
      5. Bullish Setup Developing
  - STAGE 2: CONFIRMED BUY
      Requires all 9 price-action conditions including FVG reaction and R:R >= min_rr.
"""

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

from patterns.config import (
    LIQ_APPROACH_BAND_PCT,
    LIQ_CONSISTENT_VOL_WINDOW,
    LIQ_DISP_MIN_BODY_RATIO,
    LIQ_DISP_MIN_RANGE_ATR,
    LIQ_EQ_MAX_BAR_GAP,
    LIQ_EQ_MIN_BAR_GAP,
    LIQ_EQ_TOL_ATR_MULT,
    LIQ_EQ_TOL_PCT,
    LIQ_EXCLUDE_INCOMPLETE_BAR,
    LIQ_FVG_MAX_AGE_BARS,
    LIQ_FVG_MIN_GAP_ATR,
    LIQ_FVG_MIN_GAP_PCT,
    LIQ_HTF_PIVOT_WINDOW,
    LIQ_IDENTIFIED_BAND_PCT,
    LIQ_LEVEL_LOOKBACK_HTF,
    LIQ_LEVEL_LOOKBACK_LTF,
    LIQ_LTF_MAJOR_PIVOT_WINDOW,
    LIQ_LTF_PIVOT_WINDOW,
    LIQ_MAX_CHASE_PCT,
    LIQ_MAX_ZERO_RANGE_DAYS,
    LIQ_MIN_ACTIVE_VOL_DAYS,
    LIQ_MIN_AVG_TRADED_VALUE_20D,
    LIQ_MIN_CONSISTENT_VOL_DAYS,
    LIQ_MIN_1H_BARS,
    LIQ_MIN_4H_BARS,
    LIQ_MIN_DAILY_BARS,
    LIQ_MIN_PRICE,
    LIQ_MIN_RR,
    LIQ_MIN_WEEKLY_BARS,
    LIQ_PIVOT_MIN_SEPARATION,
    LIQ_PRESETUP_MIN_RR,
    LIQ_REACTION_LOOKBACK_BARS,
    LIQ_RECLAIM_MAX_BARS,
    LIQ_STOP_BUFFER_ATR_MULT,
    LIQ_STOP_BUFFER_PCT,
    LIQ_SWEEP_LOOKBACK_BARS,
    LIQ_SWEEP_MAX_DEPTH_ATR,
    LIQ_SWEEP_MAX_DEPTH_PCT,
    LIQ_SWEEP_MIN_PENETRATION_ATR,
    LIQ_SWEEP_MIN_PENETRATION_PCT,
    LIQ_TL_MIN_R2,
    LIQ_TL_MIN_SPAN_BARS,
    LIQ_TL_MIN_TOUCHES,
    LIQ_TL_NEAR_PCT,
    LIQ_TL_SLOPE_NORM_MAX,
    LIQ_TL_SLOPE_NORM_MIN,
    LIQ_VOL_CONSISTENCY_RATIO,
)
from patterns.geometry import (
    atr,
    compute_tolerance,
    confirmed_pivots,
    fit_line_through_pivots,
    line_value,
    resample_to_4h,
    resample_to_monthly,
    resample_to_weekly,
    touches_on_line,
)

PRESETUP_STATUSES = (
    "Liquidity Identified",
    "Approaching Liquidity",
    "Potential Liquidity Sweep",
    "Liquidity Swept – Awaiting Confirmation",
    "Bullish Setup Developing",
)


def _bar_key(val: Any) -> str:
    """Preserves full 'YYYY-MM-DD HH:MM' for intraday bars and 'YYYY-MM-DD' for daily/weekly."""
    s = str(val).strip()
    return s[:16] if len(s) >= 16 else s[:10]


def _normalize_liq_tf(timeframe: str) -> str:
    tl = timeframe.lower().strip()
    if tl in ("1h", "1hr", "60m", "hourly"):
        return "1h"
    if tl in ("4h", "4hr", "240m"):
        return "4h"
    return tl


def _format_tf_label(tf: str) -> str:
    tn = _normalize_liq_tf(tf)
    if tn == "1h":
        return "1H"
    if tn == "4h":
        return "4H"
    return tn.capitalize()


def _resample_intraday_to_daily(candles: list) -> list:
    """Aggregates chronological intraday candles into daily OHLCV bars for 4H->Daily HTF fallback."""
    if not candles:
        return []
    daily = []
    cur_d = ""
    d_o = d_h = d_l = d_c = 0.0
    d_v = 0
    for row in candles:
        d_str = str(row[0]).strip()[:10]
        o, h, l, c, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), int(row[5])
        if d_str != cur_d:
            if cur_d:
                daily.append([cur_d, round(d_o, 2), round(d_h, 2), round(d_l, 2), round(d_c, 2), d_v])
            cur_d = d_str
            d_o, d_h, d_l, d_c, d_v = o, h, l, c, v
        else:
            if h > d_h:
                d_h = h
            if l < d_l:
                d_l = l
            d_c = c
            d_v += v
    if cur_d:
        daily.append([cur_d, round(d_o, 2), round(d_h, 2), round(d_l, 2), round(d_c, 2), d_v])
    return daily


def _current_ist_dt() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)


def filter_completed_candles(
    candles: list,
    timeframe: str = "daily",
    exclude_incomplete_bar: bool = LIQ_EXCLUDE_INCOMPLETE_BAR,
) -> list:
    """
    Optionally drops the current active intraday bar before NSE close (15:30 IST)
    to prevent intra-bar repainting on live daily scans.
    """
    if not candles or not exclude_incomplete_bar or timeframe.lower() != "daily":
        return candles or []

    ist_now = _current_ist_dt()
    if ist_now.weekday() >= 5:
        return candles
    # NSE market hours: 09:15 to 15:30 IST
    in_session = (ist_now.hour > 9 or (ist_now.hour == 9 and ist_now.minute >= 15)) and (
        ist_now.hour < 15 or (ist_now.hour == 15 and ist_now.minute < 30)
    )
    if not in_session:
        return candles

    today_str = ist_now.date().isoformat()
    if str(candles[-1][0])[:10] == today_str and len(candles) > 1:
        return candles[:-1]
    return candles


def passes_liquidity_filter(
    candles: list,
    timeframe: str = "daily",
    min_price: float = LIQ_MIN_PRICE,
    min_avg_traded_value: float = LIQ_MIN_AVG_TRADED_VALUE_20D,
    min_bars: Optional[int] = None,
    daily_candles_for_filter: Optional[list] = None,
) -> Tuple[bool, Dict[str, Any], List[str]]:
    """
    Indian NSE Stock Universe & Liquidity Filter:
      - Minimum stock price (default ₹50)
      - 20-day average traded value >= ₹10 Cr
      - Consistent trading volume (exclude illiquid / frozen / penny stocks)
      - Exclude stocks with insufficient historical data
    """
    tf_norm = _normalize_liq_tf(timeframe)
    is_weekly = tf_norm == "weekly"
    if min_bars is not None:
        req_bars = min_bars
    elif tf_norm == "1h":
        req_bars = LIQ_MIN_1H_BARS
    elif tf_norm == "4h":
        req_bars = LIQ_MIN_4H_BARS
    elif is_weekly:
        req_bars = LIQ_MIN_WEEKLY_BARS
    else:
        req_bars = LIQ_MIN_DAILY_BARS

    if not candles or len(candles) < req_bars:
        avail = len(candles) if candles else 0
        return (
            False,
            {"bars": avail, "cmp": 0.0, "avg_traded_value_cr": 0.0},
            [f"Insufficient historical data: {avail} {_format_tf_label(tf_norm)} bars available, requires >= {req_bars}."],
        )

    # Prefer daily candles for accurate 20-day traded value & consistency checks
    ref_candles = daily_candles_for_filter if (daily_candles_for_filter and len(daily_candles_for_filter) >= 20) else candles
    using_daily_ref = (daily_candles_for_filter is not None and ref_candles is daily_candles_for_filter)
    ref_is_weekly = is_weekly and (not using_daily_ref)

    cmp_price = float(candles[-1][4])
    reasons: List[str] = []

    if cmp_price < min_price:
        reasons.append(f"Price ₹{cmp_price:.2f} below minimum ₹{min_price:.0f} liquidity threshold.")

    win = min(len(ref_candles), LIQ_CONSISTENT_VOL_WINDOW)
    recent = ref_candles[-win:]
    traded_values = [float(c[4]) * float(c[5]) for c in recent]
    volumes = [float(c[5]) for c in recent]
    ranges = [float(c[2]) - float(c[3]) for c in recent]

    raw_avg_tv = sum(traded_values) / win if win > 0 else 0.0
    # Convert non-daily bar traded value to daily equivalent if daily candles weren't provided
    if using_daily_ref or tf_norm == "daily":
        avg_daily_tv = raw_avg_tv
    elif ref_is_weekly:
        avg_daily_tv = raw_avg_tv / 5.0
    elif tf_norm == "1h":
        avg_daily_tv = raw_avg_tv * 7.0
    elif tf_norm == "4h":
        avg_daily_tv = raw_avg_tv * 2.0
    else:
        avg_daily_tv = raw_avg_tv
    avg_tv_cr = round(avg_daily_tv / 1e7, 2)

    if avg_daily_tv < min_avg_traded_value:
        req_cr = min_avg_traded_value / 1e7
        reasons.append(f"20D avg traded value ₹{avg_tv_cr:.2f} Cr below ₹{req_cr:.1f} Cr minimum.")

    avg_vol = sum(volumes) / win if win > 0 else 0.0
    active_days = sum(1 for v in volumes if v > 0)
    consistent_days = sum(1 for v in volumes if avg_vol > 0 and v >= (LIQ_VOL_CONSISTENCY_RATIO * avg_vol))
    zero_range_days = sum(1 for r in ranges if r <= 0)

    req_active = min(win, LIQ_MIN_ACTIVE_VOL_DAYS if not ref_is_weekly else max(4, int(win * 0.9)))
    req_consistent = min(win, LIQ_MIN_CONSISTENT_VOL_DAYS if not ref_is_weekly else max(3, int(win * 0.7)))

    if active_days < req_active or avg_vol <= 0:
        reasons.append(f"Inconsistent trading volume: only {active_days}/{win} active volume bars.")
    elif consistent_days < req_consistent:
        reasons.append(f"Illiquid volume profile: only {consistent_days}/{win} bars >= 15% of avg volume.")

    if zero_range_days > LIQ_MAX_ZERO_RANGE_DAYS:
        reasons.append(f"Excluded illiquid/frozen stock: {zero_range_days} zero-range bars in last {win} sessions.")

    metrics = {
        "bars": len(candles),
        "cmp": round(cmp_price, 2),
        "avg_traded_value_cr": avg_tv_cr,
        "avg_volume_20d": int(round(avg_vol)),
        "active_vol_days": active_days,
        "consistent_vol_days": consistent_days,
    }
    return len(reasons) == 0, metrics, reasons


def _detect_equal_levels(
    pivots: List[Tuple[int, float]],
    dates: List[str],
    closes: List[float],
    highs: List[float],
    lows: List[float],
    atr_val: float,
    is_high: bool,
) -> List[Dict[str, Any]]:
    """
    Clusters confirmed swing highs (EQH) or swing lows (EQL) resting at similar prices
    without intermediate close breaks through the cluster.
    """
    if len(pivots) < 2:
        return []

    pools: List[Dict[str, Any]] = []
    used_pairs = set()
    n = len(closes)

    for a_i in range(len(pivots)):
        idx1, p1 = pivots[a_i]
        cluster = [(idx1, p1)]
        for b_i in range(a_i + 1, len(pivots)):
            idx2, p2 = pivots[b_i]
            gap = idx2 - idx1
            if gap < LIQ_EQ_MIN_BAR_GAP or gap > LIQ_EQ_MAX_BAR_GAP:
                continue

            ref_price = sum(x[1] for x in cluster) / len(cluster)
            eq_tol = max(ref_price * LIQ_EQ_TOL_PCT, atr_val * LIQ_EQ_TOL_ATR_MULT)
            if abs(p2 - ref_price) > eq_tol:
                continue

            # Ensure price did not decisively break and close beyond the cluster between touches
            last_c_idx = cluster[-1][0]
            if is_high:
                ceil_level = max(x[1] for x in cluster) + eq_tol
                if any(closes[k] > ceil_level for k in range(last_c_idx + 1, idx2)):
                    continue
            else:
                floor_level = min(x[1] for x in cluster) - eq_tol
                if any(closes[k] < floor_level for k in range(last_c_idx + 1, idx2)):
                    continue

            cluster.append((idx2, p2))

        if len(cluster) < 2:
            continue

        sig = tuple(idx for idx, _ in cluster)
        if sig in used_pairs:
            continue
        # Avoid subset duplicates of an already-captured cluster ending at same last pivot
        if any(set(sig).issubset(existing["pivot_set"]) for existing in pools):
            continue

        prices = [p for _, p in cluster]
        indices = [idx for idx, _ in cluster]
        last_p_idx = indices[-1]
        zone_low = round(min(prices), 2)
        zone_high = round(max(prices), 2)
        # For EQL (SSL), stop-hunt threshold rests at zone_low; for EQH (BSL), conservative target starts at zone_low
        pool_price = zone_low

        # Check if already swept after the last equal pivot formed
        swept = False
        sweep_idx = None
        min_pen = max(pool_price * LIQ_SWEEP_MIN_PENETRATION_PCT, atr_val * LIQ_SWEEP_MIN_PENETRATION_ATR)
        for k in range(last_p_idx + 1, n):
            if is_high:
                if highs[k] > zone_high + min_pen:
                    swept = True
                    sweep_idx = k
                    break
            else:
                if lows[k] < zone_low - min_pen:
                    swept = True
                    sweep_idx = k
                    break

        pools.append({
            "side": "BSL" if is_high else "SSL",
            "kind": "EQH" if is_high else "EQL",
            "price": pool_price,
            "zone_low": zone_low,
            "zone_high": zone_high,
            "origin_idx": last_p_idx,
            "origin_date": dates[last_p_idx],
            "pivot_indices": indices,
            "pivot_set": set(indices),
            "dates": [dates[idx] for idx in indices],
            "touches": len(cluster),
            "priority": 3,
            "swept": swept,
            "sweep_idx": sweep_idx,
        })
        used_pairs.add(sig)

    for p in pools:
        p.pop("pivot_set", None)
    return pools


def identify_liquidity_levels(
    candles: list,
    pivot_window: int = LIQ_LTF_PIVOT_WINDOW,
    major_pivot_window: int = LIQ_LTF_MAJOR_PIVOT_WINDOW,
    lookback: int = LIQ_LEVEL_LOOKBACK_LTF,
    atr_val: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Identifies BSL, SSL, Equal Highs (EQH), Equal Lows (EQL), and major/minor
    swing highs and swing lows from completed candle data.
    """
    sub = candles[-lookback:] if len(candles) > lookback else candles
    base_offset = len(candles) - len(sub)
    n = len(sub)

    dates = [_bar_key(c[0]) for c in sub]
    highs = [float(c[2]) for c in sub]
    lows = [float(c[3]) for c in sub]
    closes = [float(c[4]) for c in sub]
    cur_atr = atr_val if atr_val is not None else atr(sub, period=14)

    sh, sl = confirmed_pivots(highs, lows, window=pivot_window, min_separation=LIQ_PIVOT_MIN_SEPARATION)
    major_sh, major_sl = confirmed_pivots(
        highs, lows, window=major_pivot_window, min_separation=max(LIQ_PIVOT_MIN_SEPARATION, major_pivot_window)
    )

    eqh = _detect_equal_levels(sh, dates, closes, highs, lows, cur_atr, is_high=True)
    eql = _detect_equal_levels(sl, dates, closes, highs, lows, cur_atr, is_high=False)

    major_sh_set = {idx for idx, _ in major_sh}
    major_sl_set = {idx for idx, _ in major_sl}
    min_pen = max((closes[-1] if closes else 100.0) * LIQ_SWEEP_MIN_PENETRATION_PCT, cur_atr * LIQ_SWEEP_MIN_PENETRATION_ATR)

    bsl_pools: List[Dict[str, Any]] = list(eqh)
    ssl_pools: List[Dict[str, Any]] = list(eql)

    for idx, price in sh:
        swept = any(highs[k] > price + min_pen for k in range(idx + 1, n))
        is_major = idx in major_sh_set
        bsl_pools.append({
            "side": "BSL",
            "kind": "MAJOR_SWING_HIGH" if is_major else "SWING_HIGH",
            "price": round(price, 2),
            "zone_low": round(price, 2),
            "zone_high": round(price, 2),
            "origin_idx": idx,
            "origin_date": dates[idx],
            "pivot_indices": [idx],
            "dates": [dates[idx]],
            "touches": 1,
            "priority": 2 if is_major else 1,
            "swept": swept,
            "sweep_idx": None,
        })

    for idx, price in sl:
        sweep_k = None
        for k in range(idx + 1, n):
            if lows[k] < price - min_pen:
                sweep_k = k
                break
        is_major = idx in major_sl_set
        ssl_pools.append({
            "side": "SSL",
            "kind": "MAJOR_SWING_LOW" if is_major else "SWING_LOW",
            "price": round(price, 2),
            "zone_low": round(price, 2),
            "zone_high": round(price, 2),
            "origin_idx": idx,
            "origin_date": dates[idx],
            "pivot_indices": [idx],
            "dates": [dates[idx]],
            "touches": 1,
            "priority": 2 if is_major else 1,
            "swept": sweep_k is not None,
            "sweep_idx": sweep_k,
        })

    return {
        "slice_offset": base_offset,
        "slice_len": n,
        "dates": dates,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "atr": cur_atr,
        "swing_highs": sh,
        "swing_lows": sl,
        "major_swing_highs": major_sh,
        "major_swing_lows": major_sl,
        "eqh": eqh,
        "eql": eql,
        "bsl": bsl_pools,
        "ssl": ssl_pools,
    }


def detect_descending_trendline_liquidity(
    candles: list,
    swing_highs: List[Tuple[int, float]],
    atr_val: float,
    dates: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Identifies descending trendlines with repeated touches where short-stop / breakout
    buy-side liquidity clusters above trendline highs, plus potential trendline sweeps
    or bullish break/reclaim reversals.
    """
    if not candles or len(swing_highs) < LIQ_TL_MIN_TOUCHES:
        return None

    n = len(candles)
    highs = [float(c[2]) for c in candles]
    lows = [float(c[3]) for c in candles]
    closes = [float(c[4]) for c in candles]
    if dates is None:
        dates = [_bar_key(c[0]) for c in candles]

    cmp_price = closes[-1]
    tol = compute_tolerance(cmp_price, atr_val)
    recent_sh = [(idx, px) for idx, px in swing_highs if idx >= max(0, n - 95)]
    if len(recent_sh) < 2:
        return None

    best_tl = None
    best_score = -1.0

    # Evaluate candidate descending pairs and gather multi-touch fits
    for i in range(len(recent_sh)):
        idx1, p1 = recent_sh[i]
        for j in range(i + 1, len(recent_sh)):
            idx2, p2 = recent_sh[j]
            if p2 >= p1 or (idx2 - idx1) < LIQ_TL_MIN_SPAN_BARS:
                continue

            slope, intercept, _, _ = fit_line_through_pivots([(idx1, p1), (idx2, p2)])
            touches = touches_on_line(recent_sh, slope, intercept, tol)
            if len(touches) < LIQ_TL_MIN_TOUCHES:
                continue

            # Refit across all touching pivots for clean OLS fit
            slope, intercept, r2, _ = fit_line_through_pivots(touches)
            if len(touches) >= 3 and r2 < LIQ_TL_MIN_R2:
                continue

            avg_px = sum(p for _, p in touches) / len(touches)
            slope_norm = slope / avg_px if avg_px > 0 else 0.0
            if not (LIQ_TL_SLOPE_NORM_MIN <= slope_norm <= LIQ_TL_SLOPE_NORM_MAX):
                continue

            # Line integrity check: prior to the recent sweep/reversal window (last 8 bars),
            # price must respect the descending trendline without sustained close violations above it
            first_x = touches[0][0]
            check_end = max(touches[-1][0], n - 9)
            violated = False
            for k in range(first_x, min(check_end, n)):
                if closes[k] > (line_value(slope, intercept, k) + tol * 1.15):
                    violated = True
                    break
            if violated:
                continue

            tl_now = line_value(slope, intercept, n - 1)
            if tl_now <= 0:
                continue

            # Check trendline interaction: approaching, swept/pierced, or bullish breakout above trendline
            tl_swept = False
            tl_reclaimed_above = False
            for k in range(max(touches[-1][0] + 1, n - 10), n):
                tl_k = line_value(slope, intercept, k)
                if highs[k] > tl_k + (0.001 * tl_k) and closes[k] <= tl_k:
                    tl_swept = True
                if closes[k] > tl_k + (0.001 * tl_k):
                    tl_reclaimed_above = True

            dist_pct = ((cmp_price - tl_now) / tl_now) * 100.0
            approaching = (-LIQ_TL_NEAR_PCT * 100.0) <= dist_pct <= 0.5

            # Prefer lines with more touches, recency, and clean R²
            score = len(touches) * 10.0 + r2 * 5.0 + (touches[-1][0] / max(1, n)) * 3.0
            if score > best_score:
                best_score = score
                tl_status = (
                    "Trendline Liquidity Broken/Reclaimed"
                    if tl_reclaimed_above
                    else (
                        "Trendline Boundary Swept"
                        if tl_swept
                        else ("Approaching Trendline Liquidity" if approaching else "Descending Trendline Active")
                    )
                )
                # BSL resting along trendline swing highs above current price
                tl_highs = [
                    {"time": dates[idx], "price": round(px, 2), "index": idx}
                    for idx, px in touches
                ]
                best_tl = {
                    "slope": slope,
                    "intercept": intercept,
                    "slope_norm": round(slope_norm, 6),
                    "r2": round(r2, 3),
                    "touches_count": len(touches),
                    "touches": tl_highs,
                    "tl_value_now": round(tl_now, 2),
                    "distance_pct": round(dist_pct, 2),
                    "approaching": approaching,
                    "swept": tl_swept,
                    "reclaimed_above": tl_reclaimed_above,
                    "status": tl_status,
                    "liquidity_highs": [
                        round(px, 2) for _, px in touches if px > cmp_price
                    ],
                    "line_points": [
                        {"time": dates[first_x], "value": round(line_value(slope, intercept, first_x), 2)},
                        {"time": dates[-1], "value": round(tl_now, 2)},
                    ],
                }

    return best_tl


def detect_bullish_liquidity_sweeps(
    candles: list,
    ssl_pools: List[Dict[str, Any]],
    atr_val: float,
    lookback: int = LIQ_SWEEP_LOOKBACK_BARS,
) -> List[Dict[str, Any]]:
    """
    Detects bullish sell-side liquidity (SSL) sweeps / liquidity grabs below
    Equal Lows, major swing lows, or HTF swing lows.
    Distinguishes genuine stop-hunts (rejection + reclaim) from bearish breakdowns.
    """
    if not candles or not ssl_pools:
        return []

    n = len(candles)
    opens = [float(c[1]) for c in candles]
    highs = [float(c[2]) for c in candles]
    lows = [float(c[3]) for c in candles]
    closes = [float(c[4]) for c in candles]
    dates = [_bar_key(c[0]) for c in candles]

    cmp_price = closes[-1]
    search_start = max(2, n - lookback)
    sweeps: List[Dict[str, Any]] = []

    for pool in ssl_pools:
        ssl_price = float(pool["price"])
        origin_idx = int(pool.get("origin_idx", 0))
        if ssl_price <= 0 or origin_idx >= n - 1:
            continue

        min_pen = max(ssl_price * LIQ_SWEEP_MIN_PENETRATION_PCT, atr_val * LIQ_SWEEP_MIN_PENETRATION_ATR)
        max_depth = max(ssl_price * LIQ_SWEEP_MAX_DEPTH_PCT, atr_val * LIQ_SWEEP_MAX_DEPTH_ATR)
        small_tol = max(ssl_price * 0.0015, atr_val * 0.10)

        win_start = max(origin_idx + 1, search_start)
        if win_start >= n:
            continue

        # Reject if this pool was already swept prior to the active sweep window
        prior_sweep_idx = pool.get("sweep_idx")
        if prior_sweep_idx is not None and int(prior_sweep_idx) < win_start:
            continue

        # Reject if SSL was already decisively broken & accepted below well before this sweep window
        pre_broken = False
        if win_start > origin_idx + 2:
            consec_below = 0
            for k in range(origin_idx + 1, win_start):
                if closes[k] < ssl_price - small_tol:
                    consec_below += 1
                    if consec_below >= 2:
                        pre_broken = True
                        break
                else:
                    consec_below = 0
        if pre_broken:
            continue

        # Find earliest sweep bar inside the active recent sweep window
        sweep_idx = None
        for k in range(win_start, n):
            if lows[k] < (ssl_price - min_pen):
                sweep_idx = k
                break

        if sweep_idx is None:
            continue

        # Evaluate reclaim within LIQ_RECLAIM_MAX_BARS after sweep_idx
        reclaim_end = min(n - 1, sweep_idx + LIQ_RECLAIM_MAX_BARS)
        sweep_low = min(lows[sweep_idx : reclaim_end + 1])
        penetration = ssl_price - sweep_low

        if penetration > max_depth:
            # Too deep -> structural breakdown / crash rather than liquidity sweep
            continue

        reclaimed = False
        reclaim_idx = None
        wick_rejection = False

        # Check single-candle wick rejection on sweep_idx or quick reclaim by reclaim_end
        for k in range(sweep_idx, reclaim_end + 1):
            bar_rng = highs[k] - lows[k]
            lower_wick = min(opens[k], closes[k]) - lows[k]
            if bar_rng > 0 and (lower_wick / bar_rng) >= 0.30:
                wick_rejection = True

            # Reclaim requires closing firmly back above ssl_price (with bullish intent if multi-bar)
            if closes[k] > ssl_price:
                if k == sweep_idx:
                    # Single-bar wick sweep & reclaim above level
                    if wick_rejection or closes[k] >= opens[k]:
                        reclaimed = True
                        reclaim_idx = k
                        break
                else:
                    if closes[k] > opens[k] or closes[k] > (ssl_price + min_pen):
                        reclaimed = True
                        reclaim_idx = k
                        break

        # Anti-breakout filter: if > LIQ_RECLAIM_MAX_BARS elapsed without reclaiming ssl_price, reject!
        if not reclaimed:
            bars_since_sweep = (n - 1) - sweep_idx
            if bars_since_sweep > 1:
                continue
            # Potential sweep on last 1-2 bars: must show rejection or stay close to ssl_price (not closing near low)
            last_rng = highs[-1] - lows[-1]
            last_wick = min(opens[-1], closes[-1]) - lows[-1]
            near_ssl = closes[-1] >= (ssl_price - max_depth * 0.45)
            has_reject = (last_rng > 0 and (last_wick / last_rng) >= 0.25) or (closes[-1] > opens[-1])
            if not (near_ssl and has_reject):
                continue

        # Ensure sweep low has NOT been broken on a close afterward
        check_from = reclaim_idx if reclaim_idx is not None else sweep_idx
        if any(closes[k] < sweep_low for k in range(check_from, n)):
            continue
        if reclaimed and cmp_price < (ssl_price - small_tol * 2.0):
            # Reclaimed earlier then fell back well below SSL -> invalid
            continue

        sweeps.append({
            "ssl_price": round(ssl_price, 2),
            "ssl_kind": pool["kind"],
            "ssl_priority": int(pool.get("priority", 1)),
            "origin_idx": origin_idx,
            "origin_date": pool.get("origin_date", dates[origin_idx]),
            "sweep_idx": sweep_idx,
            "sweep_date": dates[sweep_idx],
            "sweep_low": round(sweep_low, 2),
            "penetration_pct": round((penetration / ssl_price) * 100.0, 2),
            "reclaimed": reclaimed,
            "reclaim_idx": reclaim_idx,
            "reclaim_date": dates[reclaim_idx] if reclaim_idx is not None else None,
            "wick_rejection": wick_rejection,
            "pool_dates": pool.get("dates", [dates[origin_idx]]),
        })

    # Prioritize reclaimed sweeps, higher liquidity quality (EQL/HTF/Major), and recency
    sweeps.sort(
        key=lambda s: (
            1 if s["reclaimed"] else 0,
            s["ssl_priority"],
            s["sweep_idx"],
        ),
        reverse=True,
    )
    return sweeps


def detect_bullish_displacement_and_mss(
    candles: list,
    sweep: Dict[str, Any],
    swing_highs: List[Tuple[int, float]],
    atr_val: float,
    pivot_window: int = LIQ_LTF_PIVOT_WINDOW,
) -> Dict[str, Any]:
    """
    Evaluates post-sweep Bullish Displacement and Bullish Market Structure Shift (MSS):
      - Displacement: strong bullish body & ATR expansion moving away from sweep low
      - MSS: completed close above the most recent confirmed swing high formed prior
        to (or capping) the sweep leg (zero look-ahead: sh_idx + pivot_window <= mss_idx).
    """
    n = len(candles)
    opens = [float(c[1]) for c in candles]
    highs = [float(c[2]) for c in candles]
    lows = [float(c[3]) for c in candles]
    closes = [float(c[4]) for c in candles]
    dates = [_bar_key(c[0]) for c in candles]

    sweep_idx = int(sweep["sweep_idx"])
    sweep_low = float(sweep["sweep_low"])

    # 1. Bullish Displacement detection from sweep_idx onward
    disp_idx = None
    for k in range(sweep_idx, n):
        rng = highs[k] - lows[k]
        body = closes[k] - opens[k]
        if body > 0 and rng > 0:
            body_ratio = body / rng
            if body_ratio >= LIQ_DISP_MIN_BODY_RATIO and rng >= (LIQ_DISP_MIN_RANGE_ATR * atr_val):
                disp_idx = k
                break
        # Two-bar impulsive bullish expansion
        if k > sweep_idx and closes[k] > opens[k] and closes[k - 1] >= opens[k - 1]:
            two_bar_gain = closes[k] - min(opens[k - 1], lows[k - 1])
            if two_bar_gain >= (1.45 * atr_val) and closes[k] > highs[k - 1]:
                disp_idx = k
                break

    # 2. Structural swing high for Bullish MSS
    # Find the most recent confirmed swing high BEFORE the sweep leg
    candidate_sh = [
        (idx, px)
        for idx, px in swing_highs
        if max(0, sweep_idx - 45) <= idx < sweep_idx
    ]
    if not candidate_sh:
        candidate_sh = [(idx, px) for idx, px in swing_highs if idx < sweep_idx]

    mss_sh_idx = None
    mss_level = None
    if candidate_sh:
        # Pick the most recent structural high before the sweep that hadn't already been broken prior to sweep
        for idx, px in reversed(candidate_sh):
            if not any(closes[k] > px for k in range(idx + 1, sweep_idx)):
                mss_sh_idx = idx
                mss_level = px
                break
        if mss_level is None:
            mss_sh_idx, mss_level = candidate_sh[-1]

    mss_confirmed = False
    mss_idx = None
    if mss_level is not None and mss_sh_idx is not None:
        # Enforce causal pivot confirmation before MSS bar: m_idx >= max(sweep_idx, mss_sh_idx + pivot_window)
        start_m = max(sweep_idx, mss_sh_idx + pivot_window)
        for k in range(start_m, n):
            if closes[k] > mss_level and closes[-1] > sweep_low:
                mss_confirmed = True
                mss_idx = k
                break

    # 3. Video CISD / Down-Closed Candle Break (when price closes above the bearish leg that swept SSL)
    ssl_price = float(sweep.get("ssl_price", 0.0))
    dc_opens: List[float] = []
    k_dc = sweep_idx
    if k_dc >= 0 and closes[k_dc] >= opens[k_dc] and k_dc > 0 and closes[k_dc - 1] < opens[k_dc - 1]:
        k_dc = k_dc - 1
    while k_dc >= max(0, sweep_idx - 5) and closes[k_dc] < opens[k_dc]:
        dc_opens.append(opens[k_dc])
        k_dc -= 1

    cisd_level = max(dc_opens) if dc_opens else None
    cisd_confirmed = False
    cisd_idx = None
    if cisd_level is not None and cisd_level > ssl_price:
        for k in range(sweep_idx, n):
            if closes[k] > cisd_level and closes[-1] > sweep_low:
                cisd_confirmed = True
                cisd_idx = k
                break

    return {
        "displacement_confirmed": disp_idx is not None,
        "displacement_idx": disp_idx,
        "displacement_date": dates[disp_idx] if disp_idx is not None else None,
        "mss_confirmed": mss_confirmed,
        "mss_level": round(mss_level, 2) if mss_level is not None else None,
        "mss_sh_idx": mss_sh_idx,
        "mss_sh_date": dates[mss_sh_idx] if mss_sh_idx is not None else None,
        "mss_idx": mss_idx,
        "mss_date": dates[mss_idx] if mss_idx is not None else None,
        "cisd_confirmed": cisd_confirmed,
        "cisd_level": round(cisd_level, 2) if cisd_level is not None else None,
        "cisd_idx": cisd_idx,
        "cisd_date": dates[cisd_idx] if cisd_idx is not None else None,
    }


def detect_bullish_fvgs(
    candles: list,
    start_idx: int = 0,
    atr_val: Optional[float] = None,
    tol: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """
    Identifies 3-candle Bullish Fair Value Gaps (Candle 1 High < Candle 3 Low).
    Tracks upper/lower boundaries, fill/mitigation status (Fresh, Partially Filled,
    Fully Filled, Invalidated), retracement into FVG, and bullish reaction confirmation.
    """
    n = len(candles)
    if n < 3:
        return []

    opens = [float(c[1]) for c in candles]
    highs = [float(c[2]) for c in candles]
    lows = [float(c[3]) for c in candles]
    closes = [float(c[4]) for c in candles]
    dates = [_bar_key(c[0]) for c in candles]

    cur_atr = atr_val if atr_val is not None else atr(candles, period=14)
    cmp_price = closes[-1]
    zone_tol = tol if tol is not None else max(cmp_price * 0.002, cur_atr * 0.12)

    fvgs: List[Dict[str, Any]] = []
    scan_from = max(2, start_idx + 2)

    for i in range(scan_from, n):
        c1_high = highs[i - 2]
        c2_open = opens[i - 1]
        c2_close = closes[i - 1]
        c3_low = lows[i]

        if c2_close <= c2_open:
            continue
        if c1_high >= c3_low:
            continue

        gap = c3_low - c1_high
        min_gap = max(c2_close * LIQ_FVG_MIN_GAP_PCT, cur_atr * LIQ_FVG_MIN_GAP_ATR)
        if gap < min_gap:
            continue

        fvg_low = round(c1_high, 2)
        fvg_high = round(c3_low, 2)
        fvg_mid = round((fvg_low + fvg_high) / 2.0, 2)

        # Evaluate mitigation strictly over subsequent bars [i + 1 .. n - 1]
        if i + 1 >= n:
            fill_status = "Fresh"
            invalidated = False
            retraced = False
            retracement_idx = None
            reaction_confirmed = False
            reaction_idx = None
        else:
            after_lows = lows[i + 1 :]
            after_closes = closes[i + 1 :]
            min_low_after = min(after_lows)
            min_close_after = min(after_closes)
            invalidated = min_close_after < (fvg_low - zone_tol * 0.5)

            if min_low_after > fvg_high:
                fill_status = "Fresh"
            elif min_low_after > fvg_low:
                fill_status = "Invalidated" if invalidated else "Partially Filled"
            else:
                fill_status = "Invalidated" if invalidated else "Fully Filled"

            retraced = False
            retracement_idx = None
            reaction_confirmed = False
            reaction_idx = None

            if not invalidated:
                for k in range(i + 1, n):
                    # Retracement enters FVG zone (low dips into [fvg_low - small_tol, fvg_high])
                    if lows[k] <= (fvg_high + zone_tol * 0.25) and lows[k] >= (fvg_low - zone_tol):
                        retraced = True
                        retracement_idx = k

                    if retraced:
                        # Bullish reaction confirmation at or after touching FVG
                        rng = highs[k] - lows[k]
                        lower_wick = min(opens[k], closes[k]) - lows[k]
                        is_bull_bar = closes[k] > opens[k]
                        strong_react = (
                            closes[k] >= fvg_mid
                            or (rng > 0 and (lower_wick / rng) >= 0.35 and closes[k] >= fvg_low)
                            or (k > 0 and closes[k] > highs[k - 1])
                        )
                        if is_bull_bar and strong_react and closes[k] >= fvg_low:
                            reaction_confirmed = True
                            reaction_idx = k

                # Require reaction to be recent and price not already chased far away
                if reaction_confirmed and reaction_idx is not None:
                    if (n - 1 - reaction_idx) > LIQ_REACTION_LOOKBACK_BARS:
                        reaction_confirmed = False
                    elif cmp_price < fvg_low or cmp_price > (fvg_high * (1.0 + LIQ_MAX_CHASE_PCT)):
                        reaction_confirmed = False

        fvgs.append({
            "c1_idx": i - 2,
            "c2_idx": i - 1,
            "c3_idx": i,
            "created_date": dates[i],
            "fvg_low": fvg_low,
            "fvg_mid": fvg_mid,
            "fvg_high": fvg_high,
            "gap_size": round(gap, 2),
            "fill_status": fill_status,
            "invalidated": invalidated,
            "retraced": retraced,
            "retracement_idx": retracement_idx,
            "retracement_date": dates[retracement_idx] if retracement_idx is not None else None,
            "reaction_confirmed": reaction_confirmed,
            "reaction_idx": reaction_idx,
            "reaction_date": dates[reaction_idx] if reaction_idx is not None else None,
            "age_bars": (n - 1) - i,
        })

    return fvgs


def analyze_htf_context(
    ltf_candles: list,
    htf_candles: Optional[list] = None,
    timeframe: str = "1h",
) -> Dict[str, Any]:
    """
    Establishes Higher-Timeframe (HTF) liquidity pools, range structure,
    and bullish bias/context:
      - 1H LTF -> 4H HTF (Prev 4H High/Low: P4H/P4L)
      - 4H LTF -> Daily HTF (Prev Day High/Low: PDH/PDL)
      - Daily LTF -> Weekly HTF (PWH/PWL)
      - Weekly LTF -> Monthly HTF (PMH/PML)
    Strictly uses supplied historical candles to avoid look-ahead bias.
    """
    tf_norm = _normalize_liq_tf(timeframe)
    if tf_norm == "1h":
        htf = htf_candles if htf_candles is not None else resample_to_4h(ltf_candles)
        htf_label = "4H"
        pwh_high_label, pwh_label = "P4H", "P4L"
        min_htf_bars = 8
    elif tf_norm == "4h":
        htf = htf_candles if htf_candles is not None else _resample_intraday_to_daily(ltf_candles)
        htf_label = "Daily"
        pwh_high_label, pwh_label = "PDH", "PDL"
        min_htf_bars = 8
    elif tf_norm == "weekly":
        htf = htf_candles if htf_candles is not None else resample_to_monthly(ltf_candles)
        htf_label = "Monthly"
        pwh_high_label, pwh_label = "PMH", "PML"
        min_htf_bars = 10
    else:
        htf = htf_candles if htf_candles is not None else resample_to_weekly(ltf_candles)
        htf_label = "Weekly"
        pwh_high_label, pwh_label = "PWH", "PWL"
        min_htf_bars = 10

    if not htf or len(htf) < min_htf_bars:
        # Configurable graceful fallback when limited history exists
        sub = ltf_candles[-min(len(ltf_candles), 90):]
        r_high = max(float(c[2]) for c in sub)
        r_low = min(float(c[3]) for c in sub)
        cmp_p = float(ltf_candles[-1][4])
        r_mid = (r_high + r_low) / 2.0
        return {
            "htf_timeframe": f"Macro {_format_tf_label(tf_norm)}",
            "htf_bars": len(sub),
            "htf_bsl": [{"side": "BSL", "kind": "HTF_RANGE_HIGH", "price": round(r_high, 2), "zone_low": round(r_high, 2), "zone_high": round(r_high, 2), "priority": 3, "swept": False}],
            "htf_ssl": [{"side": "SSL", "kind": "HTF_RANGE_LOW", "price": round(r_low, 2), "zone_low": round(r_low, 2), "zone_high": round(r_low, 2), "priority": 3, "swept": False}],
            "htf_range_high": round(r_high, 2),
            "htf_range_low": round(r_low, 2),
            "htf_range_mid": round(r_mid, 2),
            "in_discount": cmp_p <= r_mid,
            "htf_bullish_bias": True,
            "htf_swept_ssl": False,
            "htf_has_fvg": False,
            "summary": f"Macro range ₹{r_low:.2f}–₹{r_high:.2f}",
        }

    htf_sub = htf[-LIQ_LEVEL_LOOKBACK_HTF:] if len(htf) > LIQ_LEVEL_LOOKBACK_HTF else htf
    htf_atr = atr(htf_sub, period=14)
    levels = identify_liquidity_levels(
        htf_sub,
        pivot_window=LIQ_HTF_PIVOT_WINDOW,
        major_pivot_window=LIQ_HTF_PIVOT_WINDOW,
        lookback=len(htf_sub),
        atr_val=htf_atr,
    )

    htf_highs = levels["highs"]
    htf_lows = levels["lows"]
    htf_closes = levels["closes"]
    htf_dates = levels["dates"]
    cmp_price = float(ltf_candles[-1][4])

    # Previous completed HTF bar High/Low (P4H/P4L, PDH/PDL, PWH/PWL or PMH/PML)
    prev_htf_idx = len(htf_sub) - 2
    pwh = round(htf_highs[prev_htf_idx], 2)
    pwl = round(htf_lows[prev_htf_idx], 2)

    htf_bsl = []
    for p in levels["bsl"]:
        if not p["swept"] and p["price"] > cmp_price:
            cp = dict(p)
            cp["kind"] = f"HTF_{p['kind']}"
            cp["priority"] = int(p.get("priority", 1)) + 1
            htf_bsl.append(cp)

    if pwh > cmp_price:
        htf_bsl.append({
            "side": "BSL",
            "kind": pwh_high_label,
            "price": pwh,
            "zone_low": pwh,
            "zone_high": pwh,
            "origin_idx": prev_htf_idx,
            "origin_date": htf_dates[prev_htf_idx],
            "dates": [htf_dates[prev_htf_idx]],
            "priority": 2,
            "swept": False,
        })

    htf_ssl = []
    for p in levels["ssl"]:
        cp = dict(p)
        cp["kind"] = f"HTF_{p['kind']}"
        cp["priority"] = int(p.get("priority", 1)) + 1
        htf_ssl.append(cp)

    htf_ssl.append({
        "side": "SSL",
        "kind": pwh_label,
        "price": pwl,
        "zone_low": pwl,
        "zone_high": pwl,
        "origin_idx": prev_htf_idx,
        "origin_date": htf_dates[prev_htf_idx],
        "dates": [htf_dates[prev_htf_idx]],
        "priority": 2,
        "swept": htf_lows[-1] < pwl,
    })

    # HTF dealing range from recent 26 HTF bars (approx 6 months on weekly)
    range_bars = htf_sub[-min(len(htf_sub), 26):]
    htf_range_high = round(max(float(c[2]) for c in range_bars), 2)
    htf_range_low = round(min(float(c[3]) for c in range_bars), 2)
    htf_range_mid = round((htf_range_high + htf_range_low) / 2.0, 2)
    in_discount = cmp_price <= (htf_range_mid * 1.03)

    # Check if HTF recently swept an HTF SSL or has an active HTF bullish FVG
    htf_sweeps = detect_bullish_liquidity_sweeps(htf_sub, htf_ssl, htf_atr, lookback=4)
    htf_swept_ssl = any(s["reclaimed"] for s in htf_sweeps)
    htf_fvgs = [f for f in detect_bullish_fvgs(htf_sub, start_idx=max(0, len(htf_sub) - 10), atr_val=htf_atr) if not f["invalidated"]]

    # HTF structural bias: either higher lows in HTF, in discount of HTF range, swept HTF SSL, or holding HTF FVG
    htf_sh = levels["swing_highs"]
    htf_sl = levels["swing_lows"]
    htf_higher_low = len(htf_sl) >= 2 and htf_sl[-1][1] >= htf_sl[-2][1] * 0.99
    htf_above_mid_or_reclaiming = (len(htf_closes) >= 4 and htf_closes[-1] >= min(htf_closes[-4:]))
    htf_bullish_bias = bool(htf_swept_ssl or htf_higher_low or in_discount or len(htf_fvgs) > 0 or htf_above_mid_or_reclaiming)

    summary_parts = [f"{htf_label} Range ₹{htf_range_low:.0f}–₹{htf_range_high:.0f}"]
    if htf_swept_ssl:
        summary_parts.append(f"{htf_label} SSL Swept")
    elif in_discount:
        summary_parts.append("Discount Zone")
    if htf_fvgs:
        summary_parts.append(f"{htf_label} FVG Support")

    return {
        "htf_timeframe": htf_label,
        "htf_bars": len(htf_sub),
        "htf_bsl": htf_bsl,
        "htf_ssl": htf_ssl,
        "htf_range_high": htf_range_high,
        "htf_range_low": htf_range_low,
        "htf_range_mid": htf_range_mid,
        "in_discount": in_discount,
        "htf_bullish_bias": htf_bullish_bias,
        "htf_swept_ssl": htf_swept_ssl,
        "htf_has_fvg": len(htf_fvgs) > 0,
        "summary": " • ".join(summary_parts),
    }


def analyze_range_liquidity(
    candles: list,
    levels: Dict[str, Any],
    htf_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Separates External Range Liquidity (ERL) outside the established trading range
    from Internal Range Liquidity (IRL) inside the consolidation/dealing range.
    """
    highs = levels["highs"]
    lows = levels["lows"]
    closes = levels["closes"]
    cmp_price = closes[-1]

    # Establish dealing range from major swing points (or full lookback highs/lows)
    range_bars = min(len(highs), 80)
    ltf_range_high = max(highs[-range_bars:])
    ltf_range_low = min(lows[-range_bars:])

    if htf_context and htf_context.get("htf_range_high", 0) > htf_context.get("htf_range_low", 0):
        # Blend HTF range bounds if reasonably bracketing current action, else LTF major range
        h_rh = float(htf_context["htf_range_high"])
        h_rl = float(htf_context["htf_range_low"])
        range_high = max(ltf_range_high, h_rh) if h_rh <= ltf_range_high * 1.35 else ltf_range_high
        range_low = min(ltf_range_low, h_rl) if h_rl >= ltf_range_low * 0.70 else ltf_range_low
    else:
        range_high = ltf_range_high
        range_low = ltf_range_low

    range_span = max(0.01, range_high - range_low)
    range_mid = (range_high + range_low) / 2.0
    pos_pct = ((cmp_price - range_low) / range_span) * 100.0

    # External vs Internal classification using inner 10%-90% band for internal consolidation pools
    inner_low = range_low + (0.08 * range_span)
    inner_high = range_high - (0.08 * range_span)

    erl_highs: List[Dict[str, Any]] = []
    erl_lows: List[Dict[str, Any]] = []
    irl_highs: List[Dict[str, Any]] = []
    irl_lows: List[Dict[str, Any]] = []

    for p in levels["bsl"]:
        if p["swept"]:
            continue
        if p["price"] >= inner_high or p["kind"] in ("EQH", "MAJOR_SWING_HIGH"):
            erl_highs.append(p)
        else:
            irl_highs.append(p)

    # Always include the established range high as an external target if above price
    if range_high > cmp_price:
        erl_highs.append({
            "side": "BSL",
            "kind": "EXTERNAL_RANGE_HIGH",
            "price": round(range_high, 2),
            "zone_low": round(range_high, 2),
            "zone_high": round(range_high, 2),
            "priority": 3,
            "swept": False,
        })

    if htf_context:
        for p in htf_context.get("htf_bsl", []):
            if not p.get("swept") and p["price"] > cmp_price:
                erl_highs.append(p)

    for p in levels["ssl"]:
        if p["price"] <= inner_low or p["kind"] in ("EQL", "MAJOR_SWING_LOW"):
            erl_lows.append(p)
        else:
            irl_lows.append(p)

    erl_highs.sort(key=lambda x: x["price"])
    erl_lows.sort(key=lambda x: x["price"], reverse=True)
    irl_highs.sort(key=lambda x: x["price"])
    irl_lows.sort(key=lambda x: x["price"], reverse=True)

    return {
        "range_low": round(range_low, 2),
        "range_high": round(range_high, 2),
        "range_mid": round(range_mid, 2),
        "range_position_pct": round(pos_pct, 1),
        "in_discount": cmp_price <= range_mid,
        "erl_highs": erl_highs,
        "erl_lows": erl_lows,
        "irl_highs": irl_highs,
        "irl_lows": irl_lows,
    }


def select_bullish_target(
    entry_price: float,
    stop_loss: float,
    range_info: Dict[str, Any],
    trendline_info: Optional[Dict[str, Any]] = None,
    min_rr: float = LIQ_MIN_RR,
) -> Optional[Dict[str, Any]]:
    """
    Selects the next relevant upside Buy-Side Liquidity (BSL) target:
      - Prioritizes External BSL (EQH, External Range High, HTF Swing High, Major Swing High)
      - Also considers descending trendline liquidity highs if above entry
      - Ensures R:R >= min_rr without artificially inflating targets.
    """
    risk = entry_price - stop_loss
    if risk <= 0:
        return None

    candidates: List[Dict[str, Any]] = []
    for p in range_info.get("erl_highs", []):
        if p["price"] > entry_price:
            candidates.append(p)

    if trendline_info:
        for tl_px in trendline_info.get("liquidity_highs", []):
            if tl_px > entry_price:
                candidates.append({
                    "side": "BSL",
                    "kind": "TRENDLINE_HIGH_BSL",
                    "price": float(tl_px),
                    "priority": 2,
                })

    # Include internal highs only as fallback if no external pool is within reach
    for p in range_info.get("irl_highs", []):
        if p["price"] > entry_price:
            candidates.append(p)

    if not candidates:
        return None

    # Deduplicate near-identical prices and sort ascending by price (nearest first)
    candidates.sort(key=lambda x: (float(x["price"]), -int(x.get("priority", 1))))

    qualifying = []
    for cand in candidates:
        tgt_px = float(cand["price"])
        rr = (tgt_px - entry_price) / risk
        if rr >= min_rr:
            qualifying.append({
                "target": round(tgt_px, 2),
                "target_kind": cand.get("kind", "BSL"),
                "rr_ratio": round(rr, 2),
                "is_external": cand.get("kind", "") not in ("SWING_HIGH",),
            })

    if not qualifying:
        return None

    # Prefer nearest external BSL target meeting min_rr; otherwise nearest qualifying BSL
    ext = [q for q in qualifying if q["is_external"]]
    return ext[0] if ext else qualifying[0]


def _format_liquidity_label(kind: str) -> str:
    mapping = {
        "EQL": "Equal Lows (SSL)",
        "EQH": "Equal Highs (BSL)",
        "MAJOR_SWING_LOW": "Major Swing Low (SSL)",
        "SWING_LOW": "Swing Low (SSL)",
        "MAJOR_SWING_HIGH": "Major Swing High (BSL)",
        "SWING_HIGH": "Swing High (BSL)",
        "EXTERNAL_RANGE_HIGH": "External Range High (BSL)",
        "HTF_EQL": "HTF Equal Lows (SSL)",
        "HTF_EQH": "HTF Equal Highs (BSL)",
        "HTF_MAJOR_SWING_LOW": "HTF Swing Low (SSL)",
        "HTF_SWING_LOW": "HTF Swing Low (SSL)",
        "HTF_MAJOR_SWING_HIGH": "HTF Swing High (BSL)",
        "HTF_SWING_HIGH": "HTF Swing High (BSL)",
        "PWL": "Prev Week Low (SSL)",
        "PWH": "Prev Week High (BSL)",
        "PML": "Prev Month Low (SSL)",
        "PMH": "Prev Month High (BSL)",
        "PDL": "Prev Day Low (SSL)",
        "PDH": "Prev Day High (BSL)",
        "P4L": "Prev 4H Low (SSL)",
        "P4H": "Prev 4H High (BSL)",
        "TRENDLINE_HIGH_BSL": "Trendline High (BSL)",
    }
    return mapping.get(kind, kind.replace("_", " ").title())


def detect_liquidity_setup(
    symbol: str,
    company: str,
    candles: list,
    htf_candles: Optional[list] = None,
    timeframe: str = "daily",
    daily_candles_for_filter: Optional[list] = None,
    min_price: float = LIQ_MIN_PRICE,
    min_avg_traded_value: float = LIQ_MIN_AVG_TRADED_VALUE_20D,
    min_rr: float = LIQ_MIN_RR,
    exclude_incomplete_bar: bool = LIQ_EXCLUDE_INCOMPLETE_BAR,
    collect_diagnostics: bool = False,
) -> Any:
    """
    Evaluates an NSE stock for the Video-Based Bullish Liquidity Strategy.
    Returns a structured setup dict classified as either:
      - stage = "CONFIRMED BUY" (all 9 conditions verified)
      - stage = "PRE-SETUP BUY" (one of the 5 early watchlist statuses)
    Or None if no valid bullish liquidity setup exists.
    If collect_diagnostics=True, returns (setup, checklist_reasons).
    """
    tf_norm = _normalize_liq_tf(timeframe)
    tf_label = _format_tf_label(tf_norm)
    eval_candles = filter_completed_candles(candles, timeframe=tf_norm, exclude_incomplete_bar=exclude_incomplete_bar)
    diag: List[str] = []

    # 1. Liquidity & Universe Filters (₹50+, ₹10 Cr 20D avg TV, consistent volume, min history)
    liq_ok, liq_metrics, liq_reasons = passes_liquidity_filter(
        eval_candles,
        timeframe=tf_norm,
        min_price=min_price,
        min_avg_traded_value=min_avg_traded_value,
        daily_candles_for_filter=daily_candles_for_filter,
    )
    if not liq_ok:
        if collect_diagnostics:
            return None, liq_reasons
        return None

    diag.append(
        f"✓ Liquidity Filter Passed: CMP ₹{liq_metrics['cmp']:.2f} (>= ₹{min_price:.0f}), "
        f"20D Avg Value ₹{liq_metrics['avg_traded_value_cr']:.2f} Cr (>= ₹{min_avg_traded_value / 1e7:.1f} Cr)."
    )

    # 2. LTF Liquidity Pools & HTF Context
    ltf_lookback = min(len(eval_candles), LIQ_LEVEL_LOOKBACK_LTF)
    sub_candles = eval_candles[-ltf_lookback:]
    cur_atr = atr(sub_candles, period=14)
    levels = identify_liquidity_levels(
        sub_candles,
        pivot_window=LIQ_LTF_PIVOT_WINDOW,
        major_pivot_window=LIQ_LTF_MAJOR_PIVOT_WINDOW,
        lookback=ltf_lookback,
        atr_val=cur_atr,
    )
    htf_ctx = analyze_htf_context(eval_candles, htf_candles=htf_candles, timeframe=tf_norm)
    range_info = analyze_range_liquidity(sub_candles, levels, htf_context=htf_ctx)

    dates = levels["dates"]
    highs = levels["highs"]
    lows = levels["lows"]
    closes = levels["closes"]
    n = len(sub_candles)
    cmp_price = closes[-1]

    # Combine LTF SSL pools + HTF SSL levels mapped within LTF price visibility
    all_ssl_pools = list(levels["ssl"])
    # Include HTF PWL/PML and HTF Swing Lows as additional high-priority SSL levels if not duplicated
    for h_ssl in htf_ctx.get("htf_ssl", []):
        h_px = float(h_ssl["price"])
        if not any(abs(p["price"] - h_px) <= max(h_px * 0.003, cur_atr * 0.25) for p in all_ssl_pools):
            # Map origin index conservatively to early in LTF slice and clear HTF-indexed sweep_idx
            all_ssl_pools.append({
                **h_ssl,
                "origin_idx": max(0, n - 30),
                "origin_date": dates[max(0, n - 30)],
                "sweep_idx": None,
                "swept": False,
            })

    # 3. Descending Trendline Liquidity
    trendline_info = detect_descending_trendline_liquidity(
        sub_candles, levels["swing_highs"], cur_atr, dates=dates
    )
    if trendline_info:
        diag.append(
            f"✓ Trendline Liquidity: {trendline_info['touches_count']} touches "
            f"({trendline_info['status']}, TL @ ₹{trendline_info['tl_value_now']:.2f})."
        )

    # 4. Detect Bullish SSL Sweeps (prioritizing EQL & major/HTF SSL)
    sweeps = detect_bullish_liquidity_sweeps(
        sub_candles, all_ssl_pools, cur_atr, lookback=LIQ_SWEEP_LOOKBACK_BARS
    )

    best_confirmed = None
    best_presetup = None
    rejection_notes: List[str] = []

    for sweep in sweeps:
        sweep_idx = int(sweep["sweep_idx"])
        sweep_low = float(sweep["sweep_low"])
        ssl_price = float(sweep["ssl_price"])

        stop_buffer = max(sweep_low * LIQ_STOP_BUFFER_PCT, cur_atr * LIQ_STOP_BUFFER_ATR_MULT)
        stop_loss = round(max(0.05, sweep_low - stop_buffer), 2)

        # Evaluate Displacement + MSS
        disp_mss = detect_bullish_displacement_and_mss(
            sub_candles, sweep, levels["swing_highs"], cur_atr, pivot_window=LIQ_LTF_PIVOT_WINDOW
        )

        # Evaluate Bullish FVGs:
        #   (A) Post-sweep displacement FVGs (Video 03:50-04:25 & 07:10-07:25)
        #   (B) Pre-existing fresh impulse FVGs tapped directly by the SSL sweep (Video 01:05-01:09 & 02:08-02:20)
        all_fvgs = detect_bullish_fvgs(sub_candles, start_idx=0, atr_val=cur_atr)
        post_fvgs = [
            f for f in all_fvgs
            if f["c1_idx"] >= max(0, sweep_idx - 1) and not f["invalidated"] and f["age_bars"] <= LIQ_FVG_MAX_AGE_BARS
        ]
        confluence_fvgs = [
            f for f in all_fvgs
            if f["c3_idx"] < sweep_idx
            and not f["invalidated"]
            and sweep_low <= f["fvg_high"]
            and sweep_low >= (f["fvg_low"] - cur_atr * 0.25)
        ]
        for f in confluence_fvgs:
            f["confluence_mode"] = "Pre-Sweep FVG + SSL Sweep"

        valid_fvgs = post_fvgs if post_fvgs else confluence_fvgs

        # Prioritize FVG with confirmed reaction, then partially filled, then fresh
        valid_fvgs.sort(
            key=lambda f: (
                1 if f["reaction_confirmed"] else 0,
                1 if f["retraced"] else 0,
                1 if f["fill_status"] == "Partially Filled" else (0.5 if f["fill_status"] == "Fresh" else 0),
                f["c3_idx"],
            ),
            reverse=True,
        )
        active_fvg = valid_fvgs[0] if valid_fvgs else None
        secondary_fvg = valid_fvgs[1] if len(valid_fvgs) >= 2 else None

        # Effective MSS: either structural swing-high MSS OR video's down-closed candle CISD with FVG
        eff_mss_confirmed = bool(
            disp_mss["mss_confirmed"] or (disp_mss.get("cisd_confirmed") and active_fvg is not None)
        )
        eff_mss_level = disp_mss["mss_level"] if disp_mss["mss_confirmed"] else (
            disp_mss.get("cisd_level") if disp_mss.get("cisd_confirmed") else disp_mss["mss_level"]
        )
        eff_mss_date = disp_mss["mss_date"] if disp_mss["mss_confirmed"] else (
            disp_mss.get("cisd_date") if disp_mss.get("cisd_confirmed") else None
        )

        # Check Stage 2: CONFIRMED BUY (all 9 conditions!)
        c1_sweep = True
        c2_reclaim = bool(sweep["reclaimed"])
        c3_disp = bool(disp_mss["displacement_confirmed"])
        c4_mss = eff_mss_confirmed
        c5_fvg = active_fvg is not None
        c6_retrace = bool(active_fvg and active_fvg["retraced"])
        c7_react = bool(active_fvg and active_fvg["reaction_confirmed"])

        tgt_confirmed = select_bullish_target(
            cmp_price, stop_loss, range_info, trendline_info=trendline_info, min_rr=min_rr
        )
        c8_target = tgt_confirmed is not None
        c9_rr = bool(tgt_confirmed and tgt_confirmed["rr_ratio"] >= min_rr)

        if c1_sweep and c2_reclaim and c3_disp and c4_mss and c5_fvg and c6_retrace and c7_react and c8_target and c9_rr:
            conf_score = 76
            if sweep["ssl_kind"] in ("EQL", "HTF_EQL", "HTF_MAJOR_SWING_LOW", "PWL", "PML", "PDL", "P4L"):
                conf_score += 7
            if htf_ctx["in_discount"] or htf_ctx["htf_swept_ssl"]:
                conf_score += 5
            if trendline_info:
                conf_score += 4
            if active_fvg["fill_status"] == "Partially Filled":
                conf_score += 3
            if tgt_confirmed["rr_ratio"] >= 3.0:
                conf_score += 3
            conf_score = min(98, conf_score)

            markers = [
                {
                    "time": sweep["sweep_date"],
                    "position": "belowBar",
                    "color": "#ff9800",
                    "shape": "arrowUp",
                    "text": f"SSL Sweep ₹{ssl_price:.0f}",
                }
            ]
            if eff_mss_date and eff_mss_level is not None:
                markers.append({
                    "time": eff_mss_date,
                    "position": "aboveBar",
                    "color": "#2962ff",
                    "shape": "circle",
                    "text": f"MSS ₹{eff_mss_level:.0f}",
                })
            markers.append({
                "time": active_fvg["reaction_date"] or dates[-1],
                "position": "belowBar",
                "color": "#089981",
                "shape": "arrowUp",
                "text": "CONFIRMED BUY",
            })

            setup = {
                "symbol": symbol,
                "company": company,
                "pattern": "Liquidity Sweep + FVG",
                "stage": "CONFIRMED BUY",
                "status": "Confirmed BUY",
                "entry_type": active_fvg.get("confluence_mode", "Bullish FVG Reaction Entry"),
                "cmp": round(cmp_price, 2),
                "buy_price": round(cmp_price, 2),
                "entry_zone": {
                    "low": active_fvg["fvg_low"],
                    "mid": active_fvg["fvg_mid"],
                    "high": active_fvg["fvg_high"],
                },
                "stop_loss": stop_loss,
                "target": tgt_confirmed["target"],
                "target_type": _format_liquidity_label(tgt_confirmed["target_kind"]),
                "risk_reward": f"1:{tgt_confirmed['rr_ratio']}",
                "rr_ratio": tgt_confirmed["rr_ratio"],
                "confidence": conf_score,
                "timeframe": tf_label,
                "liquidity_level": ssl_price,
                "liquidity_type": _format_liquidity_label(sweep["ssl_kind"]),
                "sweep_low": sweep_low,
                "sweep_date": sweep["sweep_date"],
                "reclaim_date": sweep["reclaim_date"],
                "mss_level": eff_mss_level,
                "mss_date": eff_mss_date,
                "fvg_low": active_fvg["fvg_low"],
                "fvg_mid": active_fvg["fvg_mid"],
                "fvg_high": active_fvg["fvg_high"],
                "fvg_status": active_fvg["fill_status"],
                "fvg_date": active_fvg["created_date"],
                "fvg_count": len(valid_fvgs),
                "secondary_fvg_low": secondary_fvg["fvg_low"] if secondary_fvg else None,
                "secondary_fvg_high": secondary_fvg["fvg_high"] if secondary_fvg else None,
                "range_low": range_info["range_low"],
                "range_high": range_info["range_high"],
                "range_position_pct": range_info["range_position_pct"],
                "htf_context": htf_ctx["summary"],
                "htf_timeframe": htf_ctx["htf_timeframe"],
                "htf_aligned": bool(htf_ctx["htf_bullish_bias"]),
                "trendline_status": trendline_info["status"] if trendline_info else None,
                "upper_line_points": trendline_info["line_points"] if trendline_info else [],
                "lower_line_points": [
                    {"time": sweep["origin_date"], "value": ssl_price},
                    {"time": dates[-1], "value": ssl_price},
                ],
                "upper_touches": trendline_info["touches"] if trendline_info else [],
                "lower_touches": [
                    {"time": d, "price": ssl_price} for d in sweep.get("pool_dates", [sweep["origin_date"]])
                ],
                "markers": markers,
                "breakout_date": active_fvg["reaction_date"] or dates[-1],
                "pattern_end_date": dates[-1],
                "sparkline": [round(c, 2) for c in closes[-12:]],
                "distance_pct": round(((cmp_price - active_fvg["fvg_mid"]) / active_fvg["fvg_mid"]) * 100.0, 2),
                "abs_distance": abs(round(((cmp_price - active_fvg["fvg_mid"]) / active_fvg["fvg_mid"]) * 100.0, 2)),
                "avg_traded_value_cr": liq_metrics["avg_traded_value_cr"],
                "resistance_level": tgt_confirmed["target"],
                "support_level": sweep_low,
                "reject_reasons": [],
            }
            if best_confirmed is None or (setup["confidence"], setup["rr_ratio"]) > (
                best_confirmed["confidence"], best_confirmed["rr_ratio"]
            ):
                best_confirmed = setup
            continue

        # Build Pre-Setup progression if Stage 2 isn't complete yet
        missing_steps = []
        if not c2_reclaim:
            missing_steps.append("reclaim above swept SSL")
        if not c3_disp:
            missing_steps.append("bullish displacement")
        if not c4_mss:
            missing_steps.append("bullish MSS close")
        if not c5_fvg:
            missing_steps.append("bullish FVG creation")
        elif not c6_retrace:
            missing_steps.append("retracement into bullish FVG")
        elif not c7_react:
            missing_steps.append("bullish reaction candle in FVG")
        if not c8_target or not c9_rr:
            missing_steps.append(f"R:R >= 1:{min_rr:.1f} to external BSL")
        rejection_notes.append(f"Sweep @ ₹{ssl_price:.2f} ({sweep['sweep_date']}) missing: {', '.join(missing_steps)}.")

        # Determine Stage 1 Pre-Setup Status
        if c2_reclaim and (c4_mss or c5_fvg):
            pre_status = "Bullish Setup Developing"
            est_entry = active_fvg["fvg_mid"] if active_fvg else round(cmp_price, 2)
        elif c2_reclaim:
            pre_status = "Liquidity Swept – Awaiting Confirmation"
            est_entry = round(cmp_price, 2)
        else:
            pre_status = "Potential Liquidity Sweep"
            est_entry = round(max(cmp_price, ssl_price), 2)

        pre_tgt = select_bullish_target(
            est_entry, stop_loss, range_info, trendline_info=trendline_info, min_rr=LIQ_PRESETUP_MIN_RR
        )
        if not pre_tgt:
            continue

        conf_pre = 64
        if pre_status == "Bullish Setup Developing":
            conf_pre = 74
        elif pre_status == "Liquidity Swept – Awaiting Confirmation":
            conf_pre = 70
        if sweep["ssl_kind"] in ("EQL", "HTF_EQL", "HTF_MAJOR_SWING_LOW", "PWL", "PML", "PDL", "P4L"):
            conf_pre += 6
        if htf_ctx["in_discount"]:
            conf_pre += 4
        if trendline_info:
            conf_pre += 3
        conf_pre = min(89, conf_pre)

        pre_markers = [
            {
                "time": sweep["sweep_date"],
                "position": "belowBar",
                "color": "#ff9800",
                "shape": "arrowUp",
                "text": "Potential Sweep" if not c2_reclaim else "SSL Swept",
            }
        ]
        if eff_mss_date and eff_mss_level is not None:
            pre_markers.append({
                "time": eff_mss_date,
                "position": "aboveBar",
                "color": "#2962ff",
                "shape": "circle",
                "text": f"MSS ₹{eff_mss_level:.0f}",
            })

        pre_setup = {
            "symbol": symbol,
            "company": company,
            "pattern": "Liquidity Watch",
            "stage": "PRE-SETUP BUY",
            "status": pre_status,
            "entry_type": f"Pre-Setup ({pre_status})",
            "cmp": round(cmp_price, 2),
            "buy_price": round(est_entry, 2),
            "entry_zone": (
                {
                    "low": active_fvg["fvg_low"],
                    "mid": active_fvg["fvg_mid"],
                    "high": active_fvg["fvg_high"],
                }
                if active_fvg
                else {"low": round(ssl_price, 2), "mid": round(est_entry, 2), "high": round(cmp_price, 2)}
            ),
            "stop_loss": stop_loss,
            "target": pre_tgt["target"],
            "target_type": _format_liquidity_label(pre_tgt["target_kind"]),
            "risk_reward": f"1:{pre_tgt['rr_ratio']}",
            "rr_ratio": pre_tgt["rr_ratio"],
            "confidence": conf_pre,
            "timeframe": tf_label,
            "liquidity_level": ssl_price,
            "liquidity_type": _format_liquidity_label(sweep["ssl_kind"]),
            "sweep_low": sweep_low,
            "sweep_date": sweep["sweep_date"],
            "reclaim_date": sweep["reclaim_date"],
            "mss_level": eff_mss_level,
            "mss_date": eff_mss_date,
            "fvg_low": active_fvg["fvg_low"] if active_fvg else None,
            "fvg_mid": active_fvg["fvg_mid"] if active_fvg else None,
            "fvg_high": active_fvg["fvg_high"] if active_fvg else None,
            "fvg_status": active_fvg["fill_status"] if active_fvg else "Awaiting FVG",
            "fvg_date": active_fvg["created_date"] if active_fvg else None,
            "range_low": range_info["range_low"],
            "range_high": range_info["range_high"],
            "range_position_pct": range_info["range_position_pct"],
            "htf_context": htf_ctx["summary"],
            "htf_timeframe": htf_ctx["htf_timeframe"],
            "htf_aligned": bool(htf_ctx["htf_bullish_bias"]),
            "trendline_status": trendline_info["status"] if trendline_info else None,
            "upper_line_points": trendline_info["line_points"] if trendline_info else [],
            "lower_line_points": [
                {"time": sweep["origin_date"], "value": ssl_price},
                {"time": dates[-1], "value": ssl_price},
            ],
            "upper_touches": trendline_info["touches"] if trendline_info else [],
            "lower_touches": [
                {"time": d, "price": ssl_price} for d in sweep.get("pool_dates", [sweep["origin_date"]])
            ],
            "markers": pre_markers,
            "breakout_date": sweep["sweep_date"],
            "pattern_end_date": dates[-1],
            "sparkline": [round(c, 2) for c in closes[-12:]],
            "distance_pct": round(((cmp_price - ssl_price) / ssl_price) * 100.0, 2),
            "abs_distance": abs(round(((cmp_price - ssl_price) / ssl_price) * 100.0, 2)),
            "avg_traded_value_cr": liq_metrics["avg_traded_value_cr"],
            "resistance_level": pre_tgt["target"],
            "support_level": ssl_price,
            "reject_reasons": [],
        }

        status_rank = {
            "Bullish Setup Developing": 5,
            "Liquidity Swept – Awaiting Confirmation": 4,
            "Potential Liquidity Sweep": 3,
        }
        if best_presetup is None or (
            status_rank.get(pre_setup["status"], 0),
            pre_setup["confidence"],
        ) > (
            status_rank.get(best_presetup["status"], 0),
            best_presetup["confidence"],
        ):
            best_presetup = pre_setup

    if best_confirmed is not None:
        if collect_diagnostics:
            diag.append(
                f"✓ Confirmed BUY: {best_confirmed['liquidity_type']} swept @ ₹{best_confirmed['liquidity_level']:.2f}, "
                f"MSS @ ₹{best_confirmed['mss_level']:.2f}, FVG ₹{best_confirmed['fvg_low']:.2f}–₹{best_confirmed['fvg_high']:.2f} "
                f"({best_confirmed['fvg_status']}), Target ₹{best_confirmed['target']:.2f} ({best_confirmed['risk_reward']})."
            )
            return best_confirmed, diag
        return best_confirmed

    # 5. If no sweep occurred yet, check early Stage 1 Pre-Setup statuses:
    #    "Approaching Liquidity" and "Liquidity Identified" on high-priority unswept SSL pools!
    if best_presetup is None:
        unswept_ssl = [
            p for p in all_ssl_pools
            if not p.get("swept")
            and p["price"] < cmp_price
            and (
                p["kind"] in ("EQL", "HTF_EQL", "HTF_MAJOR_SWING_LOW", "PWL", "PML", "PDL", "P4L", "MAJOR_SWING_LOW")
                or (trendline_info is not None and p["priority"] >= 1)
            )
        ]
        unswept_ssl.sort(key=lambda p: (((cmp_price - p["price"]) / p["price"]), -int(p.get("priority", 1))))

        for pool in unswept_ssl:
            ssl_px = float(pool["price"])
            dist_frac = (cmp_price - ssl_px) / ssl_px
            if dist_frac > LIQ_IDENTIFIED_BAND_PCT:
                continue

            # Require recent downward approach or discount range context for clean watchlist quality
            recent_pullback = len(closes) >= 5 and cmp_price <= max(highs[-5:]) * 0.995
            if not (recent_pullback or range_info["in_discount"] or (trendline_info and trendline_info["approaching"])):
                continue

            if dist_frac <= LIQ_APPROACH_BAND_PCT:
                pre_status = "Approaching Liquidity"
                conf_score = 62
            else:
                # For Liquidity Identified, prioritize strong pools (EQL / HTF / Major)
                if pool.get("priority", 1) < 2 and not trendline_info:
                    continue
                pre_status = "Liquidity Identified"
                conf_score = 56

            stop_buffer = max(ssl_px * LIQ_STOP_BUFFER_PCT, cur_atr * LIQ_STOP_BUFFER_ATR_MULT)
            est_sweep_sl = round(max(0.05, ssl_px - max(stop_buffer * 1.5, cur_atr * 0.6)), 2)
            est_entry = round(ssl_px, 2)
            pre_tgt = select_bullish_target(
                est_entry, est_sweep_sl, range_info, trendline_info=trendline_info, min_rr=LIQ_PRESETUP_MIN_RR
            )
            if not pre_tgt:
                continue

            if pool["kind"] in ("EQL", "HTF_EQL", "PWL", "PML", "PDL", "P4L"):
                conf_score += 5
            if htf_ctx["in_discount"]:
                conf_score += 4
            if trendline_info:
                conf_score += 3

            # Check if any recent internal bullish FVG sits nearby
            recent_fvgs = [
                f for f in detect_bullish_fvgs(sub_candles, start_idx=max(0, n - 20), atr_val=cur_atr)
                if not f["invalidated"]
            ]
            fvg_watch = recent_fvgs[-1] if recent_fvgs else None

            origin_d = pool.get("origin_date", dates[max(0, n - 10)])
            best_presetup = {
                "symbol": symbol,
                "company": company,
                "pattern": "Liquidity Watch",
                "stage": "PRE-SETUP BUY",
                "status": pre_status,
                "entry_type": f"Pre-Setup ({pre_status})",
                "cmp": round(cmp_price, 2),
                "buy_price": est_entry,
                "entry_zone": {"low": round(est_sweep_sl, 2), "mid": est_entry, "high": round(cmp_price, 2)},
                "stop_loss": est_sweep_sl,
                "target": pre_tgt["target"],
                "target_type": _format_liquidity_label(pre_tgt["target_kind"]),
                "risk_reward": f"1:{pre_tgt['rr_ratio']}",
                "rr_ratio": pre_tgt["rr_ratio"],
                "confidence": min(85, conf_score),
                "timeframe": tf_label,
                "liquidity_level": ssl_px,
                "liquidity_type": _format_liquidity_label(pool["kind"]),
                "sweep_low": None,
                "sweep_date": None,
                "reclaim_date": None,
                "mss_level": None,
                "mss_date": None,
                "fvg_low": fvg_watch["fvg_low"] if fvg_watch else None,
                "fvg_mid": fvg_watch["fvg_mid"] if fvg_watch else None,
                "fvg_high": fvg_watch["fvg_high"] if fvg_watch else None,
                "fvg_status": fvg_watch["fill_status"] if fvg_watch else "Watch Zone",
                "fvg_date": fvg_watch["created_date"] if fvg_watch else None,
                "range_low": range_info["range_low"],
                "range_high": range_info["range_high"],
                "range_position_pct": range_info["range_position_pct"],
                "htf_context": htf_ctx["summary"],
                "htf_timeframe": htf_ctx["htf_timeframe"],
                "htf_aligned": bool(htf_ctx["htf_bullish_bias"]),
                "trendline_status": trendline_info["status"] if trendline_info else None,
                "upper_line_points": trendline_info["line_points"] if trendline_info else [],
                "lower_line_points": [
                    {"time": origin_d, "value": ssl_px},
                    {"time": dates[-1], "value": ssl_px},
                ],
                "upper_touches": trendline_info["touches"] if trendline_info else [],
                "lower_touches": [
                    {"time": d, "price": ssl_px} for d in pool.get("dates", [origin_d])
                ],
                "markers": [
                    {
                        "time": origin_d,
                        "position": "belowBar",
                        "color": "#ff9800",
                        "shape": "circle",
                        "text": f"{pool['kind']} ₹{ssl_px:.0f}",
                    }
                ],
                "breakout_date": dates[-1],
                "pattern_end_date": dates[-1],
                "sparkline": [round(c, 2) for c in closes[-12:]],
                "distance_pct": round(dist_frac * 100.0, 2),
                "abs_distance": round(abs(dist_frac * 100.0), 2),
                "avg_traded_value_cr": liq_metrics["avg_traded_value_cr"],
                "resistance_level": pre_tgt["target"],
                "support_level": ssl_px,
                "reject_reasons": [],
            }
            break

    if best_presetup is not None:
        if collect_diagnostics:
            diag.extend(rejection_notes)
            diag.append(
                f"✓ Pre-Setup BUY ({best_presetup['status']}): Watching {best_presetup['liquidity_type']} "
                f"@ ₹{best_presetup['liquidity_level']:.2f} toward BSL target ₹{best_presetup['target']:.2f}."
            )
            return best_presetup, diag
        return best_presetup

    if collect_diagnostics:
        if not sweeps:
            diag.append(
                f"❌ No recent SSL sweep within last {LIQ_SWEEP_LOOKBACK_BARS} bars and no high-priority SSL within "
                f"{LIQ_IDENTIFIED_BAND_PCT * 100:.1f}% below CMP ₹{cmp_price:.2f}."
            )
        diag.extend(rejection_notes)
        if not diag:
            diag.append("❌ No qualifying bullish liquidity setup or acceptable upside R:R found.")
        return None, diag

    return None


def get_liquidity_debug(
    symbol: str,
    company: str,
    candles: list,
    htf_candles: Optional[list] = None,
    timeframe: str = "daily",
    daily_candles_for_filter: Optional[list] = None,
) -> Dict[str, Any]:
    """Diagnostic helper for /api/debug/<symbol>?strategy=liquidity."""
    setup, reasons = detect_liquidity_setup(
        symbol=symbol,
        company=company,
        candles=candles,
        htf_candles=htf_candles,
        timeframe=timeframe,
        daily_candles_for_filter=daily_candles_for_filter,
        collect_diagnostics=True,
    )
    if setup:
        return {
            "qualified": setup["stage"] == "CONFIRMED BUY",
            "pre_setup_qualified": setup["stage"] == "PRE-SETUP BUY",
            "stage": setup["stage"],
            "setup": setup,
            "reject_reasons": reasons,
        }

    seen = set()
    unique_reasons = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            unique_reasons.append(r)
    return {
        "qualified": False,
        "pre_setup_qualified": False,
        "stage": None,
        "setup": None,
        "reject_reasons": unique_reasons or ["No bullish liquidity setup detected."],
    }
