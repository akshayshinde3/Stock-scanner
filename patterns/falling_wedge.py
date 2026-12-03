"""
patterns/falling_wedge.py — StockEdge-Grade Falling Wedge Detector
==================================================================
Detects high-conviction, limited Falling Wedge Breakouts, Retests, and
Near-to-Breakout coils across Daily (24–185 bars) & Weekly (12–95 bars):
  - Upper resistance slopes steeply downward (<= -0.08%/bar, R² >= 0.50)
  - Lower support slopes gently downward or flat (converging <= 66% width)
  - Strong green volume breakout (>= 1.25x) or tight coiling right at breakout
  - Emits mint-green shaded `triangle_overlay` matching StockEdge paid charts.
"""

from typing import Optional, Dict, Any
from patterns.config import (
    DEFAULT_PIVOT_WINDOW,
    FW_MIN_DAILY_BARS,
    FW_MAX_DAILY_BARS,
    FW_MIN_WEEKLY_BARS,
    FW_MAX_WEEKLY_BARS,
    FW_RES_SLOPE_NORM_MIN,
    FW_RES_SLOPE_NORM_MAX,
    FW_SUP_SLOPE_NORM_MIN,
    FW_SUP_SLOPE_NORM_MAX,
    FW_MIN_SLOPE_CONV_DIFF,
    FW_MIN_R2,
    FW_MIN_BASE_HEIGHT_PCT,
    FW_MAX_BASE_HEIGHT_PCT,
    FW_MIN_END_HEIGHT_RATIO,
    FW_MAX_END_HEIGHT_RATIO,
    FW_RANGE_CONTRACTION_MAX,
    FW_BREAKOUT_PRICE_BUFFER,
    FW_BREAKOUT_VOL_MULT,
    FW_MAX_CHASE_PCT,
    FW_RETEST_LOOKBACK_MIN,
    FW_RETEST_LOOKBACK_MAX,
    FW_FORMING_BAND_PCT,
    FW_FORMING_MIN_CONFIDENCE,
    FW_STOP_ATR_MULT,
    FW_MIN_RR,
)
from patterns._descending_pattern import (
    detect_descending_pattern,
    get_descending_pattern_debug,
)

_FALLING_WEDGE_CFG: Dict[str, Any] = {
    "kind": "falling_wedge",
    "pattern_name": "Falling Wedge",
    "fill_color": "rgba(8, 153, 129, 0.14)",
    "stroke_color": "#089981",
    "min_daily_bars": FW_MIN_DAILY_BARS,
    "max_daily_bars": FW_MAX_DAILY_BARS,
    "min_weekly_bars": FW_MIN_WEEKLY_BARS,
    "max_weekly_bars": FW_MAX_WEEKLY_BARS,
    "res_slope_min": FW_RES_SLOPE_NORM_MIN,
    "res_slope_max": FW_RES_SLOPE_NORM_MAX,
    "sup_slope_min": FW_SUP_SLOPE_NORM_MIN,
    "sup_slope_max": FW_SUP_SLOPE_NORM_MAX,
    "min_slope_conv_diff": FW_MIN_SLOPE_CONV_DIFF,
    "min_r2": FW_MIN_R2,
    "min_base_height_pct": FW_MIN_BASE_HEIGHT_PCT,
    "max_base_height_pct": FW_MAX_BASE_HEIGHT_PCT,
    "min_width_ratio": FW_MIN_END_HEIGHT_RATIO,
    "max_width_ratio": FW_MAX_END_HEIGHT_RATIO,
    "range_contraction_max": FW_RANGE_CONTRACTION_MAX,
    "bo_buffer": FW_BREAKOUT_PRICE_BUFFER,
    "bo_vol_mult": FW_BREAKOUT_VOL_MULT,
    "max_chase_pct": FW_MAX_CHASE_PCT,
    "retest_lookback_min": FW_RETEST_LOOKBACK_MIN,
    "retest_lookback_max": FW_RETEST_LOOKBACK_MAX,
    "forming_band_pct": FW_FORMING_BAND_PCT,
    "forming_min_conf": FW_FORMING_MIN_CONFIDENCE,
    "min_pos_in_box": 0.55,
    "stop_atr_mult": FW_STOP_ATR_MULT,
    "min_rr": FW_MIN_RR,
}


def detect_falling_wedge(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    pivot_window: int = DEFAULT_PIVOT_WINDOW,
    collect_diagnostics: bool = False,
) -> Any:
    """Detects high-conviction StockEdge Falling Wedge Breakouts & Near-Breakout setups."""
    return detect_descending_pattern(
        symbol=symbol,
        company=company,
        candles=candles,
        cfg=_FALLING_WEDGE_CFG,
        timeframe=timeframe,
        pivot_window=pivot_window,
        collect_diagnostics=collect_diagnostics,
    )


def get_falling_wedge_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Debug diagnostics helper for /api/debug/<symbol>?strategy=falling_wedge."""
    return get_descending_pattern_debug(
        symbol=symbol,
        company=company,
        candles=candles,
        cfg=_FALLING_WEDGE_CFG,
        timeframe=timeframe,
    )
