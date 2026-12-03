"""
patterns/fib_pullback.py — Daily Uptrend + Bullish Daily Candle + 1H Fib 50%–61.8% Green Close
==================================================================================================
Detects high-probability intraday/swing continuation stocks matching ALL strict criteria:
  1. Market / stock is in an established DAILY UPTREND (Close > 20 SMA > 50 SMA,
     both moving averages rising, higher-low progression, >= +6% prior trend advance).
  2. Previous day's DAILY candle (D-1) is a bullish green expansion candle:
       - Bullish Engulfing (green body engulfs prior red candle), OR
       - Bullish Harami (strong green body inside prior red candle), OR
       - Strong Green Candle (solid green body >= 52% of range, small upper wick).
  3. Next day (D0), price retraces into the previous day green candle's
     Fibonacci 50.0% to 61.8% zone [fib_618, fib_50].
  4. On the 1-Hour (1H) timeframe inside that Fibonacci 50%–61.8% zone,
     a COMPLETED/CLOSED 1H GREEN candle forms (close > open, healthy body).
  5. Returns strictly qualifying stocks only.
"""

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

from patterns.config import (
    FIB_MIN_DAILY_BARS,
    FIB_MIN_HOURLY_BARS,
    FIB_FAST_MA_PERIOD,
    FIB_SLOW_MA_PERIOD,
    FIB_TREND_LOOKBACK,
    FIB_MIN_TREND_GAIN,
    FIB_DAILY_MIN_BODY_RATIO,
    FIB_DAILY_STRONG_BODY_RATIO,
    FIB_DAILY_MIN_BODY_PCT,
    FIB_DAILY_STRONG_BODY_PCT,
    FIB_DAILY_MAX_UPPER_WICK_RATIO,
    FIB_RETRACE_LOW,
    FIB_RETRACE_HIGH,
    FIB_ZONE_TOL_PCT,
    FIB_1H_MIN_BODY_RATIO,
    FIB_1H_MAX_UPPER_WICK_RATIO,
    FIB_1H_MIN_BODY_PCT,
    FIB_D1_MIN_VOL_MULT,
    FIB_MIN_PRICE,
    FIB_MIN_AVG_VOL,
    MIN_AVG_DAILY_TURNOVER_INR,
)
from patterns.geometry import atr


def _current_ist_dt() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)


def _is_1h_bar_closed(ts_str: str, now_ist: dt.datetime) -> bool:
    """
    Returns True if an NSE 1H bar ('YYYY-MM-DD HH:MM') has finished closing.
    Bars on past dates are always closed; bars on today's date close at start + 60m
    (15:15 closing bar closes at 15:30 IST).
    """
    s = str(ts_str).strip()
    if len(s) < 16 or " " not in s:
        return True
    day_part, time_part = s[:10], s[11:16]
    today_str = now_ist.strftime("%Y-%m-%d")
    if day_part < today_str:
        return True
    if day_part > today_str:
        return False
    try:
        hh, mm = map(int, time_part.split(":"))
    except ValueError:
        return True
    close_min = (15 * 60 + 30) if (hh == 15 and mm == 15) else (hh * 60 + mm + 60)
    now_min = now_ist.hour * 60 + now_ist.minute
    return now_min >= close_min


def _resolve_day_alignment(
    daily_candles: List[list],
    hourly_candles: List[list],
) -> Tuple[Optional[str], Optional[int], List[list], Optional[str]]:
    """
    Aligns next day D0 (latest date present in 1H bars) with previous daily bar D-1.
    Returns (d0_date, d1_daily_idx, d0_hourly_bars, reject_reason).
    """
    if not daily_candles or len(daily_candles) < FIB_MIN_DAILY_BARS:
        return None, None, [], (
            f"Insufficient Daily history ({len(daily_candles) if daily_candles else 0} < {FIB_MIN_DAILY_BARS} bars)."
        )
    if not hourly_candles or len(hourly_candles) < FIB_MIN_HOURLY_BARS:
        return None, None, [], (
            f"Insufficient 1H intraday history ({len(hourly_candles) if hourly_candles else 0} < {FIB_MIN_HOURLY_BARS} bars)."
        )

    grouped: Dict[str, List[list]] = {}
    for row in hourly_candles:
        day_str = str(row[0])[:10]
        grouped.setdefault(day_str, []).append(row)

    sorted_days = sorted(grouped.keys())
    if not sorted_days:
        return None, None, [], "No intraday trading days found in 1H data."

    d0_date = sorted_days[-1]
    d0_bars = grouped[d0_date]

    d1_idx = None
    for idx in range(len(daily_candles) - 1, -1, -1):
        d_str = str(daily_candles[idx][0])[:10]
        if d_str < d0_date:
            d1_idx = idx
            break

    if d1_idx is None or d1_idx < (FIB_MIN_DAILY_BARS - 1):
        return None, None, [], f"Insufficient Daily history prior to {d0_date}."

    # Guard against stale 1H feed lagging multiple sessions behind Daily cache
    if (len(daily_candles) - 1 - d1_idx) > 2:
        return None, None, [], f"1H data ends on {d0_date}, lagging behind Daily cache ({daily_candles[-1][0]})."

    return d0_date, d1_idx, d0_bars, None


def _check_daily_uptrend(
    daily_candles: List[list],
    d1_idx: int,
    cmp_price: float,
) -> Tuple[bool, float, Optional[str]]:
    """
    Verifies an established Daily bullish uptrend through D-1 (Close > 20 SMA > 50 SMA,
    rising MAs, positive trend advance, and CMP holding above 50 SMA).
    """
    sub = daily_candles[:d1_idx + 1]
    closes = [float(c[4]) for c in sub]
    highs = [float(c[2]) for c in sub]
    lows = [float(c[3]) for c in sub]

    if len(closes) < FIB_MIN_DAILY_BARS:
        return False, 0.0, "Insufficient Daily bars for uptrend validation."

    sma20 = sum(closes[-FIB_FAST_MA_PERIOD:]) / FIB_FAST_MA_PERIOD
    sma20_prev5 = sum(closes[-FIB_FAST_MA_PERIOD - 5:-5]) / FIB_FAST_MA_PERIOD
    sma50 = sum(closes[-FIB_SLOW_MA_PERIOD:]) / FIB_SLOW_MA_PERIOD
    sma50_prev10 = sum(closes[-FIB_SLOW_MA_PERIOD - 10:-10]) / FIB_SLOW_MA_PERIOD

    c1 = closes[-1]
    if not (c1 > sma20 and sma20 > sma50):
        return False, 0.0, (
            f"Not in Daily uptrend (D-1 Close ₹{c1:.2f}, 20 SMA ₹{sma20:.2f}, 50 SMA ₹{sma50:.2f})."
        )
    if sma20 <= sma20_prev5 or sma50 <= sma50_prev10:
        return False, 0.0, "20 SMA / 50 SMA are not both rising (sideways or weakening market)."

    win_lows = lows[-FIB_TREND_LOOKBACK:]
    win_highs = highs[-FIB_TREND_LOOKBACK:]
    half = FIB_TREND_LOOKBACK // 2
    early_low = min(win_lows[:half])
    late_low = min(win_lows[half:])
    early_high = max(win_highs[:half])
    late_high = max(win_highs[half:])

    if late_low <= early_low * 1.001 or late_high < early_high * 0.99:
        return False, 0.0, "Lacks higher-high / higher-low Daily uptrend progression."

    trend_gain = (c1 - min(win_lows)) / max(1e-9, min(win_lows))
    if trend_gain < FIB_MIN_TREND_GAIN:
        return False, 0.0, (
            f"Daily uptrend advance +{trend_gain * 100:.1f}% is below +{FIB_MIN_TREND_GAIN * 100:.0f}% threshold."
        )

    if cmp_price < sma50 * 0.99:
        return False, 0.0, f"Current price ₹{cmp_price:.2f} broke below 50 SMA ₹{sma50:.2f}."

    return True, round(trend_gain * 100.0, 2), None


def _classify_bullish_daily_candle(
    daily_candles: List[list],
    d1_idx: int,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Validates D-1 is a bullish green candle matching:
      - Bullish Engulfing
      - Bullish Harami
      - Strong Green Candle
    Returns (pattern_name, reject_reason).
    """
    if d1_idx < 14:
        return None, "Insufficient Daily bars for ATR and prior candle comparison."

    c_d1 = daily_candles[d1_idx]
    c_d2 = daily_candles[d1_idx - 1]

    o1, h1, l1, cl1 = float(c_d1[1]), float(c_d1[2]), float(c_d1[3]), float(c_d1[4])
    o2, h2, l2, cl2 = float(c_d2[1]), float(c_d2[2]), float(c_d2[3]), float(c_d2[4])

    if cl1 <= o1:
        return None, f"Previous Daily candle ({c_d1[0]}) is NOT a green candle."

    range1 = h1 - l1
    if range1 <= 0:
        return None, "Previous Daily candle has zero price range."

    body1 = cl1 - o1
    body_ratio1 = body1 / range1
    upper_wick1 = max(0.0, h1 - cl1)
    upper_wick_ratio1 = upper_wick1 / range1
    body_pct1 = body1 / max(1e-9, o1)
    daily_atr = atr(daily_candles[:d1_idx + 1], period=14)

    if range1 < max(0.55 * daily_atr, o1 * FIB_DAILY_MIN_BODY_PCT):
        return None, "Previous Daily green candle range is too small/narrow."

    range2 = max(1e-9, h2 - l2)
    body2 = abs(cl2 - o2)
    is_red2 = cl2 < o2

    # 1. Bullish Engulfing: green D-1 body engulfs prior red D-2 body
    if (
        is_red2
        and (o2 - cl2) >= range2 * 0.20
        and o1 <= cl2 * 1.003
        and cl1 >= o2 * 0.998
        and body1 > body2
        and body_ratio1 >= FIB_DAILY_MIN_BODY_RATIO
        and upper_wick_ratio1 <= 0.35
    ):
        return "Bullish Engulfing", None

    # 2. Bullish Harami: strong green D-1 body sits inside sizable prior red D-2 body
    if (
        is_red2
        and (o2 - cl2) >= range2 * 0.35
        and (o2 - cl2) / max(1e-9, o2) >= 0.008
        and o1 >= cl2 * 0.995
        and cl1 <= o2 * 1.005
        and body_ratio1 >= FIB_DAILY_MIN_BODY_RATIO
        and body_pct1 >= 0.006
    ):
        return "Bullish Harami", None

    # 3. Strong Green Candle
    if (
        body_ratio1 >= FIB_DAILY_STRONG_BODY_RATIO
        and upper_wick_ratio1 <= FIB_DAILY_MAX_UPPER_WICK_RATIO
        and (
            body_pct1 >= FIB_DAILY_STRONG_BODY_PCT
            or (range1 >= 0.90 * daily_atr and body_pct1 >= FIB_DAILY_MIN_BODY_PCT)
        )
    ):
        return "Strong Green Candle", None

    return None, (
        f"Previous Daily green candle ({c_d1[0]}, body {body_pct1 * 100:.2f}%, "
        f"body/range {body_ratio1 * 100:.0f}%) is not Engulfing, Bullish Harami, or Strong Green."
    )


def _evaluate_fib_pullback_core(
    symbol: str,
    company: str,
    daily_candles: List[list],
    hourly_candles: List[list],
    exclude_incomplete_bar: bool = True,
    min_price: float = FIB_MIN_PRICE,
    min_avg_vol: int = FIB_MIN_AVG_VOL,
    collect_diagnostics: bool = False,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    diag: List[str] = []

    d0_date, d1_idx, d0_bars_raw, align_err = _resolve_day_alignment(daily_candles, hourly_candles)
    if align_err:
        if collect_diagnostics:
            diag.append(f"❌ {align_err}")
        return None, diag

    now_ist = _current_ist_dt()
    d0_closed_bars = (
        [b for b in d0_bars_raw if _is_1h_bar_closed(str(b[0]), now_ist)]
        if exclude_incomplete_bar
        else list(d0_bars_raw)
    )
    if not d0_closed_bars:
        if collect_diagnostics:
            diag.append(f"❌ No closed 1H candle formed yet on {d0_date} (only closed 1H candles qualify).")
        return None, diag

    cmp_price = float(d0_closed_bars[-1][4])
    if cmp_price < min_price:
        if collect_diagnostics:
            diag.append(f"❌ CMP ₹{cmp_price:.2f} below ₹{min_price:.0f} minimum filter.")
        return None, diag

    recent_daily_slice = daily_candles[max(0, d1_idx - 19):d1_idx + 1]
    recent_daily_vols = [float(c[5]) for c in recent_daily_slice]
    avg_daily_vol = sum(recent_daily_vols) / max(1, len(recent_daily_vols))
    if avg_daily_vol < min_avg_vol:
        if collect_diagnostics:
            diag.append(f"❌ 20D avg volume {int(avg_daily_vol):,} below {min_avg_vol:,}.")
        return None, diag

    avg_daily_turnover = sum(float(c[4]) * float(c[5]) for c in recent_daily_slice) / max(1, len(recent_daily_slice))
    if avg_daily_turnover < MIN_AVG_DAILY_TURNOVER_INR:
        if collect_diagnostics:
            diag.append(
                f"❌ 20D avg turnover ₹{avg_daily_turnover / 1e7:.2f} Cr below "
                f"₹{MIN_AVG_DAILY_TURNOVER_INR / 1e7:.1f} Cr liquidity floor."
            )
        return None, diag

    # 1. Daily uptrend check
    in_uptrend, trend_gain_pct, trend_err = _check_daily_uptrend(daily_candles, d1_idx, cmp_price)
    if not in_uptrend:
        if collect_diagnostics and trend_err:
            diag.append(f"❌ {trend_err}")
        return None, diag
    if collect_diagnostics:
        diag.append(f"✓ Daily Uptrend passed (+{trend_gain_pct:.1f}% advance, Close > 20 SMA > 50 SMA rising).")

    # 2. Previous Daily green bullish candle check + D-1 volume support
    daily_pattern, candle_err = _classify_bullish_daily_candle(daily_candles, d1_idx)
    if not daily_pattern:
        if collect_diagnostics and candle_err:
            diag.append(f"❌ {candle_err}")
        return None, diag

    d1_vol = float(daily_candles[d1_idx][5])
    prior_vols = [float(c[5]) for c in daily_candles[max(0, d1_idx - 20):d1_idx]]
    avg_prior_20_vol = sum(prior_vols) / max(1, len(prior_vols)) if prior_vols else d1_vol
    if d1_vol <= 0 or (avg_prior_20_vol > 0 and d1_vol < (FIB_D1_MIN_VOL_MULT * avg_prior_20_vol)):
        if collect_diagnostics:
            vr = d1_vol / max(1.0, avg_prior_20_vol)
            diag.append(
                f"❌ D-1 bullish daily candle volume {vr:.2f}x below {FIB_D1_MIN_VOL_MULT:.2f}x 20D average."
            )
        return None, diag

    prev_bar = daily_candles[d1_idx]
    prev_date = str(prev_bar[0])[:10]
    p_open, p_high, p_low, p_close = float(prev_bar[1]), float(prev_bar[2]), float(prev_bar[3]), float(prev_bar[4])
    prev_body_pct = round(((p_close - p_open) / max(1e-9, p_open)) * 100.0, 2)
    if collect_diagnostics:
        diag.append(
            f"✓ D-1 Bullish Candle passed: {daily_pattern} on {prev_date} "
            f"(O ₹{p_open:.2f}, H ₹{p_high:.2f}, L ₹{p_low:.2f}, C ₹{p_close:.2f}, +{prev_body_pct:.2f}%)."
        )

    # 3. Fib 50.0% to 61.8% retracement zone of D-1 green candle
    candle_span = p_high - p_low
    fib_50 = round(p_high - FIB_RETRACE_LOW * candle_span, 2)
    fib_618 = round(p_high - FIB_RETRACE_HIGH * candle_span, 2)
    fib_mid = round((fib_50 + fib_618) / 2.0, 2)
    tol = max(p_close * FIB_ZONE_TOL_PCT, candle_span * 0.02)
    zone_hi = fib_50 + tol
    zone_lo = fib_618 - tol

    if collect_diagnostics:
        diag.append(f"• D-1 Fib 50%–61.8% Zone: ₹{fib_618:.2f} (61.8%) to ₹{fib_50:.2f} (50.0%).")

    # 4. Next-day D0 pullback into Fib 50%–61.8% + COMPLETED 1H GREEN candle in the zone
    d0_low = min(float(b[3]) for b in d0_closed_bars)
    if d0_low > zone_hi:
        if collect_diagnostics:
            diag.append(
                f"❌ Market on {d0_date} never pulled back into Fib 50%–61.8% zone "
                f"(Day Low ₹{d0_low:.2f} > Fib 50% ₹{fib_50:.2f})."
            )
        return None, diag

    qualifying_1h_bars: List[Tuple[int, list]] = []
    for idx, b in enumerate(d0_closed_bars):
        bo, bh, bl, bc = float(b[1]), float(b[2]), float(b[3]), float(b[4])
        if bh <= bl or bo <= 0:
            continue
        brng = bh - bl
        bbody = bc - bo
        # Strict closing strong GREEN 1H candle (reject weak bodies & shooting-star upper wicks)
        if bbody <= 0:
            continue
        if (bbody / brng) < FIB_1H_MIN_BODY_RATIO:
            continue
        if (bbody / bo) < FIB_1H_MIN_BODY_PCT:
            continue
        if ((bh - bc) / brng) > FIB_1H_MAX_UPPER_WICK_RATIO:
            continue

        # Must interact with / originate in Fib 50%–61.8% pocket without breaking D-1 low
        if bl > zone_hi:
            continue
        if bc < zone_lo:
            continue
        if bl < p_low * 0.992:
            continue
        if not (bo <= zone_hi + tol or bl >= zone_lo - tol):
            continue
        if bc > p_high * 1.02:
            continue

        qualifying_1h_bars.append((idx, b))

    if not qualifying_1h_bars:
        if collect_diagnostics:
            diag.append(
                f"❌ Price entered Fib area (Day Low ₹{d0_low:.2f}), but NO closed 1H GREEN candle "
                f"formed in Fib 50%–61.8% (₹{fib_618:.2f}–₹{fib_50:.2f}) on {d0_date}."
            )
        return None, diag

    trig_idx, trig_bar = qualifying_1h_bars[-1]
    t_str = str(trig_bar[0])[:16]
    to, th, tl, tc = float(trig_bar[1]), float(trig_bar[2]), float(trig_bar[3]), float(trig_bar[4])

    # Ensure later closed 1H bars on D0 did not invalidate D-1 low
    post_bars = d0_closed_bars[trig_idx:]
    if any(float(b[4]) < p_low * 0.995 for b in post_bars) or cmp_price < fib_618 * 0.99:
        if collect_diagnostics:
            diag.append(
                f"❌ 1H green candle formed at {t_str}, but subsequent price broke below Fib 61.8%/D-1 Low."
            )
        return None, diag

    trig_body_pct = round(((tc - to) / max(1e-9, to)) * 100.0, 2)
    dist_pct = round(((cmp_price - fib_50) / max(1e-9, fib_50)) * 100.0, 2)

    conf_score = 72
    if daily_pattern == "Bullish Engulfing":
        conf_score += 10
    elif daily_pattern == "Bullish Harami":
        conf_score += 8
    else:
        conf_score += 5
    if (tc - to) / max(1e-9, th - tl) >= 0.45:
        conf_score += 6
    if trend_gain_pct >= 12.0:
        conf_score += 5
    if cmp_price >= fib_50:
        conf_score += 4
    conf_score = min(97, conf_score)

    # Chart overlays across D-1 through D0 on 1H bars
    h_prev_bars = [b for b in hourly_candles if str(b[0])[:10] == prev_date]
    line_start_ts = str(h_prev_bars[0][0])[:16] if h_prev_bars else str(d0_closed_bars[0][0])[:16]
    line_end_ts = str(d0_closed_bars[-1][0])[:16]

    markers = [
        {
            "time": t_str,
            "position": "belowBar",
            "color": "#089981",
            "shape": "arrowUp",
            "text": "1H GREEN FIB",
        }
    ]
    if h_prev_bars:
        markers.append({
            "time": str(h_prev_bars[-1][0])[:16],
            "position": "belowBar",
            "color": "#2962ff",
            "shape": "circle",
            "text": daily_pattern.upper(),
        })

    h_closes = [round(float(b[4]), 2) for b in hourly_candles[-12:]]

    if collect_diagnostics:
        diag.append(
            f"✓ Confirmed 1H Green Close at {t_str} (O ₹{to:.2f} -> C ₹{tc:.2f}, +{trig_body_pct:.2f}%) "
            f"inside Fib 50%–61.8% (₹{fib_618:.2f}–₹{fib_50:.2f})."
        )

    return {
        "symbol": symbol,
        "company": company,
        "pattern": daily_pattern,
        "daily_pattern": daily_pattern,
        "timeframe": "1H",
        "status": "Confirmed 1H Fib Green",
        "is_confirmed": True,
        "cmp": round(cmp_price, 2),
        "prev_day_date": prev_date,
        "prev_day_open": round(p_open, 2),
        "prev_day_high": round(p_high, 2),
        "prev_day_low": round(p_low, 2),
        "prev_day_close": round(p_close, 2),
        "prev_body_pct": prev_body_pct,
        "fib_50": fib_50,
        "fib_618": fib_618,
        "fib_mid": fib_mid,
        "resistance_level": fib_50,
        "support_level": fib_618,
        "trigger_time": t_str,
        "trigger_open": round(to, 2),
        "trigger_high": round(th, 2),
        "trigger_low": round(tl, 2),
        "trigger_close": round(tc, 2),
        "trigger_body_pct": trig_body_pct,
        "trend_gain_pct": trend_gain_pct,
        "distance_pct": dist_pct,
        "abs_distance": round(abs(dist_pct), 2),
        "confidence": conf_score,
        "breakout_date": t_str,
        "pattern_end_date": d0_date,
        "upper_line_points": [
            {"time": line_start_ts, "value": fib_50},
            {"time": line_end_ts, "value": fib_50},
        ],
        "lower_line_points": [
            {"time": line_start_ts, "value": fib_618},
            {"time": line_end_ts, "value": fib_618},
        ],
        "markers": markers,
        "sparkline": h_closes,
    }, diag


def detect_fib_pullback(
    symbol: str,
    company: str,
    daily_candles: List[list],
    hourly_candles: List[list],
    exclude_incomplete_bar: bool = True,
    min_price: float = FIB_MIN_PRICE,
    min_avg_vol: int = FIB_MIN_AVG_VOL,
) -> Optional[Dict[str, Any]]:
    """Detects qualifying Daily Uptrend + Bullish D-1 Candle -> Next-Day 1H Green Close at Fib 50%–61.8%."""
    setup, _ = _evaluate_fib_pullback_core(
        symbol=symbol,
        company=company,
        daily_candles=daily_candles,
        hourly_candles=hourly_candles,
        exclude_incomplete_bar=exclude_incomplete_bar,
        min_price=min_price,
        min_avg_vol=min_avg_vol,
        collect_diagnostics=False,
    )
    return setup


def get_fib_pullback_debug(
    symbol: str,
    company: str,
    daily_candles: List[list],
    hourly_candles: List[list],
    exclude_incomplete_bar: bool = True,
) -> Dict[str, Any]:
    """Returns rule-by-rule diagnostics and reject reasons for Bullish Fib 50%–61.8% (1H)."""
    setup, reasons = _evaluate_fib_pullback_core(
        symbol=symbol,
        company=company,
        daily_candles=daily_candles,
        hourly_candles=hourly_candles,
        exclude_incomplete_bar=exclude_incomplete_bar,
        collect_diagnostics=True,
    )
    return {
        "symbol": symbol,
        "company": company,
        "strategy": "Bullish Fib 50%–61.8% (Daily + 1H Green Close)",
        "bars_analyzed": len(hourly_candles) if hourly_candles else 0,
        "qualified": setup is not None,
        "setup": setup,
        "reject_reasons": reasons if reasons else ["Evaluation complete."],
    }
