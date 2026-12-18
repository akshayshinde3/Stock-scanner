"""
patterns/geometry.py — Shared Pivot and Geometry Engine
========================================================
Reusable mathematical and geometric utilities for chart pattern analysis:
  - ATR (Average True Range)
  - Confirmed Pivots (Swing Highs and Swing Lows with separation)
  - Ordinary Least Squares Line Fitting with Close Violation Checks
  - Pivot Touches on Lines
  - Line Value helper
  - Zero-dependency Weekly Resampling ('W-FRI')
"""

import datetime as dt
from typing import List, Tuple, Optional, Union, Any, Dict
from patterns.config import (
    DEFAULT_PIVOT_WINDOW,
    DEFAULT_MIN_SEPARATION,
    ATR_PERIOD,
    TOLERANCE_PRICE_PCT,
    TOLERANCE_ATR_MULT,
    MIN_SCAN_PRICE,
    MIN_AVG_DAILY_TURNOVER_INR,
    MIN_ACTIVE_VOL_BARS_RATIO,
    NSE_MARKET_HOLIDAYS,
)


def current_ist_dt() -> dt.datetime:
    """Returns current timezone-naive IST datetime (UTC + 05:30)."""
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)


def is_nse_trading_day(d: dt.date) -> bool:
    """Returns True if date is Mon-Fri and not a listed NSE market holiday."""
    return d.weekday() < 5 and d.isoformat() not in NSE_MARKET_HOLIDAYS


def latest_nse_trading_date(ref_date: dt.date) -> dt.date:
    """Returns the most recent NSE trading date on or before ref_date."""
    cur = ref_date
    for _ in range(10):
        if is_nse_trading_day(cur):
            return cur
        cur -= dt.timedelta(days=1)
    return ref_date


def _nse_expected_volume_fraction(elapsed_mins: float) -> float:
    """
    Smooth piecewise-linear NSE intraday cumulative volume profile (0..375 mins):
      - 09:15–10:15 (0..60m): ~24% of daily volume (opening institutional rush)
      - 10:15–14:30 (60..315m): ~51% steadily across midday (~0.20%/min)
      - 14:30–15:30 (315..375m): ~25% closing surge
    Eliminates step discontinuities while remaining conservative via a 0.42 floor.
    """
    if elapsed_mins <= 60.0:
        frac = 0.24 * (max(0.0, elapsed_mins) / 60.0)
    elif elapsed_mins <= 315.0:
        frac = 0.24 + 0.51 * ((elapsed_mins - 60.0) / 255.0)
    else:
        frac = 0.75 + 0.25 * min(1.0, (elapsed_mins - 315.0) / 60.0)
    return max(0.42, min(1.0, frac))


def adjusted_bar_volume(
    vol: float,
    bar_date_str: str,
    timeframe: str = "daily",
    now_ist: Optional[dt.datetime] = None,
) -> float:
    """
    Conservative live-session volume normalization:
      - Daily (09:15–15:30 IST on NSE trading days): leaves opening 15m auction noise
        (09:15–09:30) unscaled, then smoothly projects volume using the NSE U-shaped
        cumulative profile capped at ~2.38x (never a discontinuous step cliff).
      - Weekly (unfinished Mon–Fri week): avoids extrapolating Mon–Tue bars so early-week
        volume cannot spoof a Weekly breakout, and caps Wed–Fri projection at ~1.82x.
      - Holidays, weekends, and historical closed bars are returned verbatim.
    """
    raw_vol = float(vol)
    if raw_vol <= 0 or not bar_date_str:
        return raw_vol

    ist = now_ist if now_ist is not None else current_ist_dt()
    if not is_nse_trading_day(ist.date()):
        return raw_vol

    try:
        bar_d = dt.date.fromisoformat(str(bar_date_str)[:10])
    except ValueError:
        return raw_vol

    tf_norm = timeframe.lower().strip()
    now_mins = ist.hour * 60 + ist.minute
    open_mins = 9 * 60 + 15
    close_mins = 15 * 60 + 30

    if tf_norm == "daily":
        if bar_d == ist.date() and open_mins <= now_mins < close_mins:
            elapsed_mins = float(now_mins - open_mins)
            if elapsed_mins < 15.0:
                return raw_vol
            return raw_vol / _nse_expected_volume_fraction(elapsed_mins)
        return raw_vol

    if tf_norm == "weekly":
        if bar_d.isocalendar()[:2] == ist.date().isocalendar()[:2]:
            before_fri_close = (ist.weekday() < 4) or (ist.weekday() == 4 and now_mins < close_mins)
            if before_fri_close:
                if ist.weekday() < 2:
                    return raw_vol
                if now_mins < open_mins:
                    day_frac = 0.0
                elif now_mins < close_mins:
                    day_frac = _nse_expected_volume_fraction(float(now_mins - open_mins)) if now_mins >= open_mins + 15 else 0.0
                else:
                    day_frac = 1.0
                week_elapsed_days = ist.weekday() + day_frac
                week_frac = max(week_elapsed_days / 5.0, 0.55)
                return raw_vol / week_frac
        return raw_vol

    return raw_vol


def robust_avg_volume(
    volumes: List[float],
    end_idx: Optional[int] = None,
    lookback: int = 20,
) -> float:
    """
    Winsorized trailing baseline volume over `lookback` bars before `end_idx`:
    caps single-session block-deal/expiry volume spikes at 2.5x the window median
    so outlier spikes don't mask genuine breakout volume surges.
    """
    if not volumes:
        return 0.0
    hi = len(volumes) if end_idx is None else max(0, min(len(volumes), end_idx))
    lo = max(0, hi - lookback)
    hist = [float(v) for v in volumes[lo:hi] if float(v) > 0]
    if not hist:
        return 0.0
    if len(hist) < 5:
        return sum(hist) / len(hist)
    sorted_h = sorted(hist)
    mid = len(sorted_h) // 2
    med = sorted_h[mid] if (len(sorted_h) % 2 == 1) else 0.5 * (sorted_h[mid - 1] + sorted_h[mid])
    cap = med * 2.5
    if cap <= 0:
        return sum(hist) / len(hist)
    return sum(v if v <= cap else cap for v in hist) / len(hist)


def get_prev_day_volume(daily_candles: list) -> int:
    """Returns the previous completed trading day's share volume (candles[-2])."""
    if not daily_candles:
        return 0
    if len(daily_candles) >= 2:
        return int(float(daily_candles[-2][5]))
    return int(float(daily_candles[-1][5]))


def compute_avg_daily_volume(daily_candles: Optional[list], lookback: int = 20) -> float:
    """Computes trailing average daily trading volume (in shares) over completed daily bars."""
    if not daily_candles:
        return 0.0
    n = len(daily_candles)
    hist = daily_candles[-(lookback + 1):-1] if n >= (lookback + 1) else daily_candles
    if not hist:
        return 0.0
    return float(sum(float(c[5]) for c in hist)) / len(hist)


def passes_basic_liquidity(
    candles: list,
    timeframe: str = "daily",
    min_price: float = MIN_SCAN_PRICE,
    min_daily_turnover: float = MIN_AVG_DAILY_TURNOVER_INR,
    daily_candles: Optional[list] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Zero-allocation NSE liquidity & tradeability gate:
      - Minimum CMP price (default ₹30)
      - Active non-zero latest volume (allowing brief 09:15–09:45 IST feed lag when 20D history is liquid)
      - 20-bar trailing average daily traded value >= min_daily_turnover (default ₹2 Cr/day)
      - Uses daily_candles directly when supplied for Weekly scans (avoids holiday-week 5-day distortion)
      - Consistent non-zero volume & non-frozen sessions (excludes illiquid/circuit junk).
    """
    if not candles:
        return False, "No candle data available."

    last_bar = candles[-1]
    cmp_price = float(last_bar[4])
    if min_price > 0 and cmp_price < min_price:
        return False, f"Filtered out: CMP ₹{cmp_price:.2f} below ₹{min_price:.0f} minimum."

    tf_norm = timeframe.lower().strip()
    is_weekly = (tf_norm == "weekly")
    src = daily_candles if (is_weekly and daily_candles) else candles
    src_is_weekly = is_weekly and (src is candles)
    n = len(src)
    src_last = src[-1]

    cur_vol = float(src_last[5])
    if cur_vol <= 0:
        ist = current_ist_dt()
        now_mins = ist.hour * 60 + ist.minute
        in_early_open = (
            is_nse_trading_day(ist.date())
            and (9 * 60 + 15) <= now_mins < (9 * 60 + 45)
            and str(src_last[0])[:10] == ist.date().isoformat()
            and n >= 21
        )
        if not in_early_open:
            return False, "Filtered out: zero latest trading volume."

    hist = src[-21:-1] if n >= 21 else src
    win_len = len(hist)

    tv_sum = 0.0
    active_bars = 0
    zero_rng_bars = 0
    for c in hist:
        v = float(c[5])
        tv_sum += float(c[4]) * v
        if v > 0:
            active_bars += 1
        if float(c[2]) <= float(c[3]):
            zero_rng_bars += 1

    avg_bar_tv = tv_sum / max(1, win_len)
    avg_daily_tv = (avg_bar_tv / 5.0) if src_is_weekly else avg_bar_tv

    if min_daily_turnover > 0 and avg_daily_tv < min_daily_turnover:
        return (
            False,
            f"Low liquidity: 20-bar avg daily turnover ₹{avg_daily_tv / 1e7:.2f} Cr "
            f"below ₹{min_daily_turnover / 1e7:.1f} Cr minimum.",
        )

    req_active = max(1, int(win_len * MIN_ACTIVE_VOL_BARS_RATIO))
    if active_bars < req_active:
        return (
            False,
            f"Illiquid counter: only {active_bars}/{win_len} recent bars had active volume.",
        )

    if zero_rng_bars > max(2, int(win_len * 0.20)):
        return False, f"Excluded frozen/circuit stock: {zero_rng_bars} zero-range sessions."

    return True, None


def atr(candles: Any, period: int = ATR_PERIOD) -> float:
    """
    Computes the 14-period Average True Range (ATR) on the candle series.
    Optimized for high-speed scanning: only evaluates the recent candles needed.
    """
    if candles is None or len(candles) < 2:
        return 1.0

    if hasattr(candles, "columns"):
        highs = candles["high"].tolist()
        lows = candles["low"].tolist()
        closes = candles["close"].tolist()
    else:
        # Fast path: only the last (period * 3 + 2) candles are needed for ATR
        needed = period * 3 + 2
        sub = candles[-needed:] if len(candles) > needed else candles
        highs = [float(c[2]) for c in sub]
        lows = [float(c[3]) for c in sub]
        closes = [float(c[4]) for c in sub]

    n = len(closes)
    if n < 2:
        return float(closes[-1] * 0.01) if n == 1 else 1.0

    tr = [highs[0] - lows[0]]
    for i in range(1, n):
        hl = highs[i] - lows[i]
        prev_c = closes[i - 1]
        hc = highs[i] - prev_c
        if hc < 0:
            hc = -hc
        lc = lows[i] - prev_c
        if lc < 0:
            lc = -lc
        m = hl if hl >= hc else hc
        if lc > m:
            m = lc
        tr.append(m)

    if n < period:
        return float(sum(tr) / len(tr))

    curr_atr = sum(tr[:period]) / period
    inv_p = 1.0 / period
    p_minus_1 = period - 1
    for i in range(period, n):
        curr_atr = (curr_atr * p_minus_1 + tr[i]) * inv_p

    return float(curr_atr)


def atr_series(candles: Any, period: int = ATR_PERIOD) -> List[float]:
    """Returns the full ATR series as a list of floats matching candle indices."""
    if candles is None or len(candles) < 2:
        return [1.0] * (len(candles) if candles else 0)

    if hasattr(candles, "columns"):
        highs = [float(x) for x in candles["high"].tolist()]
        lows = [float(x) for x in candles["low"].tolist()]
        closes = [float(x) for x in candles["close"].tolist()]
    else:
        highs = [float(c[2]) for c in candles]
        lows = [float(c[3]) for c in candles]
        closes = [float(c[4]) for c in candles]

    n = len(closes)
    tr = [0.0] * n
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        hl = highs[i] - lows[i]
        prev_c = closes[i - 1]
        hc = abs(highs[i] - prev_c)
        lc = abs(lows[i] - prev_c)
        tr[i] = max(hl, hc, lc)

    atr_vals = [0.0] * n
    if n <= period:
        run_sum = 0.0
        for i in range(n):
            run_sum += tr[i]
            atr_vals[i] = run_sum / (i + 1)
        return atr_vals

    first_val = sum(tr[:period]) / period
    atr_vals[period - 1] = first_val
    for i in range(period - 1):
        atr_vals[i] = first_val
    for i in range(period, n):
        atr_vals[i] = (atr_vals[i - 1] * (period - 1) + tr[i]) / period

    return atr_vals


def confirmed_pivots(
    high: List[float],
    low: List[float],
    window: int = DEFAULT_PIVOT_WINDOW,
    min_separation: int = DEFAULT_MIN_SEPARATION,
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """
    Finds confirmed swing highs and swing lows with index and price.
    A pivot is confirmed only if it is the extreme over window bars on each side:
      high[i] == max(high[i - window : i + window + 1])
      low[i]  == min(low[i - window : i + window + 1])

    Enforces min_separation between same-type pivots: if two same-type pivots
    occur closer than min_separation, the more extreme price is retained.
    """
    n = len(high)
    raw_sh: List[Tuple[int, float]] = []
    raw_sl: List[Tuple[int, float]] = []

    if n < (2 * window + 1):
        return raw_sh, raw_sl

    for i in range(window, n - window):
        hi = high[i]
        h_prev = high[i - 1]
        h_next = high[i + 1]
        if hi >= h_prev and hi >= h_next and (hi > h_prev or hi > h_next or i == window):
            is_max = True
            for k in range(i - window, i + window + 1):
                if high[k] > hi:
                    is_max = False
                    break
            if is_max:
                raw_sh.append((i, float(hi)))

        lo = low[i]
        l_prev = low[i - 1]
        l_next = low[i + 1]
        if lo <= l_prev and lo <= l_next and (lo < l_prev or lo < l_next or i == window):
            is_min = True
            for k in range(i - window, i + window + 1):
                if low[k] < lo:
                    is_min = False
                    break
            if is_min:
                raw_sl.append((i, float(lo)))

    # Enforce min_separation between same-type pivots
    def filter_separation(pivots: List[Tuple[int, float]], is_high: bool) -> List[Tuple[int, float]]:
        if not pivots:
            return []
        filtered: List[Tuple[int, float]] = [pivots[0]]
        for p in pivots[1:]:
            last_idx, last_price = filtered[-1]
            curr_idx, curr_price = p
            if (curr_idx - last_idx) < min_separation:
                if is_high:
                    if curr_price > last_price:
                        filtered[-1] = p
                else:
                    if curr_price < last_price:
                        filtered[-1] = p
            else:
                filtered.append(p)
        return filtered

    filtered_sh = filter_separation(raw_sh, is_high=True)
    filtered_sl = filter_separation(raw_sl, is_high=False)

    return filtered_sh, filtered_sl


def merge_multiscale_pivots(
    highs: List[float],
    lows: List[float],
    base_window: int = DEFAULT_PIVOT_WINDOW,
    min_sep: int = DEFAULT_MIN_SEPARATION,
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """Combines base and macro swing pivots so 6M–2Y patterns retain major outer bounds."""
    sh2, sl2 = confirmed_pivots(highs, lows, window=base_window, min_separation=min_sep)
    sh4, sl4 = confirmed_pivots(
        highs, lows, window=max(3, base_window + 2), min_separation=max(4, min_sep + 2)
    )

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


def line_value(slope: float, intercept: float, i: Union[int, float]) -> float:
    """Helper returning line value at bar index i."""
    return float(slope * i + intercept)


def fit_line_through_pivots(
    points: List[Tuple[int, float]],
    window_closes: Optional[List[float]] = None,
    tolerance: Optional[float] = None,
    line_type: Optional[str] = None,  # 'upper', 'lower', or None
) -> Tuple[float, float, float, bool]:
    """
    Fits a linear regression line through the given pivot points (index, price).
    Returns (slope, intercept, R^2, is_valid) using zero-allocation pure-Python OLS.
    """
    n = len(points)
    if n < 2:
        val = points[0][1] if points else 0.0
        return 0.0, float(val), 0.0, False

    sum_x = 0.0
    sum_y = 0.0
    for px, py in points:
        sum_x += px
        sum_y += py

    mean_x = sum_x / n
    mean_y = sum_y / n

    ss_xx = 0.0
    ss_xy = 0.0
    ss_tot = 0.0
    for px, py in points:
        dx = px - mean_x
        dy = py - mean_y
        ss_xx += dx * dx
        ss_xy += dx * dy
        ss_tot += dy * dy

    if ss_xx == 0.0:
        slope = 0.0
        intercept = float(mean_y)
        r2 = 0.0
    else:
        slope = float(ss_xy / ss_xx)
        intercept = float(mean_y - slope * mean_x)
        ss_res = 0.0
        for px, py in points:
            err = py - (slope * px + intercept)
            ss_res += err * err
        if ss_tot > 0.0:
            val = 1.0 - (ss_res / ss_tot)
            r2 = 0.0 if val < 0.0 else (1.0 if val > 1.0 else float(val))
        else:
            r2 = 1.0

    # Check price bar violations across the window
    is_valid = True
    if window_closes is not None and tolerance is not None:
        tol = float(tolerance)
        if line_type == "upper":
            limit_base = intercept + tol
            for i, c in enumerate(window_closes):
                if c > (slope * i + limit_base):
                    is_valid = False
                    break
        elif line_type == "lower":
            limit_base = intercept - tol
            for i, c in enumerate(window_closes):
                if c < (slope * i + limit_base):
                    is_valid = False
                    break

    return slope, intercept, r2, is_valid


def touches_on_line(
    pivots: List[Tuple[int, float]],
    slope: float,
    intercept: float,
    tolerance: float,
) -> List[Tuple[int, float]]:
    """Returns the list of pivots (index, price) that lie within tolerance of the fitted line."""
    touches: List[Tuple[int, float]] = []
    tol = float(tolerance)
    for p in pivots:
        idx, price = p
        if abs(price - (slope * idx + intercept)) <= tol:
            touches.append(p)
    return touches


def select_boundary_pivots(
    pivots: List[Tuple[int, float]],
    window_closes: List[float],
    tolerance: float,
    line_type: str,  # "upper" or "lower"
    min_span: int = 6,
    min_r2: float = 0.0,
    upper_close_limit_idx: Optional[int] = None,
    min_slope: Optional[float] = None,
    max_slope: Optional[float] = None,
) -> Tuple[float, float, float, bool, List[Tuple[int, float]]]:
    """
    Fits the dominant outer boundary trendline through confirmed pivots while filtering out
    minor interior swings that do not touch the boundary.
    Validates close/wick envelope containment for BOTH upper and lower boundaries before returning.
    Returns (slope, intercept, r2, is_valid, boundary_touches).
    """
    n = len(pivots)
    if n < 2:
        val = pivots[0][1] if pivots else 0.0
        return 0.0, float(val), 0.0, False, []

    tol = float(tolerance)
    wick_tol = tol * 1.45
    close_end = len(window_closes) if upper_close_limit_idx is None else min(len(window_closes), upper_close_limit_idx)
    check_closes = window_closes[:close_end] if line_type == "upper" else window_closes
    check_type = "upper" if line_type == "upper" else "lower"

    base_slope, base_int, base_r2, base_valid = fit_line_through_pivots(
        pivots, window_closes=check_closes, tolerance=tol, line_type=check_type
    )
    if base_valid:
        if line_type == "upper":
            if any(px < close_end and py > (base_slope * px + base_int + wick_tol) for px, py in pivots):
                base_valid = False
        else:
            if any(py < (base_slope * px + base_int - wick_tol) for px, py in pivots):
                base_valid = False

    base_touches = touches_on_line(pivots, base_slope, base_int, tol)
    base_slope_ok = (min_slope is None or base_slope >= min_slope) and (max_slope is None or base_slope <= max_slope)
    base_span = (base_touches[-1][0] - base_touches[0][0]) if len(base_touches) >= 2 else 0

    if (
        base_valid
        and base_slope_ok
        and base_span >= min_span
        and len(base_touches) == n
        and (min_r2 <= 0.0 or base_r2 >= 0.65)
    ):
        return base_slope, base_int, base_r2, base_valid, base_touches

    best_score = (-1, -1, -1.0, -999.0)
    best_fit = (
        (base_slope, base_int, base_r2, base_valid, base_touches)
        if (base_valid and base_slope_ok and base_span >= min_span)
        else (0.0, float(pivots[0][1]), 0.0, False, [])
    )

    if base_valid and base_slope_ok and len(base_touches) >= 2 and base_r2 >= min_r2 and base_span >= min_span:
        avg_err = sum(abs(py - (base_slope * px + base_int)) for px, py in base_touches) / len(base_touches)
        best_score = (len(base_touches), base_span, base_r2, -(avg_err / max(1e-9, tol)))

    for i in range(n - 1):
        xi, yi = pivots[i]
        for j in range(i + 1, n):
            xj, yj = pivots[j]
            dx = xj - xi
            if dx < min_span:
                continue
            s = (yj - yi) / dx
            if (min_slope is not None and s < min_slope) or (max_slope is not None and s > max_slope):
                continue
            b = yi - s * xi

            envelope_ok = True
            if line_type == "upper":
                lim_b = b + wick_tol
                for px, py in pivots:
                    if px < close_end and py > (s * px + lim_b):
                        envelope_ok = False
                        break
            else:
                lim_b = b - wick_tol
                for px, py in pivots:
                    if py < (s * px + lim_b):
                        envelope_ok = False
                        break

            if not envelope_ok:
                continue

            raw_touches = touches_on_line(pivots, s, b, tol)
            if len(raw_touches) < 2:
                continue

            if line_type == "upper":
                c_lim = b + tol
                for k in range(close_end):
                    if window_closes[k] > (s * k + c_lim):
                        envelope_ok = False
                        break
            else:
                c_lim = b - tol
                for k, c in enumerate(window_closes):
                    if c < (s * k + c_lim):
                        envelope_ok = False
                        break

            if not envelope_ok:
                continue

            if len(raw_touches) == 2:
                r_s, r_b, r_r2, r_valid = s, b, 1.0, True
                refit_touches = raw_touches
            else:
                r_s, r_b, r_r2, r_valid = fit_line_through_pivots(
                    raw_touches, window_closes=check_closes, tolerance=tol, line_type=check_type
                )
                if not r_valid or r_r2 < min_r2:
                    continue
                if (min_slope is not None and r_s < min_slope) or (max_slope is not None and r_s > max_slope):
                    continue

                if line_type == "upper":
                    r_lim = r_b + wick_tol
                    if any(px < close_end and py > (r_s * px + r_lim) for px, py in pivots):
                        continue
                else:
                    r_lim = r_b - wick_tol
                    if any(py < (r_s * px + r_lim) for px, py in pivots):
                        continue

                refit_touches = touches_on_line(pivots, r_s, r_b, tol)
                if len(refit_touches) < 2:
                    continue

            span = refit_touches[-1][0] - refit_touches[0][0]
            if span < min_span:
                continue

            avg_err = sum(abs(py - (r_s * px + r_b)) for px, py in refit_touches) / len(refit_touches)
            score = (len(refit_touches), span, r_r2, -(avg_err / max(1e-9, tol)))
            if score > best_score:
                best_score = score
                best_fit = (r_s, r_b, r_r2, r_valid, refit_touches)

    return best_fit


def compute_tolerance(price: float, atr_val: float) -> float:
    """
    Calculates tolerance:
      tolerance = max(0.6% of price, 0.50 * ATR)
    """
    pct_based = float(price) * TOLERANCE_PRICE_PCT
    atr_based = float(atr_val) * TOLERANCE_ATR_MULT
    return pct_based if pct_based >= atr_based else atr_based


def nearest_overhead_supply(
    highs: List[float],
    entry_price: float,
    excl_tail: int = 3,
    min_gap_pct: float = 0.02,
) -> Optional[float]:
    """
    Finds the nearest major prior swing-high ceiling above entry_price * (1 + min_gap_pct)
    outside the breakout tail, helping gauge overhead supply room before target.
    """
    limit = len(highs) - max(1, excl_tail)
    if limit < 7 or entry_price <= 0:
        return None
    min_lvl = entry_price * (1.0 + min_gap_pct)
    best: Optional[float] = None
    for i in range(3, limit - 3):
        hi = highs[i]
        if hi <= min_lvl:
            continue
        if (
            hi >= highs[i - 1]
            and hi >= highs[i + 1]
            and hi >= highs[i - 2]
            and hi >= highs[i + 2]
            and hi >= highs[i - 3]
            and hi >= highs[i + 3]
        ):
            if best is None or hi < best:
                best = hi
    return float(best) if best is not None else None


def _friday_ordinal(date_str: str) -> int:
    """Returns ordinal of the W-FRI (Sat–Fri bucket) ending Friday for YYYY-MM-DD."""
    d_str = str(date_str)[:10]
    ord_val = dt.date(int(d_str[0:4]), int(d_str[5:7]), int(d_str[8:10])).toordinal()
    wd = (ord_val - 1) % 7  # 0=Mon .. 6=Sun
    return ord_val + ((4 - wd) % 7)


def _resample_sorted_weekly(sorted_candles: list) -> list:
    """Aggregates chronologically sorted daily candles into W-FRI OHLCV weekly bars."""
    weekly_candles = []
    cur_fri_ord = -1
    w_date = ""
    w_o = 0.0
    w_h = 0.0
    w_l = 0.0
    w_c = 0.0
    w_v = 0

    for row in sorted_candles:
        d_str = str(row[0])[:10]
        fri_ord = _friday_ordinal(d_str)
        o = float(row[1])
        h = float(row[2])
        l = float(row[3])
        c = float(row[4])
        v = int(row[5])

        if fri_ord != cur_fri_ord:
            if cur_fri_ord != -1:
                weekly_candles.append([
                    w_date,
                    round(w_o, 2),
                    round(w_h, 2),
                    round(w_l, 2),
                    round(w_c, 2),
                    w_v,
                ])
            cur_fri_ord = fri_ord
            w_date = d_str
            w_o = o
            w_h = h
            w_l = l
            w_c = c
            w_v = v
        else:
            if h > w_h:
                w_h = h
            if l < w_l:
                w_l = l
            w_c = c
            w_v += v
            w_date = d_str

    if cur_fri_ord != -1:
        weekly_candles.append([
            w_date,
            round(w_o, 2),
            round(w_h, 2),
            round(w_l, 2),
            round(w_c, 2),
            w_v,
        ])

    return weekly_candles


def resample_to_weekly(daily_candles: list) -> list:
    """
    Fast pure-Python weekly resampler matching pandas resample('W-FRI') Sat-Fri buckets.
    Zero pandas dependency, ~150x faster, saves ~60 MB RAM.
    Returns list of weekly candles: [[date_str, open, high, low, close, volume], ...]
    """
    if not daily_candles or len(daily_candles) < 5:
        return []

    n = len(daily_candles)
    sorted_candles = daily_candles
    for i in range(1, n):
        if str(daily_candles[i][0])[:10] < str(daily_candles[i - 1][0])[:10]:
            sorted_candles = sorted(daily_candles, key=lambda r: str(r[0])[:10])
            break

    return _resample_sorted_weekly(sorted_candles)


def merge_daily_and_weekly_delta(
    existing_daily: list,
    existing_weekly: list,
    delta_bars: list,
    max_daily_bars: int = 320,
    max_weekly_bars: int = 260,
) -> Optional[Tuple[list, list]]:
    """
    Incrementally merges a tiny Yahoo range=5d delta onto cached daily & weekly bars.
    Returns None if a split/bonus/demerger adjustment is detected on overlapping bars:
      - > 1.5% close divergence on completed prior bars (catches 1:10 bonuses, rights, splits)
      - > 8.0% close divergence on the very latest bar
    so callers cleanly fall back to full adjusted history fetch.
    """
    if not existing_daily or not existing_weekly or not delta_bars:
        return None

    delta_sorted = sorted(delta_bars, key=lambda r: str(r[0])[:10])
    daily = [list(r) for r in existing_daily]
    last_existing_date = str(daily[-1][0])[:10]
    tail_map: Dict[str, int] = {
        str(daily[idx][0])[:10]: idx
        for idx in range(max(0, len(daily) - 25), len(daily))
    }

    needs_sort = False
    for bar in delta_sorted:
        d_str = str(bar[0])[:10]
        if d_str in tail_map:
            idx = tail_map[d_str]
            old_c = float(daily[idx][4])
            new_c = float(bar[4])
            tol_jump = 0.08 if d_str == last_existing_date else 0.015
            if old_c > 0 and abs(new_c - old_c) / old_c > tol_jump:
                return None
            daily[idx] = bar
        elif not daily or d_str > str(daily[-1][0])[:10]:
            tail_map[d_str] = len(daily)
            daily.append(bar)
        else:
            needs_sort = True
            daily.append(bar)

    if needs_sort:
        daily.sort(key=lambda r: str(r[0])[:10])

    merged_daily = daily[-max_daily_bars:]
    min_delta_fri = _friday_ordinal(delta_sorted[0][0])
    prefix_weekly = [w for w in existing_weekly if _friday_ordinal(w[0]) < min_delta_fri]
    tail_daily = [d for d in merged_daily if _friday_ordinal(d[0]) >= min_delta_fri]
    tail_weekly = _resample_sorted_weekly(tail_daily) if tail_daily else []
    merged_weekly = (prefix_weekly + tail_weekly)[-max_weekly_bars:]
    return merged_daily, merged_weekly


def _date_lookup_close(candles: list, target_date: str) -> Optional[float]:
    """Finds close price on target_date or nearest preceding bar using binary search."""
    if not candles or not target_date:
        return None
    lo, hi = 0, len(candles) - 1
    best_idx = -1
    while lo <= hi:
        mid = (lo + hi) // 2
        d_mid = str(candles[mid][0])[:10]
        if d_mid == target_date:
            return float(candles[mid][4])
        if d_mid < target_date:
            best_idx = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return float(candles[best_idx][4]) if best_idx >= 0 else None


def compute_nifty_regime(nifty_daily_candles: Optional[list]) -> Optional[Dict[str, Any]]:
    """
    Computes lightweight Nifty 50 benchmark regime summary from ^NSEI daily bars:
      - 'Bullish': Close > 20 EMA > 50 SMA and 20 EMA >= 5 bars ago
      - 'Caution': Close < 50 SMA and 20 EMA falling
      - 'Neutral': Transitional / choppy
    """
    if not nifty_daily_candles or len(nifty_daily_candles) < 55:
        return None
    closes = [float(c[4]) for c in nifty_daily_candles[-120:]]
    cmp_px = closes[-1]
    sma50 = sum(closes[-50:]) / 50.0
    sma50_prev = sum(closes[-55:-5]) / 50.0

    # 20-period EMA
    k20 = 2.0 / 21.0
    ema20 = sum(closes[:20]) / 20.0
    ema20_5ago = ema20
    for idx in range(20, len(closes)):
        ema20 = closes[idx] * k20 + ema20 * (1.0 - k20)
        if idx == len(closes) - 6:
            ema20_5ago = ema20

    above_20ema = cmp_px >= ema20
    above_50sma = cmp_px >= sma50
    ema20_rising = ema20 >= ema20_5ago
    sma50_rising = sma50 >= sma50_prev

    if above_20ema and above_50sma and ema20_rising:
        label = "Bullish"
    elif (not above_50sma) and (not ema20_rising):
        label = "Caution"
    else:
        label = "Neutral"

    return {
        "symbol": "NIFTY 50",
        "cmp": round(cmp_px, 2),
        "ema20": round(ema20, 2),
        "sma50": round(sma50, 2),
        "above_20ema": above_20ema,
        "above_50sma": above_50sma,
        "sma50_rising": sma50_rising,
        "regime": label,
        "as_of": str(nifty_daily_candles[-1][0])[:10],
    }


def compute_market_context(
    candles: list,
    timeframe: str = "daily",
    benchmark_candles: Optional[list] = None,
) -> Dict[str, Any]:
    """
    Computes pure trend, volatility contraction, accumulation, and relative-strength
    context for a stock (no trade-plan SL/Target/R:R computation):
      - stage2: Close > SMA50 > SMA200 (or Weekly 10W/40W equivalent) & long MA rising
      - vcp_tight: short-term volatility contracted vs medium-term (ATR10/ATR40 < 0.78)
      - accumulation_ratio: 20-bar up-close volume / down-close volume
      - rs_60d / rs_20d: relative return % vs Nifty 50 benchmark over ~60 / ~20 trading days
    """
    ctx: Dict[str, Any] = {
        "stage2": False,
        "above_sma50": None,
        "above_sma200": None,
        "vcp_tight": False,
        "accumulation_ratio": 1.0,
        "rs_60d": None,
        "rs_20d": None,
    }
    if not candles or len(candles) < 25:
        return ctx

    tf_norm = timeframe.lower().strip()
    is_weekly = (tf_norm == "weekly")
    fast_p = 10 if is_weekly else 50
    slow_p = 40 if is_weekly else 200
    slope_lag = 4 if is_weekly else 10

    closes = [float(c[4]) for c in candles]
    highs = [float(c[2]) for c in candles]
    lows = [float(c[3]) for c in candles]
    vols = [float(c[5]) for c in candles]
    n = len(closes)
    cmp_px = closes[-1]

    above_fast = None
    above_slow = None
    fast_val = None
    slow_val = None
    slow_rising = False

    if n >= fast_p:
        fast_val = sum(closes[-fast_p:]) / fast_p
        above_fast = cmp_px > fast_val
    if n >= slow_p + slope_lag:
        slow_val = sum(closes[-slow_p:]) / slow_p
        slow_prev = sum(closes[-(slow_p + slope_lag) : -slope_lag]) / slow_p
        above_slow = cmp_px > slow_val
        slow_rising = slow_val >= (slow_prev * 0.998)
    elif n >= slow_p:
        slow_val = sum(closes[-slow_p:]) / slow_p
        above_slow = cmp_px > slow_val
        slow_rising = True

    ctx["above_sma50"] = above_fast
    ctx["above_sma200"] = above_slow
    if fast_val is not None and slow_val is not None:
        ctx["stage2"] = bool(above_fast and above_slow and fast_val > slow_val and slow_rising)
    elif fast_val is not None:
        fast_prev = sum(closes[-(fast_p + min(slope_lag, n - fast_p)) : -min(slope_lag, n - fast_p)]) / fast_p if n > fast_p else fast_val
        ctx["stage2"] = bool(above_fast and fast_val >= fast_prev)

    # Volatility contraction (VCP tightness): 10-bar mean true range vs 40-bar
    if n >= 41:
        trs = []
        for i in range(n - 40, n):
            prev_c = closes[i - 1]
            trs.append(max(highs[i] - lows[i], abs(highs[i] - prev_c), abs(lows[i] - prev_c)))
        atr40 = sum(trs) / len(trs)
        atr10 = sum(trs[-10:]) / 10.0
        if atr40 > 0 and (atr10 / atr40) < 0.78:
            ctx["vcp_tight"] = True

    # 20-bar Accumulation / Distribution Volume Ratio
    start_v = max(1, n - 20)
    up_v = 0.0
    dn_v = 0.0
    for i in range(start_v, n):
        if closes[i] >= closes[i - 1]:
            up_v += vols[i]
        else:
            dn_v += vols[i]
    if dn_v > 0:
        ctx["accumulation_ratio"] = round(min(9.99, up_v / dn_v), 2)
    elif up_v > 0:
        ctx["accumulation_ratio"] = 2.5

    # Benchmark Relative Strength vs Nifty 50
    if benchmark_candles and len(benchmark_candles) >= 25:
        b_last_px = float(benchmark_candles[-1][4])
        if b_last_px > 0:
            lb_60 = 12 if is_weekly else 60
            lb_20 = 4 if is_weekly else 20
            if n > lb_60:
                ref_d60 = str(candles[-1 - lb_60][0])[:10]
                s60 = closes[-1 - lb_60]
                b60 = _date_lookup_close(benchmark_candles, ref_d60)
                if s60 > 0 and b60 and b60 > 0:
                    s_ret = (cmp_px - s60) / s60
                    b_ret = (b_last_px - b60) / b60
                    ctx["rs_60d"] = round((s_ret - b_ret) * 100.0, 2)
            if n > lb_20:
                ref_d20 = str(candles[-1 - lb_20][0])[:10]
                s20 = closes[-1 - lb_20]
                b20 = _date_lookup_close(benchmark_candles, ref_d20)
                if s20 > 0 and b20 and b20 > 0:
                    s_ret = (cmp_px - s20) / s20
                    b_ret = (b_last_px - b20) / b20
                    ctx["rs_20d"] = round((s_ret - b_ret) * 100.0, 2)

    return ctx
