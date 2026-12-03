"""
patterns package — Geometry, Symmetrical Triangle, Cup & Handle, Pole & Flag, Liquidity, 52W High & Uptrend Pause
"""

from patterns.config import (
    DIST_MIN,
    DIST_MAX,
    TOLERANCE_PRICE_PCT,
    TOLERANCE_ATR_MULT,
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
    resample_to_4h,
    resample_to_monthly,
)
from patterns.symmetrical_triangle import (
    detect_symmetrical_triangle,
    get_symmetrical_triangle_debug,
)
from patterns.cup_and_handle import (
    detect_cup_and_handle,
    get_cup_and_handle_debug,
)
from patterns.pole_and_flag import (
    detect_pole_and_flag,
    get_pole_and_flag_debug,
)
from patterns.trendline_breakout import (
    detect_trendline_breakout,
    get_trendline_breakout_debug,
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
from patterns.fib_pullback import (
    detect_fib_pullback,
    get_fib_pullback_debug,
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
    "resample_to_4h",
    "resample_to_monthly",
    "detect_symmetrical_triangle",
    "get_symmetrical_triangle_debug",
    "detect_cup_and_handle",
    "get_cup_and_handle_debug",
    "detect_pole_and_flag",
    "get_pole_and_flag_debug",
    "detect_trendline_breakout",
    "get_trendline_breakout_debug",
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
    "detect_fib_pullback",
    "get_fib_pullback_debug",
    "detect_uptrend_pause",
    "get_uptrend_pause_debug",
]
