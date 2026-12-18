"""
patterns package — Shared Geometry, Triangles, Wedges, Channels & Pole & Flag
"""

from patterns.config import (
    DIST_MIN,
    DIST_MAX,
    TOLERANCE_PRICE_PCT,
    TOLERANCE_ATR_MULT,
)
from patterns.geometry import (
    atr,
    atr_series,
    confirmed_pivots,
    merge_multiscale_pivots,
    fit_line_through_pivots,
    touches_on_line,
    select_boundary_pivots,
    line_value,
    compute_tolerance,
    resample_to_weekly,
    merge_daily_and_weekly_delta,
    current_ist_dt,
    is_nse_trading_day,
    latest_nse_trading_date,
    adjusted_bar_volume,
    robust_avg_volume,
    get_prev_day_volume,
    compute_avg_daily_volume,
    passes_basic_liquidity,
    nearest_overhead_supply,
    compute_market_context,
    compute_nifty_regime,
)
from patterns.ascending_triangle import (
    detect_ascending_triangle,
    get_ascending_triangle_debug,
)
from patterns.symmetrical_triangle import (
    detect_symmetrical_triangle,
    get_symmetrical_triangle_debug,
)
from patterns.falling_wedge import (
    detect_falling_wedge,
    get_falling_wedge_debug,
)
from patterns.downward_channel import (
    detect_downward_channel,
    get_downward_channel_debug,
)
from patterns.pole_and_flag import (
    detect_pole_and_flag,
    get_pole_and_flag_debug,
)

__all__ = [
    "DIST_MIN",
    "DIST_MAX",
    "TOLERANCE_PRICE_PCT",
    "TOLERANCE_ATR_MULT",
    "atr",
    "atr_series",
    "confirmed_pivots",
    "merge_multiscale_pivots",
    "fit_line_through_pivots",
    "touches_on_line",
    "select_boundary_pivots",
    "line_value",
    "compute_tolerance",
    "resample_to_weekly",
    "merge_daily_and_weekly_delta",
    "current_ist_dt",
    "is_nse_trading_day",
    "latest_nse_trading_date",
    "adjusted_bar_volume",
    "robust_avg_volume",
    "get_prev_day_volume",
    "compute_avg_daily_volume",
    "passes_basic_liquidity",
    "nearest_overhead_supply",
    "compute_market_context",
    "compute_nifty_regime",
    "detect_ascending_triangle",
    "get_ascending_triangle_debug",
    "detect_symmetrical_triangle",
    "get_symmetrical_triangle_debug",
    "detect_falling_wedge",
    "get_falling_wedge_debug",
    "detect_downward_channel",
    "get_downward_channel_debug",
    "detect_pole_and_flag",
    "get_pole_and_flag_debug",
]
