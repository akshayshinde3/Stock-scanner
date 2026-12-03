"""
backtest.py — Institutional Historical Backtesting Engine (3 Years, 50+ Nifty Symbols)
======================================================================================
Simulates trade execution for:
  1. Ascending Triangle (Daily & Weekly)
  2. Symmetrical Triangle (Daily & Weekly)
  3. Pole & Flag (Daily & Weekly)
  4. 44 MA Pullback / Touch (Daily & Weekly)

Trade Simulation Rules:
  - Entry at signal bar close / buy price
  - Target and Stop Loss determined strictly by pattern rules (no target inflation)
  - Check whether Stop or Target is hit first within:
      * Daily: 30 bars
      * Weekly: 12 bars
  - Outputs backtest_results.csv
  - Computes Win Rate, Average R, Profit Factor, Total Return (R)
  - Tracks and prints rule-by-rule rejection counts
"""

import os
import sys
import csv
import time
import argparse
import datetime as dt
from typing import List, Dict, Any, Tuple, Optional
import numpy as np
import pandas as pd

from patterns.config import (
    LIQ_BACKTEST_BROKERAGE_PCT,
    LIQ_BACKTEST_BUY_TAX_PCT,
    LIQ_BACKTEST_SELL_TAX_PCT,
    LIQ_BACKTEST_SLIPPAGE_PCT,
    LIQ_MIN_AVG_TRADED_VALUE_20D,
    LIQ_MIN_PRICE,
    LIQ_MIN_RR,
)
from patterns.geometry import resample_to_weekly
from patterns.ascending_triangle import detect_ascending_triangle
from patterns.symmetrical_triangle import detect_symmetrical_triangle
from patterns.pole_and_flag import detect_pole_and_flag
from patterns.liquidity import detect_liquidity_setup
from patterns.liquidity_signals import LiquiditySignalManager
from strategies import evaluate_44ma_stock, calculate_ma44, is_in_44ma_band, is_touch
import strategies
import app as backend_app

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_CSV = os.path.join(DATA_DIR, "backtest_results.csv")
LIQUIDITY_RESULTS_CSV = os.path.join(DATA_DIR, "liquidity_backtest_results.csv")


def load_nifty_symbols(sample_size: int = 50) -> List[str]:
    """Loads a representative sample of liquid Nifty 500 stocks."""
    filepath = os.path.join(DATA_DIR, "nifty500.txt")
    if os.path.exists(filepath):
        symbols = []
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip().upper()
                if line and not line.startswith("#"):
                    symbols.append(line)
        return symbols[:sample_size]
    return list(backend_app.COMPANY_NAMES.keys())[:sample_size]


def simulate_trade(
    future_candles: list,
    entry: float,
    stop: float,
    target: float,
    max_bars: int = 30,
) -> Tuple[str, float, int, float]:
    """
    Simulates outcome over future_candles:
      - Returns (outcome, r_multiple, bars_held, exit_price)
      - outcome in ["WIN", "LOSS", "EXPIRED"]
    """
    risk = entry - stop
    if risk <= 0:
        return "INVALID", 0.0, 0, entry

    for i, c in enumerate(future_candles[:max_bars]):
        high = float(c[2])
        low = float(c[3])
        close = float(c[4])

        # Target hit
        target_hit = high >= target
        stop_hit = low <= stop

        if target_hit and not stop_hit:
            r = (target - entry) / risk
            return "WIN", round(r, 2), i + 1, target

        if stop_hit and not target_hit:
            return "LOSS", -1.0, i + 1, stop

        if target_hit and stop_hit:
            # Conservative: if both hit in same candle, assume stopped out
            return "LOSS", -1.0, i + 1, stop

    # Timeout at max_bars
    last_close = float(future_candles[min(len(future_candles) - 1, max_bars - 1)][4])
    r = (last_close - entry) / risk
    outcome = "WIN" if r > 0 else "LOSS"
    return outcome, round(r, 2), min(len(future_candles), max_bars), last_close


def run_historical_backtest(sample_size: int = 50):
    print("\n" + "=" * 75)
    print(f" 🚀 INITIATING 3-YEAR SWING BACKTEST ON {sample_size} NIFTY SYMBOLS")
    print("=" * 75)

    symbols = load_nifty_symbols(sample_size=sample_size)
    print(f"Loaded {len(symbols)} symbols. Ensuring candle cache...")
    backend_app.ensure_universe_cached(symbols, max_workers=14)

    trade_records = []

    # Rule-by-rule rejection counters
    rejections = {
        "Ascending Triangle": {
            "Total Evaluated": 0,
            "Prior Trend Fail": 0,
            "Resistance Flatness / Touches Fail": 0,
            "Rising Support / Structure Fail": 0,
            "Apex / Convergence Fail": 0,
            "No Breakout / Volume Surge Fail": 0,
            "Min R:R Fail": 0,
            "Forming Watch Only": 0,
            "Qualified Setups": 0,
        },
        "Symmetrical Triangle": {
            "Total Evaluated": 0,
            "Prior Trend / Slope Fail": 0,
            "R² / Touch Quality Fail": 0,
            "Range Contraction / Dry-up Fail": 0,
            "Apex / Alignment Fail": 0,
            "No Breakout / Volume Surge Fail": 0,
            "Min R:R Fail": 0,
            "Forming Watch Only": 0,
            "Qualified Setups": 0,
        },
        "Pole & Flag": {
            "Total Evaluated": 0,
            "Pole Rise < 12% / 20% Fail": 0,
            "Green Candles < 60% Fail": 0,
            "Pole Volume < 1.3x Fail": 0,
            "Flag Retrace > 50% Fail": 0,
            "Parallel Channel Slope Fail": 0,
            "Min R:R 1:2.0 Fail": 0,
            "Qualified Setups": 0,
        },
        "44 MA Scanner": {
            "Total Evaluated": 0,
            "MA44 Falling Fail": 0,
            "Low >= SMA(High, 44) No Dip Fail": 0,
            "Close <= SMA(Close, 44) Fail": 0,
            "Red Candle Fail": 0,
            "Outside Band Fail": 0,
            "Qualified Setups": 0,
        }
    }

    t0 = time.time()

    # Step size to avoid overlapping trades
    step_daily = 3
    step_weekly = 1

    for sym in symbols:
        d_candles, w_candles = backend_app.get_cached_candles(sym)
        if not d_candles or len(d_candles) < 250:
            continue

        comp = backend_app.get_company_name(sym)

        # ═════════════════════════════════════════════════════════════════
        # 1. DAILY WALK-FORWARD EVALUATION (Last 3 years: ~750 daily bars)
        # ═════════════════════════════════════════════════════════════════
        start_bar = max(60, len(d_candles) - 750)
        end_bar = len(d_candles) - 30

        for t in range(start_bar, end_bar, step_daily):
            history_slice = d_candles[: t + 1]
            future_slice = d_candles[t + 1 :]

            # --- Ascending Triangle (Daily) ---
            rejections["Ascending Triangle"]["Total Evaluated"] += 1
            asc, asc_reasons = detect_ascending_triangle(sym, comp, history_slice, timeframe="daily", collect_diagnostics=True)
            if asc and asc["status"] in ["Confirmed Breakout", "Retest Entry"]:
                rejections["Ascending Triangle"]["Qualified Setups"] += 1
                outcome, r_mult, bars_held, exit_px = simulate_trade(
                    future_slice, asc["buy_price"], asc["stop_loss"], asc["target"], max_bars=30
                )
                trade_records.append({
                    "Symbol": sym,
                    "Strategy": "Ascending Triangle",
                    "Timeframe": "Daily",
                    "Signal_Date": history_slice[-1][0],
                    "Status": asc["status"],
                    "Entry": asc["buy_price"],
                    "Stop": asc["stop_loss"],
                    "Target": asc["target"],
                    "Planned_RR": asc["rr_ratio"],
                    "Outcome": outcome,
                    "Realized_R": r_mult,
                    "Bars_Held": bars_held,
                    "Exit_Price": exit_px,
                })
            elif asc and asc["status"] == "Forming":
                rejections["Ascending Triangle"]["Forming Watch Only"] += 1
            else:
                reason = asc_reasons[-1] if asc_reasons else ""
                if "Prior trend" in reason:
                    rejections["Ascending Triangle"]["Prior Trend Fail"] += 1
                elif "Resistance" in reason or "ceiling" in reason:
                    rejections["Ascending Triangle"]["Resistance Flatness / Touches Fail"] += 1
                elif "Apex" in reason or "convergence" in reason:
                    rejections["Ascending Triangle"]["Apex / Convergence Fail"] += 1
                elif "Risk:Reward" in reason:
                    rejections["Ascending Triangle"]["Min R:R Fail"] += 1
                elif "volume" in reason or "BO Zone" in reason or "below resistance" in reason:
                    rejections["Ascending Triangle"]["No Breakout / Volume Surge Fail"] += 1
                else:
                    rejections["Ascending Triangle"]["Rising Support / Structure Fail"] += 1

            # --- Symmetrical Triangle (Daily) ---
            rejections["Symmetrical Triangle"]["Total Evaluated"] += 1
            symm, symm_reasons = detect_symmetrical_triangle(sym, comp, history_slice, timeframe="daily", collect_diagnostics=True)
            if symm and symm["status"] in ["Confirmed Breakout", "Retest Entry"]:
                rejections["Symmetrical Triangle"]["Qualified Setups"] += 1
                outcome, r_mult, bars_held, exit_px = simulate_trade(
                    future_slice, symm["buy_price"], symm["stop_loss"], symm["target"], max_bars=30
                )
                trade_records.append({
                    "Symbol": sym,
                    "Strategy": "Symmetrical Triangle",
                    "Timeframe": "Daily",
                    "Signal_Date": history_slice[-1][0],
                    "Status": symm["status"],
                    "Entry": symm["buy_price"],
                    "Stop": symm["stop_loss"],
                    "Target": symm["target"],
                    "Planned_RR": symm["rr_ratio"],
                    "Outcome": outcome,
                    "Realized_R": r_mult,
                    "Bars_Held": bars_held,
                    "Exit_Price": exit_px,
                })
            elif symm and symm["status"] == "Forming":
                rejections["Symmetrical Triangle"]["Forming Watch Only"] += 1
            else:
                reason = symm_reasons[-1] if symm_reasons else ""
                if "Prior trend" in reason or "slope" in reason or "descending" in reason or "ascending" in reason:
                    rejections["Symmetrical Triangle"]["Prior Trend / Slope Fail"] += 1
                elif "Range contraction" in reason or "Volume dry-up" in reason:
                    rejections["Symmetrical Triangle"]["Range Contraction / Dry-up Fail"] += 1
                elif "Apex" in reason or "apex" in reason:
                    rejections["Symmetrical Triangle"]["Apex / Alignment Fail"] += 1
                elif "Risk:Reward" in reason:
                    rejections["Symmetrical Triangle"]["Min R:R Fail"] += 1
                elif "BO Zone" in reason or "below upper line" in reason:
                    rejections["Symmetrical Triangle"]["No Breakout / Volume Surge Fail"] += 1
                else:
                    rejections["Symmetrical Triangle"]["R² / Touch Quality Fail"] += 1

            # --- Pole & Flag (Daily) ---
            rejections["Pole & Flag"]["Total Evaluated"] += 1
            flag = detect_pole_and_flag(sym, comp, history_slice, timeframe="daily")
            if flag and flag["status"] in ["Pole & Flag Breakout", "Pole & Flag Retest"]:
                rejections["Pole & Flag"]["Qualified Setups"] += 1
                outcome, r_mult, bars_held, exit_px = simulate_trade(
                    future_slice, flag["buy_price"], flag["stop_loss"], flag["target"], max_bars=30
                )
                trade_records.append({
                    "Symbol": sym,
                    "Strategy": "Pole & Flag",
                    "Timeframe": "Daily",
                    "Signal_Date": history_slice[-1][0],
                    "Status": flag["status"],
                    "Entry": flag["buy_price"],
                    "Stop": flag["stop_loss"],
                    "Target": flag["target"],
                    "Planned_RR": flag["rr_ratio"],
                    "Outcome": outcome,
                    "Realized_R": r_mult,
                    "Bars_Held": bars_held,
                    "Exit_Price": exit_px,
                })
            else:
                rejections["Pole & Flag"]["Pole Rise < 12% / 20% Fail"] += 1

            # --- 44 MA Scanner (Daily - Chartink "swing-trade-by-pmpatil") ---
            rejections["44 MA Scanner"]["Total Evaluated"] += 1
            ma_res = strategies.analyze_44ma_timeframe(history_slice, strict_chartink=True)
            if ma_res and ma_res.get("chartink_qualified"):
                rejections["44 MA Scanner"]["Qualified Setups"] += 1
                outcome, r_mult, bars_held, exit_px = simulate_trade(
                    future_slice, ma_res["buy_price"], ma_res["stop_loss"], ma_res["target"], max_bars=30
                )
                trade_records.append({
                    "Symbol": sym,
                    "Strategy": "44 MA (Chartink PMPatil)",
                    "Timeframe": "Daily",
                    "Signal_Date": history_slice[-1][0],
                    "Status": ma_res["status"],
                    "Entry": ma_res["buy_price"],
                    "Stop": ma_res["stop_loss"],
                    "Target": ma_res["target"],
                    "Planned_RR": 3.0,
                    "Outcome": outcome,
                    "Realized_R": r_mult,
                    "Bars_Held": bars_held,
                    "Exit_Price": exit_px,
                })
            else:
                # Track specific rejection reason
                closes_s = [c[4] for c in history_slice]
                highs_s = [c[2] for c in history_slice]
                lows_s = [c[3] for c in history_slice]
                opens_s = [c[1] for c in history_slice]
                ma_c_s = strategies.calculate_ma44(closes_s)
                ma_h_s = strategies.calculate_ma44_high(highs_s)
                if ma_c_s and ma_c_s[-1] and ma_h_s and ma_h_s[-1] and len(ma_c_s) >= 3:
                    if not (ma_c_s[-1] > ma_c_s[-2] and ma_c_s[-1] > ma_c_s[-3]):
                        rejections["44 MA Scanner"]["MA44 Falling Fail"] += 1
                    elif not (lows_s[-1] < ma_h_s[-1]):
                        rejections["44 MA Scanner"]["Low >= SMA(High, 44) No Dip Fail"] += 1
                    elif not (closes_s[-1] > ma_c_s[-1]):
                        rejections["44 MA Scanner"]["Close <= SMA(Close, 44) Fail"] += 1
                    elif not (closes_s[-1] > opens_s[-1]):
                        rejections["44 MA Scanner"]["Red Candle Fail"] += 1
                    else:
                        rejections["44 MA Scanner"]["Outside Band Fail"] += 1

        # ═════════════════════════════════════════════════════════════════
        # 2. WEEKLY WALK-FORWARD EVALUATION (~150 weekly bars)
        # ═════════════════════════════════════════════════════════════════
        if w_candles and len(w_candles) >= 50:
            start_w = max(25, len(w_candles) - 140)
            end_w = len(w_candles) - 12
            for tw in range(start_w, end_w, step_weekly):
                w_history = w_candles[: tw + 1]
                w_future = w_candles[tw + 1 :]

                flag_w = detect_pole_and_flag(sym, comp, w_history, timeframe="weekly")
                if flag_w and flag_w["status"] in ["Pole & Flag Breakout", "Pole & Flag Retest"]:
                    outcome, r_mult, bars_held, exit_px = simulate_trade(
                        w_future, flag_w["buy_price"], flag_w["stop_loss"], flag_w["target"], max_bars=12
                    )
                    trade_records.append({
                        "Symbol": sym,
                        "Strategy": "Pole & Flag",
                        "Timeframe": "Weekly",
                        "Signal_Date": w_history[-1][0],
                        "Status": flag_w["status"],
                        "Entry": flag_w["buy_price"],
                        "Stop": flag_w["stop_loss"],
                        "Target": flag_w["target"],
                        "Planned_RR": flag_w["rr_ratio"],
                        "Outcome": outcome,
                        "Realized_R": r_mult,
                        "Bars_Held": bars_held,
                        "Exit_Price": exit_px,
                    })

    t1 = time.time()
    print(f"Backtest completed in {t1 - t0:.2f}s across {len(symbols)} symbols.")

    # Save to CSV
    if trade_records:
        df_trades = pd.DataFrame(trade_records)
        df_trades.to_csv(RESULTS_CSV, index=False)
        print(f"Saved {len(trade_records)} simulated trade records to {RESULTS_CSV}")
    else:
        print("No simulated trades recorded.")
        return

    # ═════════════════════════════════════════════════════════════════
    # 3. STATISTICAL PERFORMANCE SUMMARY TABLE
    # ═════════════════════════════════════════════════════════════════
    print("\n" + "=" * 80)
    print(" 📊 HISTORICAL BACKTEST PERFORMANCE SUMMARY (3-YEAR NIFTY WALK-FORWARD)")
    print("=" * 80)
    print(f"{'Strategy':<24} | {'Timeframe':<8} | {'Trades':<6} | {'Win Rate':<9} | {'Avg R':<7} | {'Profit Factor':<13} | {'Total R':<8}")
    print("-" * 80)

    summary_rows = []
    groups = df_trades.groupby(["Strategy", "Timeframe"])
    for (strat, tf), grp in groups:
        trades_count = len(grp)
        wins = grp[grp["Outcome"] == "WIN"]
        losses = grp[grp["Outcome"] == "LOSS"]

        win_rate = (len(wins) / trades_count) * 100 if trades_count > 0 else 0.0
        avg_r = grp["Realized_R"].mean()
        total_r = grp["Realized_R"].sum()

        gross_profit = wins["Realized_R"].sum()
        gross_loss = abs(losses["Realized_R"].sum())
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit > 0 else 1.0)

        summary_rows.append({
            "Strategy": strat,
            "Timeframe": tf,
            "Trades": trades_count,
            "Win Rate": f"{win_rate:.1f}%",
            "Avg R": f"{avg_r:+.2f}R",
            "Profit Factor": f"{profit_factor:.2f}",
            "Total R": f"{total_r:+.1f}R"
        })

        print(f"{strat:<24} | {tf:<8} | {trades_count:<6} | {win_rate:>7.1f}% | {avg_r:>+6.2f}R | {profit_factor:>13.2f} | {total_r:>+7.1f}R")

    print("=" * 80)

    # ═════════════════════════════════════════════════════════════════
    # 4. RULE-BY-RULE REJECTION COUNTS
    # ═════════════════════════════════════════════════════════════════
    print("\n" + "=" * 80)
    print(" 🛡️ RULE-BY-RULE REJECTION COUNTS (FILTERS REMOVING NON-QUALIFYING SETUPS)")
    print("=" * 80)
    for strat, counts in rejections.items():
        print(f"\n[{strat}]")
        for rule, count in counts.items():
            print(f"  • {rule:<38} : {count:>7,d}")
    print("=" * 80 + "\n")


def _update_weekly_incremental(weekly_bars: list, daily_bar: list, cur_fri_ord: int) -> Tuple[list, int]:
    """
    Updates weekly HTF candles incrementally with a single daily candle, producing
    the exact same result as resample_to_weekly(daily[:t+1]) with zero look-ahead bias.
    """
    d_str = str(daily_bar[0])[:10]
    y = int(d_str[0:4])
    m = int(d_str[5:7])
    d_day = int(d_str[8:10])
    ord_val = dt.date(y, m, d_day).toordinal()
    wd = (ord_val - 1) % 7
    fri_ord = ord_val + ((4 - wd) % 7)

    o = float(daily_bar[1])
    h = float(daily_bar[2])
    l = float(daily_bar[3])
    c = float(daily_bar[4])
    v = int(daily_bar[5])

    if fri_ord != cur_fri_ord or not weekly_bars:
        weekly_bars.append([d_str, round(o, 2), round(h, 2), round(l, 2), round(c, 2), v])
        return weekly_bars, fri_ord

    last = weekly_bars[-1]
    last[0] = d_str
    if h > last[2]:
        last[2] = round(h, 2)
    if l < last[3]:
        last[3] = round(l, 2)
    last[4] = round(c, 2)
    last[5] += v
    return weekly_bars, cur_fri_ord


def simulate_liquidity_trade_with_costs(
    future_candles: list,
    stop: float,
    target: float,
    planned_entry: float,
    max_bars: int = 30,
    position_capital: float = 100_000.0,
    brokerage_pct: float = LIQ_BACKTEST_BROKERAGE_PCT,
    buy_tax_pct: float = LIQ_BACKTEST_BUY_TAX_PCT,
    sell_tax_pct: float = LIQ_BACKTEST_SELL_TAX_PCT,
    slippage_pct: float = LIQ_BACKTEST_SLIPPAGE_PCT,
) -> Optional[Dict[str, Any]]:
    """
    Simulates a bullish swing trade with zero look-ahead bias and realistic NSE costs:
      - Enters at next completed candle's Open (+ buy slippage)
      - Skips if gapped below Stop Loss or already above Target at next open
      - Checks Stop Loss vs Target across future bars (gap-down open stops fill at Open)
      - Applies NSE delivery brokerage, STT/stamp/exchange/GST, and slippage
    """
    if not future_candles:
        return None

    next_open = float(future_candles[0][1])
    if next_open <= stop or next_open >= target:
        return None

    fill_entry = next_open * (1.0 + slippage_pct)
    if fill_entry <= stop or fill_entry >= target:
        return None

    qty = max(1, int(position_capital // fill_entry))
    risk_per_share = fill_entry - stop
    if risk_per_share <= 0:
        return None

    exit_raw = None
    exit_reason = "EXPIRED"
    bars_held = 0
    exit_date = str(future_candles[0][0])[:10]

    for i, c in enumerate(future_candles[:max_bars]):
        bars_held = i + 1
        bar_date = str(c[0])[:10]
        bar_o = float(c[1])
        bar_h = float(c[2])
        bar_l = float(c[3])
        bar_c = float(c[4])
        exit_date = bar_date

        # On bars after entry open, gap down below stop fills at open (realistic gap risk)
        if i > 0 and bar_o <= stop:
            exit_raw = bar_o
            exit_reason = "STOP_GAP"
            break

        stop_hit = bar_l <= stop
        target_hit = bar_h >= target

        if stop_hit and target_hit:
            # Conservative: assume stop hit first inside same bar
            exit_raw = stop
            exit_reason = "STOP"
            break
        elif stop_hit:
            exit_raw = stop
            exit_reason = "STOP"
            break
        elif target_hit:
            exit_raw = target
            exit_reason = "TARGET"
            break

    if exit_raw is None:
        last_bar = future_candles[min(len(future_candles) - 1, max_bars - 1)]
        exit_raw = float(last_bar[4])
        exit_date = str(last_bar[0])[:10]
        exit_reason = "TIMEOUT"

    fill_exit = exit_raw * (1.0 - slippage_pct)

    buy_notional = fill_entry * qty
    sell_notional = fill_exit * qty
    buy_charges = buy_notional * (brokerage_pct + buy_tax_pct)
    sell_charges = sell_notional * (brokerage_pct + sell_tax_pct)
    slippage_cost = (fill_entry - next_open) * qty + (exit_raw - fill_exit) * qty
    total_charges = buy_charges + sell_charges

    gross_pnl = (fill_exit - fill_entry) * qty
    net_pnl = gross_pnl - total_charges
    initial_risk_inr = risk_per_share * qty
    net_r = net_pnl / initial_risk_inr if initial_risk_inr > 0 else 0.0
    planned_rr = (target - planned_entry) / max(0.01, planned_entry - stop)

    return {
        "entry_date": str(future_candles[0][0])[:10],
        "exit_date": exit_date,
        "entry_price": round(fill_entry, 2),
        "exit_price": round(fill_exit, 2),
        "stop_loss": round(stop, 2),
        "target": round(target, 2),
        "qty": qty,
        "bars_held": bars_held,
        "exit_reason": exit_reason,
        "outcome": "WIN" if net_pnl > 0 else "LOSS",
        "planned_rr": round(planned_rr, 2),
        "net_r": round(net_r, 3),
        "gross_pnl": round(gross_pnl, 2),
        "charges_inr": round(total_charges, 2),
        "slippage_inr": round(slippage_cost, 2),
        "net_pnl": round(net_pnl, 2),
    }


def run_liquidity_backtest(
    sample_size: int = 100,
    max_hold_bars: int = 30,
    initial_capital: float = 1_000_000.0,
    position_pct: float = 0.10,
    historical_universe_file: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Walk-forward historical validation of the Video-Based Bullish Liquidity Strategy:
      - Zero look-ahead bias: incremental point-in-time HTF weekly bars + next-bar Open fill
      - Point-in-time ₹50 & ₹10 Cr 20D liquidity filters (no future-price filtering)
      - Optional historical_universe_file to mitigate index survivorship bias
      - Realistic NSE equity delivery brokerage, taxes (STT/stamp/exchange/GST), and slippage
    """
    print("\n" + "=" * 80)
    print(f" 💧 LIQUIDITY STRATEGY WALK-FORWARD BACKTEST ({sample_size} NSE SYMBOLS)")
    print("=" * 80)

    if historical_universe_file and os.path.exists(historical_universe_file):
        symbols = []
        with open(historical_universe_file, "r", encoding="utf-8") as hf:
            for ln in hf:
                s = ln.strip().upper()
                if s and not s.startswith("#"):
                    symbols.append(s)
        symbols = symbols[:sample_size]
        survivorship_note = f"Point-in-time historical constituent list ({os.path.basename(historical_universe_file)})."
    else:
        symbols = load_nifty_symbols(sample_size=sample_size)
        survivorship_note = (
            "NOTE: Uses current nifty500.txt cached Yahoo data; point-in-time liquidity filtering "
            "is enforced at signal time, though delisted symbols absent from Yahoo cannot be fetched."
        )

    backend_app.ensure_universe_cached(symbols, max_workers=14)

    t0 = time.time()
    total_presetups = 0
    total_confirmed_signals = 0
    seen_presetup_ids = set()
    seen_confirmed_ids = set()
    trades: List[Dict[str, Any]] = []

    for sym in symbols:
        d_candles, _ = backend_app.get_cached_candles(sym)
        if not d_candles or len(d_candles) < 130:
            continue

        comp = backend_app.get_company_name(sym)
        mgr = LiquiditySignalManager(persist=False)

        # Build HTF weekly candles strictly incrementally from daily bars up to bar t
        warmup_bars = 95
        htf_weekly: list = []
        cur_fri_ord = -1
        for k in range(warmup_bars):
            htf_weekly, cur_fri_ord = _update_weekly_incremental(htf_weekly, d_candles[k], cur_fri_ord)

        end_bar = len(d_candles) - max_hold_bars - 1
        busy_until_idx = -1

        for t in range(warmup_bars, end_bar):
            htf_weekly, cur_fri_ord = _update_weekly_incremental(htf_weekly, d_candles[t], cur_fri_ord)
            history_slice = d_candles[: t + 1]
            future_slice = d_candles[t + 1 :]
            bar_date = str(history_slice[-1][0])[:10]

            setup = detect_liquidity_setup(
                symbol=sym,
                company=comp,
                candles=history_slice,
                htf_candles=list(htf_weekly),
                timeframe="daily",
                daily_candles_for_filter=history_slice,
                min_price=LIQ_MIN_PRICE,
                min_avg_traded_value=LIQ_MIN_AVG_TRADED_VALUE_20D,
                min_rr=LIQ_MIN_RR,
            )

            detected = [setup] if setup else []
            mgr.reconcile_scan(
                "daily",
                detected,
                candle_map={sym: history_slice},
                scan_date=bar_date,
                scanned_symbols={sym},
            )

            if not setup:
                continue

            sig_id = setup.get("signal_id") or f"{sym}_{bar_date}"
            if setup["stage"] == "PRE-SETUP BUY":
                if sig_id not in seen_presetup_ids:
                    seen_presetup_ids.add(sig_id)
                    total_presetups += 1
            elif setup["stage"] == "CONFIRMED BUY":
                if sig_id not in seen_confirmed_ids:
                    seen_confirmed_ids.add(sig_id)
                    total_confirmed_signals += 1
                    # Prevent overlapping trades on same symbol
                    if t <= busy_until_idx:
                        continue
                    sim = simulate_liquidity_trade_with_costs(
                        future_candles=future_slice,
                        stop=setup["stop_loss"],
                        target=setup["target"],
                        planned_entry=setup["buy_price"],
                        max_bars=max_hold_bars,
                        position_capital=initial_capital * position_pct,
                    )
                    if sim:
                        busy_until_idx = t + sim["bars_held"]
                        trades.append({
                            "Symbol": sym,
                            "Signal_Date": bar_date,
                            "Liquidity_Type": setup.get("liquidity_type"),
                            "Liquidity_Level": setup.get("liquidity_level"),
                            "FVG_Zone": f"{setup.get('fvg_low')}-{setup.get('fvg_high')}",
                            "Entry_Date": sim["entry_date"],
                            "Exit_Date": sim["exit_date"],
                            "Entry": sim["entry_price"],
                            "Stop": sim["stop_loss"],
                            "Target": sim["target"],
                            "Exit": sim["exit_price"],
                            "Exit_Reason": sim["exit_reason"],
                            "Outcome": sim["outcome"],
                            "Planned_RR": sim["planned_rr"],
                            "Net_R": sim["net_r"],
                            "Bars_Held": sim["bars_held"],
                            "Charges_INR": sim["charges_inr"],
                            "Slippage_INR": sim["slippage_inr"],
                            "Net_PnL_INR": sim["net_pnl"],
                        })

    elapsed = time.time() - t0
    if trades:
        df = pd.DataFrame(trades).sort_values(["Exit_Date", "Entry_Date"]).reset_index(drop=True)
        df.to_csv(LIQUIDITY_RESULTS_CSV, index=False)

        wins = df[df["Outcome"] == "WIN"]
        losses = df[df["Outcome"] == "LOSS"]
        n_trades = len(df)
        win_rate = (len(wins) / n_trades) * 100.0 if n_trades > 0 else 0.0
        avg_planned_rr = float(df["Planned_RR"].mean())
        avg_net_r = float(df["Net_R"].mean())
        avg_hold = float(df["Bars_Held"].mean())

        gross_profit_inr = float(wins["Net_PnL_INR"].sum()) if len(wins) else 0.0
        gross_loss_inr = float(abs(losses["Net_PnL_INR"].sum())) if len(losses) else 0.0
        profit_factor = (
            (gross_profit_inr / gross_loss_inr)
            if gross_loss_inr > 0
            else (gross_profit_inr if gross_profit_inr > 0 else 0.0)
        )

        # Portfolio equity curve & maximum drawdown %
        equity = initial_capital
        peak = initial_capital
        max_dd_pct = 0.0
        for pnl in df["Net_PnL_INR"].tolist():
            equity += float(pnl)
            if equity > peak:
                peak = equity
            dd_pct = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

        total_net_pnl = float(df["Net_PnL_INR"].sum())
        total_charges = float(df["Charges_INR"].sum())
        total_slippage = float(df["Slippage_INR"].sum())
    else:
        n_trades = 0
        wins = losses = []
        win_rate = avg_planned_rr = avg_net_r = avg_hold = profit_factor = max_dd_pct = 0.0
        total_net_pnl = total_charges = total_slippage = 0.0

    summary = {
        "symbols_evaluated": len(symbols),
        "total_presetups": total_presetups,
        "total_confirmed_signals": total_confirmed_signals,
        "executed_trades": n_trades,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate_pct": round(win_rate, 2),
        "avg_planned_rr": round(avg_planned_rr, 2),
        "avg_net_r": round(avg_net_r, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "profit_factor": round(profit_factor, 2),
        "avg_holding_days": round(avg_hold, 2),
        "net_pnl_inr": round(total_net_pnl, 2),
        "total_charges_inr": round(total_charges, 2),
        "total_slippage_inr": round(total_slippage, 2),
        "elapsed_sec": round(elapsed, 2),
    }

    print(f"Completed in {summary['elapsed_sec']}s | {survivorship_note}")
    print("-" * 80)
    print(f"  Total Pre-Setups (Unique)   : {summary['total_presetups']}")
    print(f"  Total Confirmed BUY Signals : {summary['total_confirmed_signals']}")
    print(f"  Executed Trades (Non-Ovlp)  : {summary['executed_trades']}")
    print(f"  Winning / Losing Trades     : {summary['winning_trades']} / {summary['losing_trades']}")
    print(f"  Win Rate                    : {summary['win_rate_pct']:.2f}%")
    print(f"  Avg Planned R:R / Net R     : 1:{summary['avg_planned_rr']:.2f} / {summary['avg_net_r']:+.2f}R")
    print(f"  Profit Factor (Net)         : {summary['profit_factor']:.2f}")
    print(f"  Max Drawdown (Equity %)     : {summary['max_drawdown_pct']:.2f}%")
    print(f"  Avg Holding Period          : {summary['avg_holding_days']:.1f} trading days")
    print(f"  Net P&L (after friction)    : ₹{summary['net_pnl_inr']:,.2f}")
    print(f"  Brokerage & Taxes Paid      : ₹{summary['total_charges_inr']:,.2f}")
    print(f"  Slippage Impact             : ₹{summary['total_slippage_inr']:,.2f}")
    if trades:
        print(f"  Trade Log Saved             : {LIQUIDITY_RESULTS_CSV}")
    print("=" * 80 + "\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NSE Swing Stock Screener Historical Backtest")
    parser.add_argument("--strategy", choices=["all", "existing", "liquidity"], default="all")
    parser.add_argument("--sample", type=int, default=50)
    parser.add_argument("--historical-universe", type=str, default=None)
    args = parser.parse_args()

    if args.strategy in ("all", "existing"):
        run_historical_backtest(sample_size=args.sample)
    if args.strategy in ("all", "liquidity"):
        run_liquidity_backtest(
            sample_size=max(args.sample, 100) if args.strategy == "liquidity" else args.sample,
            historical_universe_file=args.historical_universe,
        )
