"""
patterns package — Geometry, Ascending Triangle, Symmetrical Triangle, Pole & Flag
"""

from patterns.config import (
    DIST_MIN,
    DIST_MAX,
    TOLERANCE_PRICE_PCT,
    TOLERANCE_ATR_MULT,
    ASC_MIN_RR,
    SYM_MIN_RR,
    FLAG_MIN_RR,
)
from patterns.geometry import (
    atr,
    atr_series,
    confirmed_pivots,
    fit_line_through_pivots,
    touches_on_line,
    line_value,
    compute_tolerance,
    resample_to_weekly,
)
from patterns.ascending_triangle import (
    detect_ascending_triangle,
    get_ascending_triangle_debug,
)
from patterns.symmetrical_triangle import (
    detect_symmetrical_triangle,
    get_symmetrical_triangle_debug,
)
from patterns.pole_and_flag import (
    detect_pole_and_flag,
    get_pole_and_flag_debug,
)
from patterns.liquidity import (
    PRESETUP_STATUSES,
    passes_liquidity_filter,
    identify_liquidity_levels,
    detect_descending_trendline_liquidity,
    detect_bullish_liquidity_sweeps,
    detect_bullish_displacement_and_mss,
    detect_bullish_fvgs,
    analyze_htf_context,
    analyze_range_liquidity,
    select_bullish_target,
    detect_liquidity_setup,
    get_liquidity_debug,
)
from patterns.liquidity_signals import LiquiditySignalManager
from patterns.high_52w import (
    detect_high_52w,
    get_high_52w_debug,
)
from patterns.range_breakout import (
    detect_range_breakout,
    get_range_breakout_debug,
)
from patterns.uptrend_pause import (
    detect_uptrend_pause,
    get_uptrend_pause_debug,
)

__all__ = [
    "DIST_MIN",
    "DIST_MAX",
    "TOLERANCE_PRICE_PCT",
    "TOLERANCE_ATR_MULT",
    "ASC_MIN_RR",
    "SYM_MIN_RR",
    "FLAG_MIN_RR",
    "atr",
    "atr_series",
    "confirmed_pivots",
    "fit_line_through_pivots",
    "touches_on_line",
    "line_value",
    "compute_tolerance",
    "resample_to_weekly",
    "resample_to_monthly",
    "detect_ascending_triangle",
    "get_ascending_triangle_debug",
    "detect_symmetrical_triangle",
    "get_symmetrical_triangle_debug",
    "detect_pole_and_flag",
    "get_pole_and_flag_debug",
    "PRESETUP_STATUSES",
    "passes_liquidity_filter",
    "identify_liquidity_levels",
    "detect_descending_trendline_liquidity",
    "detect_bullish_liquidity_sweeps",
    "detect_bullish_displacement_and_mss",
    "detect_bullish_fvgs",
    "analyze_htf_context",
    "analyze_range_liquidity",
    "select_bullish_target",
    "detect_liquidity_setup",
    "get_liquidity_debug",
    "LiquiditySignalManager",
    "detect_high_52w",
    "get_high_52w_debug",
    "detect_range_breakout",
    "get_range_breakout_debug",
    "detect_uptrend_pause",
    "get_uptrend_pause_debug",
]
