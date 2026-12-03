"""
patterns/config.py — Central Configuration and Named Constants
==============================================================
All tolerances, ratios, thresholds, and filter parameters for:
  - Shared Geometry Engine
  - Ascending Triangle
  - Symmetrical Triangle
  - Pole and Flag
  - 44 MA Scanner
"""

# ═══════════════════════════════════════════════════════════════════════════
# 1. 44 MA SCANNER CONSTANTS (Chartink "swing-trade-by-pmpatil")
# ═══════════════════════════════════════════════════════════════════════════
# Fixed distance band: stock qualifies inside DIST_MIN <= Distance % <= DIST_MAX
DIST_MIN = -1.0  # -1.0% (Near below support band)
DIST_MAX = 3.0   # +3.0% (Clearance band: -1.0% to +3.0% only)
MA_PERIOD = 44
MA_RISING_BARS = 1  # 44 MA rising: today's MA44 > yesterday's MA44 (strictly rising slope)
MA44_PULLBACK_HIGH_SMA = True  # Chartink rule 3: Daily Low < Daily SMA(Daily High, 44)
MA44_CLOSE_ABOVE_SMA = True   # Chartink rule 4: Daily Close > Daily SMA(Daily Close, 44)
MA44_GREEN_CANDLE = True      # Chartink rule 5: Daily Close > Daily Open

# Shared NSE Universe Liquidity & Tradeability Thresholds
MIN_SCAN_PRICE = 30.0                      # Exclude sub-₹30 micro/penny counters
MIN_AVG_DAILY_TURNOVER_INR = 20_000_000.0  # ₹2.0 Crore 20D avg daily traded value
MIN_ACTIVE_VOL_BARS_RATIO = 0.85           # >= 85% active non-zero volume sessions
MAX_BREAKOUT_GAP_OPEN_PCT = 0.045          # Reject > 4.5% gap-up exhaustion above trigger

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

# Resistance flatness: slope within ±0.08% per bar normalized
ASC_RES_MAX_SLOPE_NORM = 0.0008  # 0.08% per bar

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
ASC_MAX_CHASE_PCT = 0.060         # Close <= Resistance * 1.06 (no chasing runaway tops)
ASC_RETEST_LOOKBACK_MIN = 2
ASC_RETEST_LOOKBACK_MAX = 8
ASC_FORMING_BAND_PCT = 0.022      # Tight "Near to Breakout" within 2.2% below resistance
ASC_FORMING_MIN_CONFIDENCE = 79   # High-quality gate for forming watchlist

# Risk & Targets
ASC_STOP_ATR_MULT = 0.5           # 0.5 * ATR buffer on stop-loss
ASC_MIN_RR = 2.0                  # Minimum 1:2.0 Risk-to-Reward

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
SYM_BREAKOUT_VOL_MULT = 1.25      # Volume >= 1.25 * 20-bar avg volume
SYM_MAX_CHASE_PCT = 0.060         # Close <= Upper line * 1.06
SYM_RETEST_LOOKBACK_MIN = 2
SYM_RETEST_LOOKBACK_MAX = 8
SYM_FORMING_BAND_PCT = 0.020      # Tight "Near to Breakout" within 2.0% below upper line
SYM_FORMING_MIN_CONFIDENCE = 80   # High-quality gate for forming watchlist

# Risk & Targets
SYM_STOP_ATR_MULT = 0.5
SYM_MIN_RR = 2.0                  # Minimum 1:2.0 Risk-to-Reward

# ═══════════════════════════════════════════════════════════════════════════
# 5. POLE AND FLAG CONSTANTS
# ═══════════════════════════════════════════════════════════════════════════
# Daily parameters
FLAG_DAILY_POLE_MIN_RISE = 0.10    # >= 10% rise
FLAG_DAILY_POLE_MIN_BARS = 2
FLAG_DAILY_POLE_MAX_BARS = 10
FLAG_POLE_GREEN_RATIO = 0.60       # >= 60% green bars
FLAG_POLE_VOL_MULT = 1.30          # Volume >= 1.3 * 20-bar avg before pole

FLAG_DAILY_FLAG_MIN_BARS = 5
FLAG_DAILY_FLAG_MAX_BARS = 20
FLAG_MAX_RETRACE = 0.50            # Flag retrace <= 50% of pole

# Flag shape: parallel downward or flat horizontal channel (no rising bear wedges)
FLAG_SLOPE_NORM_MIN = -0.008       # -0.8% per bar
FLAG_SLOPE_NORM_MAX = 0.0001       # <= +0.01% per bar (flat or downward-sloping only)
FLAG_MIN_R2 = 0.40
FLAG_MAX_SLOPE_DIFF_NORM = 0.0012  # Strict parallel check: difference <= 0.12% per bar

FLAG_VOL_CONTRACTION_MAX = 0.85    # Flag consolidation avg vol < 85% of pole avg vol
FLAG_BREAKOUT_PRICE_BUFFER = 0.002 # Close > upper line * 1.002
FLAG_BREAKOUT_VOL_MULT = 1.30      # Volume >= 1.3 * 20-bar avg
FLAG_MAX_CHASE_PCT = 0.03          # Close <= upper line * 1.03
FLAG_RETEST_LOOKBACK_MIN = 2
FLAG_RETEST_LOOKBACK_MAX = 8
FLAG_FORMING_BAND_PCT = 0.020      # Within 2% below upper flag line
FLAG_MIN_RR = 2.0                  # Minimum 1:2.0 Risk-to-Reward

# Weekly parameters
FLAG_WEEKLY_POLE_MIN_RISE = 0.15   # >= 15% rise
FLAG_WEEKLY_POLE_MIN_BARS = 2
FLAG_WEEKLY_POLE_MAX_BARS = 8
FLAG_WEEKLY_FLAG_MIN_BARS = 3
FLAG_WEEKLY_FLAG_MAX_BARS = 10

# ═══════════════════════════════════════════════════════════════════════════
# 6. LIQUIDITY SCANNER CONSTANTS (Bullish Swing Liquidity + FVG Strategy)
# ═══════════════════════════════════════════════════════════════════════════
# Indian Stock Universe & Liquidity Filter (Scanner-Specific)
LIQ_MIN_PRICE = 50.0                        # ₹50 minimum close price
LIQ_MIN_AVG_TRADED_VALUE_20D = 100_000_000.0  # ₹10 Crore (20-day avg traded value)
LIQ_CONSISTENT_VOL_WINDOW = 20
LIQ_MIN_ACTIVE_VOL_DAYS = 18                # >= 18 of last 20 days with volume > 0
LIQ_MIN_CONSISTENT_VOL_DAYS = 14            # >= 14 of last 20 days >= 15% of 20D avg volume
LIQ_VOL_CONSISTENCY_RATIO = 0.15
LIQ_MAX_ZERO_RANGE_DAYS = 4                 # Exclude frozen/illiquid circuit stocks
LIQ_MIN_1H_BARS = 80                        # Minimum 1H bars (~12 trading sessions)
LIQ_MIN_4H_BARS = 40                        # Minimum 4H bars (~20 trading sessions)
LIQ_MIN_DAILY_BARS = 90
LIQ_MIN_WEEKLY_BARS = 24
LIQ_EXCLUDE_INCOMPLETE_BAR = False          # Set True to drop active intraday daily bar before 15:30 IST

# Liquidity Pool Identification (Pivots & Equal Highs/Lows)
LIQ_LTF_PIVOT_WINDOW = 2
LIQ_LTF_MAJOR_PIVOT_WINDOW = 4
LIQ_HTF_PIVOT_WINDOW = 2
LIQ_PIVOT_MIN_SEPARATION = 3
LIQ_LEVEL_LOOKBACK_LTF = 120
LIQ_LEVEL_LOOKBACK_HTF = 52
LIQ_EQ_TOL_PCT = 0.005                      # 0.50% Equal High/Low clustering band
LIQ_EQ_TOL_ATR_MULT = 0.35
LIQ_EQ_MIN_BAR_GAP = 4
LIQ_EQ_MAX_BAR_GAP = 80

# Liquidity Sweep / Grab & Reclaim
LIQ_SWEEP_LOOKBACK_BARS = 18
LIQ_SWEEP_MIN_PENETRATION_PCT = 0.001       # Minimum penetration below SSL (0.1%)
LIQ_SWEEP_MIN_PENETRATION_ATR = 0.05
LIQ_SWEEP_MAX_DEPTH_PCT = 0.055             # Max depth below SSL (avoid structural crashes)
LIQ_SWEEP_MAX_DEPTH_ATR = 2.5
LIQ_RECLAIM_MAX_BARS = 3                    # Must reclaim above swept SSL within 3 bars
LIQ_APPROACH_BAND_PCT = 0.025               # Within +2.5% above SSL for Approaching Liquidity
LIQ_IDENTIFIED_BAND_PCT = 0.045             # Within +4.5% above SSL for Liquidity Identified

# Descending Trendline Liquidity
LIQ_TL_MIN_TOUCHES = 2
LIQ_TL_MIN_SPAN_BARS = 8
LIQ_TL_SLOPE_NORM_MIN = -0.009              # -0.90% per bar
LIQ_TL_SLOPE_NORM_MAX = -0.0003             # -0.03% per bar (strictly descending)
LIQ_TL_MIN_R2 = 0.65
LIQ_TL_NEAR_PCT = 0.025

# Bullish Displacement, MSS & Fair Value Gap (FVG)
LIQ_DISP_MIN_BODY_RATIO = 0.50              # Candle body >= 50% of total range
LIQ_DISP_MIN_RANGE_ATR = 1.05               # Single-bar range >= 1.05 * ATR (or 2-bar >= 1.5 * ATR)
LIQ_FVG_MIN_GAP_PCT = 0.001                 # Minimum FVG width >= max(0.1% price, 0.05 * ATR)
LIQ_FVG_MIN_GAP_ATR = 0.05
LIQ_FVG_MAX_AGE_BARS = 20
LIQ_REACTION_LOOKBACK_BARS = 2
LIQ_MAX_CHASE_PCT = 0.035                   # Confirmed entry not > 3.5% above FVG upper bound

# Entry, Stop Loss, Target & R:R
LIQ_STOP_BUFFER_PCT = 0.0025                # 0.25% buffer below sweep low
LIQ_STOP_BUFFER_ATR_MULT = 0.25             # or 0.25 * ATR
LIQ_MIN_RR = 2.0                            # Minimum Risk:Reward for Confirmed BUY
LIQ_PRESETUP_MIN_RR = 1.5                   # Minimum upside R:R room for Pre-Setup BUY

# Signal Management
LIQ_MAX_SETUP_AGE_BARS = 25                 # Expire unconfirmed setups older than 25 LTF bars
LIQ_MAX_HISTORY_RECORDS = 500

# Realistic NSE Equity Delivery Backtest Friction
LIQ_BACKTEST_BROKERAGE_PCT = 0.0003         # 0.03% brokerage per side
LIQ_BACKTEST_BUY_TAX_PCT = 0.00115          # 0.10% STT + 0.015% stamp/exchange/SEBI/GST
LIQ_BACKTEST_SELL_TAX_PCT = 0.00110         # 0.10% STT + 0.010% exchange/SEBI/GST
LIQ_BACKTEST_SLIPPAGE_PCT = 0.0010          # 0.10% execution slippage per side

# ═══════════════════════════════════════════════════════════════════════════
# 7. CUP AND HANDLE SCANNER CONSTANTS (Daily & Weekly)
# ═══════════════════════════════════════════════════════════════════════════
CUP_MIN_DAILY_BARS = 20
CUP_MAX_DAILY_BARS = 90
CUP_MIN_WEEKLY_BARS = 8
CUP_MAX_WEEKLY_BARS = 42
HANDLE_MIN_DAILY_BARS = 4
HANDLE_MAX_DAILY_BARS = 22
HANDLE_MIN_WEEKLY_BARS = 2
HANDLE_MAX_WEEKLY_BARS = 10
CUP_PRIOR_UPTREND_MIN_DAILY = 0.12          # >= +12% rally before Left Rim
CUP_PRIOR_UPTREND_MIN_WEEKLY = 0.16         # >= +16% rally before Left Rim
CUP_MIN_DEPTH_PCT = 0.10                    # >= 10% cup depth
CUP_MAX_DEPTH_PCT_DAILY = 0.36              # <= 36% cup depth on Daily
CUP_MAX_DEPTH_PCT_WEEKLY = 0.42             # <= 42% cup depth on Weekly
CUP_RIM_DIFF_MAX_BELOW = 0.045              # Right Rim within 4.5% below Left Rim
CUP_RIM_DIFF_MAX_ABOVE = 0.025              # Right Rim <= 2.5% above Left Rim
HANDLE_MAX_RETRACE_CUP = 0.38               # Handle stays in upper 38% of cup
HANDLE_MAX_DEPTH_PCT_DAILY = 0.12           # Handle pullback <= 12% from rim
HANDLE_MAX_DEPTH_PCT_WEEKLY = 0.15          # Handle pullback <= 15% from rim
CUP_BREAKOUT_BUFFER = 0.002                 # Close > Rim * 1.002
CUP_BREAKOUT_VOL_MULT = 1.25                # Breakout vol >= 1.25x handle avg vol
CUP_MAX_CHASE_PCT = 0.05                    # Close <= Rim * 1.05
CUP_FORMING_BAND_PCT = 0.035                # Forming within 3.5% below Rim

# ═══════════════════════════════════════════════════════════════════════════
# 9. UPTREND PAUSE SCANNER CONSTANTS (Established Uptrend + Min 3-Bar Pause)
# ═══════════════════════════════════════════════════════════════════════════
PAUSE_MIN_BARS = 3                          # Strictly minimum 3 bars (exclude 1-2 bar pauses)
PAUSE_MAX_BARS = 4                          # Short pause phase (3-4 consecutive bars)
PAUSE_DAILY_MIN_HISTORY = 65
PAUSE_WEEKLY_MIN_HISTORY = 45
PAUSE_DAILY_FAST_MA_PERIOD = 20
PAUSE_DAILY_SLOW_MA_PERIOD = 50
PAUSE_WEEKLY_FAST_MA_PERIOD = 10
PAUSE_WEEKLY_SLOW_MA_PERIOD = 30
PAUSE_DAILY_TREND_LOOKBACK = 30
PAUSE_WEEKLY_TREND_LOOKBACK = 16
PAUSE_DAILY_MIN_TREND_GAIN = 0.10           # >= +10% uptrend advance prior to pause
PAUSE_WEEKLY_MIN_TREND_GAIN = 0.14          # >= +14% weekly uptrend advance prior to pause
PAUSE_DAILY_MIN_MOMENTUM = 0.04             # >= +4% 20-bar gain before pause
PAUSE_WEEKLY_MIN_MOMENTUM = 0.05            # >= +5% 10-week gain before pause
PAUSE_DAILY_MAX_RANGE_PCT = 4.0             # Narrow pause range <= 4.0% on Daily
PAUSE_WEEKLY_MAX_RANGE_PCT = 7.5            # Narrow pause range <= 7.5% on Weekly
PAUSE_DAILY_MAX_CLOSE_SPREAD_PCT = 2.5      # Tight pause closes <= 2.5% on Daily
PAUSE_WEEKLY_MAX_CLOSE_SPREAD_PCT = 4.5     # Tight pause closes <= 4.5% on Weekly
PAUSE_DAILY_MAX_BODY_PCT = 1.5              # Small candle body <= 1.5% on Daily
PAUSE_WEEKLY_MAX_BODY_PCT = 2.8             # Small candle body <= 2.8% on Weekly
PAUSE_DOJI_MAX_BODY_RATIO = 0.28            # Doji body <= 28% of total candle range
PAUSE_MAX_RANGE_ATR_MULT = 1.75             # Total pause range <= 1.75x ATR

# ═══════════════════════════════════════════════════════════════════════════
# 9. BULLISH DAILY + FIB 50%–61.8% PULLBACK + 1H GREEN CLOSE CONSTANTS
# ═══════════════════════════════════════════════════════════════════════════
FIB_MIN_DAILY_BARS = 62                     # Sufficient history for 50D SMA & trend lookback
FIB_MIN_HOURLY_BARS = 1                     # At least 1 intraday 1H candle on next day D0
FIB_FAST_MA_PERIOD = 20
FIB_SLOW_MA_PERIOD = 50
FIB_TREND_LOOKBACK = 30
FIB_MIN_TREND_GAIN = 0.06                   # >= +6% prior daily uptrend advance
FIB_DAILY_MIN_BODY_RATIO = 0.42             # Min green body / range on D-1 bullish candle
FIB_DAILY_STRONG_BODY_RATIO = 0.52          # Min body / range for Strong Green Candle
FIB_DAILY_MIN_BODY_PCT = 0.008              # Min green body % of open (0.8%)
FIB_DAILY_STRONG_BODY_PCT = 0.012           # Min body % for standalone Strong Green (1.2%)
FIB_DAILY_MAX_UPPER_WICK_RATIO = 0.30       # Max upper wick ratio on Strong Green Candle
FIB_RETRACE_LOW = 0.50                      # Upper level of Fib pocket (50.0% retracement)
FIB_RETRACE_HIGH = 0.618                    # Lower level of Fib pocket (61.8% retracement)
FIB_ZONE_TOL_PCT = 0.0015                   # 0.15% price tick tolerance around Fib pocket
FIB_1H_MIN_BODY_RATIO = 0.38                # Strong 1H closing green candle min body/range (38%)
FIB_1H_MAX_UPPER_WICK_RATIO = 0.35          # Rejects inverted-hammer upper-wick spikes
FIB_1H_MIN_BODY_PCT = 0.0015                # Min 0.15% green close body on 1H trigger bar
FIB_D1_MIN_VOL_MULT = 1.05                  # D-1 bullish daily candle volume >= 1.05x 20D avg
FIB_MIN_PRICE = MIN_SCAN_PRICE
FIB_MIN_AVG_VOL = 50_000

# ═══════════════════════════════════════════════════════════════════════════
# 10. FALLING WEDGE CONSTANTS (StockEdge Mint-Green Converging Bullish Wedge)
# ═══════════════════════════════════════════════════════════════════════════
FW_MIN_DAILY_BARS = 24
FW_MAX_DAILY_BARS = 185                     # Covers 6M coils (BLS) to 1Y wedges (EMAMILTD, CENTRALBK)
FW_MIN_WEEKLY_BARS = 12
FW_MAX_WEEKLY_BARS = 95

FW_RES_SLOPE_NORM_MIN = -0.0085             # Steepest upper descending wall (-0.85% / bar)
FW_RES_SLOPE_NORM_MAX = -0.0008             # Minimum upper downward slope (-0.08% / bar)
FW_SUP_SLOPE_NORM_MIN = -0.0045             # Lower support downward slope bound
FW_SUP_SLOPE_NORM_MAX = 0.0002              # Near-flat or gently descending lower support
FW_MIN_SLOPE_CONV_DIFF = 0.0007             # Lower slope must exceed upper slope by >= +0.07%/bar
FW_MIN_R2 = 0.50

FW_MIN_BASE_HEIGHT_PCT = 0.055              # Minimum 5.5% initial wedge height at left border
FW_MAX_BASE_HEIGHT_PCT = 0.40               # Exclude chaotic multi-year collapses
FW_MIN_END_HEIGHT_RATIO = 0.18              # Must not collapse past 18% width
FW_MAX_END_HEIGHT_RATIO = 0.66              # Must clearly converge <= 66% of initial height
FW_RANGE_CONTRACTION_MAX = 0.90             # Late wedge volatility narrowing vs early wedge

FW_BREAKOUT_PRICE_BUFFER = 0.002            # Close > upper line * 1.002
FW_BREAKOUT_VOL_MULT = 1.25                 # Volume >= 1.25x 20-bar avg
FW_MAX_CHASE_PCT = 0.075                    # Max +7.5% extension above breakout line
FW_RETEST_LOOKBACK_MIN = 2
FW_RETEST_LOOKBACK_MAX = 10
FW_FORMING_BAND_PCT = 0.022                 # Near to Breakout within -2.2% below upper wall
FW_FORMING_MIN_CONFIDENCE = 79              # Strictly limited high-conviction forming list
FW_STOP_ATR_MULT = 0.5
FW_MIN_RR = 1.8

# ═══════════════════════════════════════════════════════════════════════════
# 11. DOWNWARD CHANNEL CONSTANTS (StockEdge Purple Parallel Falling Channel)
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
DC_BREAKOUT_VOL_MULT = 1.25                 # Volume >= 1.25x 20-bar avg
DC_MAX_CHASE_PCT = 0.075                    # Max +7.5% extension above breakout line
DC_RETEST_LOOKBACK_MIN = 2
DC_RETEST_LOOKBACK_MAX = 10
DC_FORMING_BAND_PCT = 0.024                 # Near to Breakout within -2.4% below upper channel
DC_FORMING_MIN_CONFIDENCE = 79              # Strictly limited high-conviction forming list
DC_STOP_ATR_MULT = 0.5
DC_MIN_RR = 1.5
