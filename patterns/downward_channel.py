"""
patterns/downward_channel.py — StockEdge-Grade Downward Channel Detector
========================================================================
Detects high-conviction, limited Downward / Falling Channel Breakouts,
Retests, and Near-to-Breakout tests across Daily (26–200 bars) & Weekly (12–100):
  - Upper resistance & lower support slope downward roughly in parallel
  - Width preserved (0.68–1.28 ratio) across alternating swing highs/lows
  - Strong green volume breakout (>= 1.25x) above upper wall or near-breakout coil
  - Emits purple shaded `triangle_overlay` matching StockEdge paid charts.
"""

from typing import Optional, Dict, Any
from patterns.config import (
    DEFAULT_PIVOT_WINDOW,
    DC_MIN_DAILY_BARS,
    DC_MAX_DAILY_BARS,
    DC_MIN_WEEKLY_BARS,
    DC_MAX_WEEKLY_BARS,
    DC_RES_SLOPE_NORM_MIN,
    DC_RES_SLOPE_NORM_MAX,
    DC_SUP_SLOPE_NORM_MIN,
    DC_SUP_SLOPE_NORM_MAX,
    DC_MAX_SLOPE_DIFF_ABS,
    DC_MIN_R2,
    DC_MIN_BASE_HEIGHT_PCT,
    DC_MAX_BASE_HEIGHT_PCT,
    DC_MIN_WIDTH_RATIO,
    DC_MAX_WIDTH_RATIO,
    DC_BREAKOUT_PRICE_BUFFER,
    DC_BREAKOUT_VOL_MULT,
    DC_MAX_CHASE_PCT,
    DC_RETEST_LOOKBACK_MIN,
    DC_RETEST_LOOKBACK_MAX,
    DC_FORMING_BAND_PCT,
    DC_FORMING_MIN_CONFIDENCE,
    DC_STOP_ATR_MULT,
    DC_MIN_RR,
)
from patterns._descending_pattern import (
    detect_descending_pattern,
    get_descending_pattern_debug,
)

_DOWNWARD_CHANNEL_CFG: Dict[str, Any] = {
    "kind": "downward_channel",
    "pattern_name": "Downward Channel",
    "fill_color": "rgba(139, 92, 246, 0.14)",
    "stroke_color": "#7e57c2",
    "min_daily_bars": DC_MIN_DAILY_BARS,
    "max_daily_bars": DC_MAX_DAILY_BARS,
    "min_weekly_bars": DC_MIN_WEEKLY_BARS,
    "max_weekly_bars": DC_MAX_WEEKLY_BARS,
    "res_slope_min": DC_RES_SLOPE_NORM_MIN,
    "res_slope_max": DC_RES_SLOPE_NORM_MAX,
    "sup_slope_min": DC_SUP_SLOPE_NORM_MIN,
    "sup_slope_max": DC_SUP_SLOPE_NORM_MAX,
    "max_slope_diff_abs": DC_MAX_SLOPE_DIFF_ABS,
    "min_r2": DC_MIN_R2,
    "min_base_height_pct": DC_MIN_BASE_HEIGHT_PCT,
    "max_base_height_pct": DC_MAX_BASE_HEIGHT_PCT,
    "min_width_ratio": DC_MIN_WIDTH_RATIO,
    "max_width_ratio": DC_MAX_WIDTH_RATIO,
    "bo_buffer": DC_BREAKOUT_PRICE_BUFFER,
    "bo_vol_mult": DC_BREAKOUT_VOL_MULT,
    "max_chase_pct": DC_MAX_CHASE_PCT,
    "retest_lookback_min": DC_RETEST_LOOKBACK_MIN,
    "retest_lookback_max": DC_RETEST_LOOKBACK_MAX,
    "forming_band_pct": DC_FORMING_BAND_PCT,
    "forming_min_conf": DC_FORMING_MIN_CONFIDENCE,
    "min_pos_in_box": 0.60,
    "stop_atr_mult": DC_STOP_ATR_MULT,
    "min_rr": DC_MIN_RR,
}


def detect_downward_channel(
    symbol: str,
    company: str,
    candles: list,
    timeframe: str = "daily",
    pivot_window: int = DEFAULT_PIVOT_WINDOW,
    collect_diagnostics: bool = False,
) -> Any:
    """Detects high-conviction StockEdge Downward Channel Breakouts & Near-Breakout setups."""
    return detect_descending_pattern(
        symbol=symbol,
        company=company,
        candles=candles,
        cfg=_DOWNWARD_CHANNEL_CFG,
        timeframe=timeframe,
        pivot_window=pivot_window,
        collect_diagnostics=collect_diagnostics,
    )


def get_downward_channel_debug(
    symbol: str, company: str, candles: list, timeframe: str = "daily"
) -> Dict[str, Any]:
    """Debug diagnostics helper for /api/debug/<symbol>?strategy=downward_channel."""
    return get_descending_pattern_debug(
        symbol=symbol,
        company=company,
        candles=candles,
        cfg=_DOWNWARD_CHANNEL_CFG,
        timeframe=timeframe,
    )
