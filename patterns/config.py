"""
patterns/config.py — Central Configuration and Named Constants
==============================================================
All tolerances, ratios, thresholds, and filter parameters for:
  - 44 MA Scanner (Chartink PMPatil + strict pullback)
  - Shared Geometry Engine
  - Ascending Triangle
  - Symmetrical Triangle
  - Falling Wedge
  - Downward Channel
  - Pole and Flag
"""

# ═══════════════════════════════════════════════════════════════════════════
# 1. 44 MA SCANNER CONSTANTS (Chartink "swing-trade-by-pmpatil")
# ═══════════════════════════════════════════════════════════════════════════
# Fixed distance band: stock qualifies inside DIST_MIN <= Distance % <= DIST_MAX
DIST_MIN = -1.0  # -1.0% (Near below support band)
DIST_MAX = 3.0   # +3.0% (Clearance band: -1.0% to +3.0% only)
MA_PERIOD = 44
MA_RISING_BARS = 1            # 44 MA strictly rising
MA44_PULLBACK_HIGH_SMA = True # Chartink rule 3: Low < SMA(High, 44) pullback into MA zone
MA44_CLOSE_ABOVE_SMA = True   # Chartink rule 4: Close > SMA(Close, 44)
MA44_GREEN_CANDLE = True      # Chartink rule 5: Close > Open

# Shared NSE Universe Liquidity & Tradeability Thresholds
MIN_SCAN_PRICE = 30.0                      # Exclude sub-₹30 micro/penny counters
MIN_AVG_DAILY_TURNOVER_INR = 20_000_000.0  # ₹2.0 Crore 20D avg daily traded value
MIN_ACTIVE_VOL_BARS_RATIO = 0.85           # >= 85% active non-zero volume sessions
MAX_BREAKOUT_GAP_OPEN_PCT = 0.040          # Reject > 4.0% gap-up exhaustion above trigger

# Shared Breakout Candle Quality Thresholds
BREAKOUT_MIN_BODY_RATIO = 0.42             # Minimum (Close - Open) / (High - Low)
BREAKOUT_MIN_CLOSE_POS = 0.60              # Close in top 40% of bar (curbs bull-trap wicks)

# 44 MA Quality & Prev Strong Green Thresholds
MA44_MIN_CLOSE_POS = 0.35                  # Reject extreme shooting stars on bounce bar
MA44_PREV_STRONG_MAX_DIST_PCT = 6.0        # Cap Prev Strong Green extension above 44 MA

# NSE Weekday Market Holidays (YYYY-MM-DD) — prevents stale-cache re-fetches & bad intraday vol scaling
NSE_MARKET_HOLIDAYS = frozenset({
    "2025-01-26", "2025-02-26", "2025-03-14", "2025-03-31", "2025-04-10",
    "2025-04-14", "2025-04-18", "2025-05-01", "2025-08-15", "2025-08-27",
    "2025-10-02", "2025-10-21", "2025-10-22", "2025-11-05", "2025-12-25",
    "2026-01-15", "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26",
    "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24",
    "2026-12-25",
})

# ═══════════════════════════════════════════════════════════════════════════
# 2. SHARED GEOMETRY CONSTANTS
# ═══════════════════════════════════════════════════════════════════════════
DEFAULT_PIVOT_WINDOW = 2
DEFAULT_MIN_SEPARATION = 3
ATR_PERIOD = 14

# Tolerance definition: max(0.6% of price, 0.50 * ATR)
TOLERANCE_PRICE_PCT = 0.006   # 0.6%
TOLERANCE_ATR_MULT = 0.50     # 0.50 * ATR

# ═══════════════════════════════════════════════════════════════════════════
# 3. ASCENDING TRIANGLE CONSTANTS (StockEdge Quality + Tight Breakout)
# ═══════════════════════════════════════════════════════════════════════════
ASC_MIN_DAILY_BARS = 20
ASC_MAX_DAILY_BARS = 190          # Supports both 6M coils & ~9M multi-month bases (e.g. MCX)
ASC_MIN_WEEKLY_BARS = 12
ASC_MAX_WEEKLY_BARS = 95

# Prior trend thresholds
ASC_PRIOR_LOOKBACK_DAILY = 40
ASC_PRIOR_RALLY_LOOKBACK_DAILY = 60
ASC_PRIOR_RALLY_MIN_DAILY = 0.08  # 8%
ASC_PRIOR_RALLY_LOOKBACK_WEEKLY = 20
ASC_PRIOR_RALLY_MIN_WEEKLY = 0.12 # 12%

# Resistance flatness: slope within ±0.055% per bar normalized (disjoint from Symmetrical <= -0.04%)
ASC_RES_MAX_SLOPE_NORM = 0.00055

# Rising support: positive slope at least +0.05% per bar normalized, R² >= 0.55
ASC_SUP_MIN_SLOPE_NORM = 0.0005  # +0.05% per bar
ASC_SUP_MIN_R2 = 0.55
ASC_MIN_PIVOT_SEPARATION = 3

# Triangle height at start >= 3.5% of price & strong narrowing before breakout
ASC_MIN_HEIGHT_PCT = 0.035
ASC_MAX_END_HEIGHT_RATIO = 0.60   # Triangle must compress to <= 60% of initial height

# Apex: lines converge near or within 35 bars after pattern end
ASC_APEX_MIN_BARS = -2
ASC_APEX_MAX_BARS = 35

# Status & Breakout parameters (limited, high-conviction breakouts & near-breakouts)
ASC_BREAKOUT_PRICE_BUFFER = 0.002 # Close > Resistance * (1 + 0.2%)
ASC_BREAKOUT_VOL_MULT = 1.30      # Volume >= 1.30 * 20-bar avg volume
ASC_MAX_CHASE_PCT = 0.050         # Close <= Resistance * 1.05 (avoid chasing extended bars)
ASC_RETEST_LOOKBACK_MIN = 2
ASC_RETEST_LOOKBACK_MAX = 8
ASC_FORMING_BAND_PCT = 0.022      # Tight "Near to Breakout" within 2.2% below resistance
ASC_FORMING_MIN_CONFIDENCE = 79   # High-quality gate for forming watchlist

# ═══════════════════════════════════════════════════════════════════════════
# 4. SYMMETRICAL TRIANGLE CONSTANTS (StockEdge Quality + Tight Breakout)
# ═══════════════════════════════════════════════════════════════════════════
SYM_MIN_DAILY_BARS = 20
SYM_MAX_DAILY_BARS = 165          # Covers both 6M tight coils & 1Y wedges (e.g. CHOICEIN)
SYM_MIN_WEEKLY_BARS = 12
SYM_MAX_WEEKLY_BARS = 95

# Slopes
SYM_RES_MAX_SLOPE_NORM = -0.0004  # <= -0.04% per bar (descending)
SYM_SUP_MIN_SLOPE_NORM = 0.0004   # >= +0.04% per bar (ascending)
SYM_MIN_R2 = 0.55

# Apex bounds: breakout / approaching occurs well into convergence zone
SYM_APEX_PROGRESS_MIN = 0.45
SYM_APEX_PROGRESS_MAX = 0.96
SYM_MAX_END_HEIGHT_RATIO = 0.58   # Triangle height must squeeze to <= 58% of start height

# Contraction & dry-up measured across the coil before breakout bars
SYM_RANGE_CONTRACTION_MAX = 0.85  # Last third coil range <= 85% of first third
SYM_VOLUME_DRYUP_MAX = 0.95       # Coil late volume < 95% of early volume

# Base height >= 4.5% of price
SYM_MIN_BASE_HEIGHT_PCT = 0.045

# Status & Breakout parameters (limited, high-conviction breakouts & near-breakouts)
SYM_BREAKOUT_PRICE_BUFFER = 0.002 # Close > Upper line * (1 + 0.2%)
SYM_BREAKOUT_VOL_MULT = 1.30      # Volume >= 1.30 * robust 20-bar avg volume
SYM_MAX_CHASE_PCT = 0.050         # Close <= Upper line * 1.05
SYM_RETEST_LOOKBACK_MIN = 2
SYM_RETEST_LOOKBACK_MAX = 8
SYM_FORMING_BAND_PCT = 0.020      # Tight "Near to Breakout" within 2.0% below upper line
SYM_FORMING_MIN_CONFIDENCE = 80   # High-quality gate for forming watchlist

# ═══════════════════════════════════════════════════════════════════════════
# 5. POLE AND FLAG CONSTANTS
# ═══════════════════════════════════════════════════════════════════════════
# Daily parameters
FLAG_DAILY_POLE_MIN_RISE = 0.10    # >= 10% rise
FLAG_DAILY_POLE_MIN_BARS = 2
FLAG_DAILY_POLE_MAX_BARS = 10
FLAG_POLE_GREEN_RATIO = 0.60       # >= 60% green bars
FLAG_POLE_VOL_MULT = 1.30          # Volume >= 1.3 * 20-bar avg before pole
FLAG_POLE_MIN_ATR_MULT = 2.60      # Pole height >= 2.6 * ATR (filters volatile drift noise)

FLAG_DAILY_FLAG_MIN_BARS = 5
FLAG_DAILY_FLAG_MAX_BARS = 20
FLAG_MAX_RETRACE = 0.50            # Flag body retrace <= 50% of pole
FLAG_MAX_WICK_RETRACE = 0.65       # Flag extreme wick retrace <= 65% of pole

# Flag shape: parallel downward or flat horizontal channel (no rising bear wedges)
FLAG_SLOPE_NORM_MIN = -0.008       # -0.8% per bar
FLAG_SLOPE_NORM_MAX = 0.0001       # <= +0.01% per bar (flat or downward-sloping only)
FLAG_MIN_R2 = 0.40
FLAG_MAX_SLOPE_DIFF_NORM = 0.0012  # Strict parallel check: difference <= 0.12% per bar

FLAG_VOL_CONTRACTION_MAX = 0.85    # Flag consolidation avg vol < 85% of pole avg vol
FLAG_BREAKOUT_PRICE_BUFFER = 0.002 # Close > upper line * 1.002
FLAG_BREAKOUT_VOL_MULT = 1.30      # Volume >= 1.3 * robust 20-bar avg
FLAG_MAX_CHASE_PCT = 0.03          # Close <= upper line * 1.03
FLAG_RETEST_LOOKBACK_MIN = 2
FLAG_RETEST_LOOKBACK_MAX = 8
FLAG_FORMING_BAND_PCT = 0.020      # Within 2% below upper flag line
FLAG_FORMING_MIN_CONFIDENCE = 78   # Quality gate for Pole & Flag Forming watchlist

# Weekly parameters
FLAG_WEEKLY_POLE_MIN_RISE = 0.15   # >= 15% rise
FLAG_WEEKLY_POLE_MIN_BARS = 2
FLAG_WEEKLY_POLE_MAX_BARS = 8
FLAG_WEEKLY_FLAG_MIN_BARS = 3
FLAG_WEEKLY_FLAG_MAX_BARS = 10

# ═══════════════════════════════════════════════════════════════════════════
# 6. FALLING WEDGE CONSTANTS (StockEdge Mint-Green Converging Bullish Wedge)
# ═══════════════════════════════════════════════════════════════════════════
FW_MIN_DAILY_BARS = 24
FW_MAX_DAILY_BARS = 185                     # Covers 6M coils (BLS) to 1Y wedges (EMAMILTD)
FW_MIN_WEEKLY_BARS = 12
FW_MAX_WEEKLY_BARS = 95

FW_RES_SLOPE_NORM_MIN = -0.0085             # Steepest upper descending wall (-0.85% / bar)
FW_RES_SLOPE_NORM_MAX = -0.0008             # Minimum upper downward slope (-0.08% / bar)
FW_SUP_SLOPE_NORM_MIN = -0.0045             # Lower support downward slope bound
FW_SUP_SLOPE_NORM_MAX = -0.00018            # Strictly descending lower wall (excludes flat Descending Triangles)
FW_MIN_SLOPE_CONV_DIFF = 0.0007             # Lower slope must exceed upper slope by >= +0.07%/bar
FW_MIN_R2 = 0.50

FW_MIN_BASE_HEIGHT_PCT = 0.055              # Minimum 5.5% initial wedge height at left border
FW_MAX_BASE_HEIGHT_PCT = 0.40               # Exclude chaotic multi-year collapses
FW_MIN_END_HEIGHT_RATIO = 0.18              # Must not collapse past 18% width
FW_MAX_END_HEIGHT_RATIO = 0.66              # Must clearly converge <= 66% of initial height
FW_RANGE_CONTRACTION_MAX = 0.90             # Late wedge volatility narrowing vs early wedge

FW_BREAKOUT_PRICE_BUFFER = 0.002            # Close > upper line * 1.002
FW_BREAKOUT_VOL_MULT = 1.30                 # Volume >= 1.30x robust 20-bar avg
FW_MAX_CHASE_PCT = 0.055                    # Max +5.5% extension above breakout line
FW_RETEST_LOOKBACK_MIN = 2
FW_RETEST_LOOKBACK_MAX = 10
FW_FORMING_BAND_PCT = 0.022                 # Near to Breakout within -2.2% below upper wall
FW_FORMING_MIN_CONFIDENCE = 79              # Strictly limited high-conviction forming list

# ═══════════════════════════════════════════════════════════════════════════
# 7. DOWNWARD CHANNEL CONSTANTS (StockEdge Purple Parallel Falling Channel)
# ═══════════════════════════════════════════════════════════════════════════
DC_MIN_DAILY_BARS = 26
DC_MAX_DAILY_BARS = 200                     # Covers 6M (GVT&D, NETWEB) to 2Y (BALKRISIND, POWERINDIA)
DC_MIN_WEEKLY_BARS = 12
DC_MAX_WEEKLY_BARS = 100

DC_RES_SLOPE_NORM_MIN = -0.0080             # Upper parallel channel wall steepest slope
DC_RES_SLOPE_NORM_MAX = -0.0005             # Upper parallel channel wall min downward slope
DC_SUP_SLOPE_NORM_MIN = -0.0085             # Lower parallel channel wall steepest slope
DC_SUP_SLOPE_NORM_MAX = -0.0004             # Lower parallel channel wall min downward slope
DC_MAX_SLOPE_DIFF_ABS = 0.0014              # Parallelism tolerance between upper & lower slope
DC_MIN_R2 = 0.50

DC_MIN_BASE_HEIGHT_PCT = 0.065              # Minimum 6.5% channel width (distinct from tight flags)
DC_MAX_BASE_HEIGHT_PCT = 0.36               # Reject chaotic wild channels
DC_MIN_WIDTH_RATIO = 0.68                   # Disjoint from Falling Wedge (<= 0.66): stays parallel
DC_MAX_WIDTH_RATIO = 1.28                   # Prevents diverging broadening megaphones

DC_BREAKOUT_PRICE_BUFFER = 0.002            # Close > upper channel * 1.002
DC_BREAKOUT_VOL_MULT = 1.30                 # Volume >= 1.30x robust 20-bar avg
DC_MAX_CHASE_PCT = 0.055                    # Max +5.5% extension above breakout line
DC_RETEST_LOOKBACK_MIN = 2
DC_RETEST_LOOKBACK_MAX = 10
DC_FORMING_BAND_PCT = 0.024                 # Near to Breakout within -2.4% below upper channel
DC_FORMING_MIN_CONFIDENCE = 79              # Strictly limited high-conviction forming list

# ═══════════════════════════════════════════════════════════════════════════
# 8. MID-CAP & SMALL-CAP UNIVERSE ELIGIBILITY CONSTANTS
# ═══════════════════════════════════════════════════════════════════════════
MIN_ELIGIBLE_MARKET_CAP_CR = 1000.0         # Strictly > ₹1,000 Crore
MIN_ELIGIBLE_AVG_DAILY_VOL = 100_000        # Strictly > 1,00,000 shares (20D avg)
SEBI_LARGECAP_MAX_RANK = 100                # SEBI Rank 1–100: Large-Cap
SEBI_MIDCAP_MAX_RANK = 250                  # SEBI Rank 101–250: Mid-Cap; 251+: Small-Cap
