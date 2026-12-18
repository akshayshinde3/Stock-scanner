"""
backtest.py — Forward-Return Backtester for Active NSE Pattern & 44 MA Strategies
=================================================================================
Evaluates historical signal quality without imposing Stop-Loss / Target / R:R plans:
  - Symmetrical Triangle (Daily & Weekly)
  - Ascending Triangle (Daily & Weekly)
  - Falling Wedge (Daily & Weekly)
  - Downward Channel (Daily & Weekly)
  - Bull Pole & Flag (Daily & Weekly)
  - 44 MA Pullback / Rising (Daily & Weekly)

Metrics per signal (forward H bars: default 20 Daily bars / 10 Weekly bars):
  - Close-to-Close forward return at +5, +10, +20 bars (or +5, +10 for Weekly)
  - MFE % (Max Favorable Excursion — peak high % above signal close)
  - MAE % (Max Adverse Excursion — deepest low % below signal close)
  - Hit Rate (+5% gain & +10% gain within horizon)
  - Outputs backtest_results.csv cleanly without Entry/SL/Target/R:R columns.
"""

import os
import csv
import time
import argparse
from typing import List, Dict, Any, Optional

os.environ.setdefault("SKIP_BG_WARMUP", "1")
os.environ.setdefault("SITE_PASSWORD", "backtest-local-mode")

import app as backend_app
from patterns.geometry import resample_to_weekly, compute_market_context
from patterns.ascending_triangle import detect_ascending_triangle
from patterns.symmetrical_triangle import detect_symmetrical_triangle
from patterns.falling_wedge import detect_falling_wedge
from patterns.downward_channel import detect_downward_channel
from patterns.pole_and_flag import detect_pole_and_flag
import strategies

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_CSV = os.path.join(DATA_DIR, "backtest_results.csv")


def load_symbols(sample_size: int = 50) -> List[str]:
    universe = backend_app.get_universe("nifty500")
    return universe[:sample_size]


def evaluate_forward_window(
    future_candles: list,
    entry_close: float,
    horizon: int,
) -> Dict[str, Any]:
    """Computes MFE, MAE, forward close returns, and +5% / +10% excursion hit flags."""
    if not future_candles or entry_close <= 0:
        return {}

    window = future_candles[:horizon]
    max_high = max(float(c[2]) for c in window)
    min_low = min(float(c[3]) for c in window)
    mfe_pct = ((max_high - entry_close) / entry_close) * 100.0
    mae_pct = ((min_low - entry_close) / entry_close) * 100.0

    def _ret_at(offset: int) -> Optional[float]:
        idx = offset - 1
        if idx < len(window):
            c_px = float(window[idx][4])
            return round(((c_px - entry_close) / entry_close) * 100.0, 2)
        return None

    return {
        "mfe_pct": round(mfe_pct, 2),
        "mae_pct": round(mae_pct, 2),
        "ret_5b_pct": _ret_at(5),
        "ret_10b_pct": _ret_at(10),
        "ret_end_pct": round(((float(window[-1][4]) - entry_close) / entry_close) * 100.0, 2),
        "hit_5pct": mfe_pct >= 5.0,
        "hit_10pct": mfe_pct >= 10.0,
    }


def _step_signals_for_symbol(
    sym: str,
    comp_name: str,
    candles: list,
    timeframe: str,
    bench_candles: Optional[list],
    horizon: int,
    step_bars: int = 3,
    cooldown_bars: int = 10,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not candles or len(candles) < (80 if timeframe == "daily" else 45):
        return rows

    min_hist = 65 if timeframe == "daily" else 35
    last_bar_by_strat: Dict[str, int] = {}

    pattern_engines = (
        ("Symmetrical Triangle", detect_symmetrical_triangle),
        ("Ascending Triangle", detect_ascending_triangle),
        ("Falling Wedge", detect_falling_wedge),
        ("Downward Channel", detect_downward_channel),
        ("Pole & Flag", detect_pole_and_flag),
    )

    b_ptr = 0
    bench_len = len(bench_candles) if bench_candles else 0

    end_limit = len(candles) - max(5, horizon // 2)
    for bar_idx in range(min_hist, end_limit, step_bars):
        slice_c = candles[: bar_idx + 1]
        future_c = candles[bar_idx + 1 :]
        if len(future_c) < 5:
            break

        sig_date = str(slice_c[-1][0])[:10]
        entry_close = float(slice_c[-1][4])
        while b_ptr < bench_len and str(bench_candles[b_ptr][0])[:10] <= sig_date:
            b_ptr += 1
        bench_slice = bench_candles[:b_ptr] if bench_candles else None
        mctx = compute_market_context(slice_c, timeframe=timeframe, benchmark_candles=bench_slice)

        for strat_name, fn in pattern_engines:
            if (bar_idx - last_bar_by_strat.get(strat_name, -999)) < cooldown_bars:
                continue
            setup = fn(sym, comp_name, slice_c, timeframe=timeframe)
            if not setup:
                continue
            st = str(setup.get("status", ""))
            if "Forming" in st:
                continue
            last_bar_by_strat[strat_name] = bar_idx
            fwd = evaluate_forward_window(future_c, entry_close, horizon=horizon)
            rows.append({
                "Symbol": sym,
                "Strategy": strat_name,
                "Timeframe": timeframe.capitalize(),
                "Date": sig_date,
                "Status": st,
                "Signal_Close": round(entry_close, 2),
                "Confidence": setup.get("confidence"),
                "Vol_Ratio": setup.get("vol_ratio"),
                "Stage2": bool(mctx.get("stage2")),
                "RS_60d": mctx.get("rs_60d"),
                "MFE_Pct": fwd.get("mfe_pct"),
                "MAE_Pct": fwd.get("mae_pct"),
                "Ret_5B_Pct": fwd.get("ret_5b_pct"),
                "Ret_10B_Pct": fwd.get("ret_10b_pct"),
                "Ret_End_Pct": fwd.get("ret_end_pct"),
                "Hit_5Pct": fwd.get("hit_5pct"),
                "Hit_10Pct": fwd.get("hit_10pct"),
            })

        # 44 MA evaluation
        if (bar_idx - last_bar_by_strat.get("44 MA", -999)) >= cooldown_bars:
            ma_res = strategies.analyze_44ma_timeframe(slice_c, strict_chartink=False, timeframe=timeframe)
            if ma_res and ma_res.get("ma44_rising") and ma_res.get("green_candle") and not ma_res.get("shooting_star"):
                last_bar_by_strat["44 MA"] = bar_idx
                fwd = evaluate_forward_window(future_c, entry_close, horizon=horizon)
                rows.append({
                    "Symbol": sym,
                    "Strategy": "44 MA",
                    "Timeframe": timeframe.capitalize(),
                    "Date": sig_date,
                    "Status": ma_res.get("status"),
                    "Signal_Close": round(entry_close, 2),
                    "Confidence": ma_res.get("confidence"),
                    "Vol_Ratio": ma_res.get("vol_ratio"),
                    "Stage2": bool(mctx.get("stage2")),
                    "RS_60d": mctx.get("rs_60d"),
                    "MFE_Pct": fwd.get("mfe_pct"),
                    "MAE_Pct": fwd.get("mae_pct"),
                    "Ret_5B_Pct": fwd.get("ret_5b_pct"),
                    "Ret_10B_Pct": fwd.get("ret_10b_pct"),
                    "Ret_End_Pct": fwd.get("ret_end_pct"),
                    "Hit_5Pct": fwd.get("hit_5pct"),
                    "Hit_10Pct": fwd.get("hit_10pct"),
                })

    return rows


def run_historical_backtest(
    sample_size: int = 50,
    timeframe: str = "daily",
    horizon: int = 20,
) -> Dict[str, Any]:
    t0 = time.time()
    symbols = load_symbols(sample_size=sample_size)
    tf_norm = "weekly" if timeframe == "weekly" else "daily"
    if tf_norm == "weekly" and horizon == 20:
        horizon = 10

    backend_app.ensure_universe_cached(symbols, force_refresh=False, max_workers=8)
    bench_d, bench_w = backend_app.get_cached_candles(backend_app.BENCHMARK_SYMBOL, fetch_if_missing=False)
    bench_c = bench_w if tf_norm == "weekly" else bench_d

    all_rows: List[Dict[str, Any]] = []
    for sym in symbols:
        d_c, w_c = backend_app.get_cached_candles(sym, fetch_if_missing=False)
        candles = w_c if tf_norm == "weekly" else d_c
        if not candles:
            continue
        comp_name = backend_app.get_company_name(sym)
        sym_rows = _step_signals_for_symbol(
            sym=sym,
            comp_name=comp_name,
            candles=candles,
            timeframe=tf_norm,
            bench_candles=bench_c,
            horizon=horizon,
        )
        all_rows.extend(sym_rows)

    if all_rows:
        fieldnames = list(all_rows[0].keys())
        with open(RESULTS_CSV, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(all_rows)

    summary_by_strat: Dict[str, Dict[str, Any]] = {}
    for row in all_rows:
        st_name = row["Strategy"]
        bucket = summary_by_strat.setdefault(st_name, {"count": 0, "mfe": [], "mae": [], "ret_end": [], "hit5": 0, "hit10": 0})
        bucket["count"] += 1
        bucket["mfe"].append(float(row["MFE_Pct"] or 0.0))
        bucket["mae"].append(float(row["MAE_Pct"] or 0.0))
        bucket["ret_end"].append(float(row["Ret_End_Pct"] or 0.0))
        if row["Hit_5Pct"]:
            bucket["hit5"] += 1
        if row["Hit_10Pct"]:
            bucket["hit10"] += 1

    print("=" * 84)
    print(f"NSE Screener Forward Backtest ({tf_norm.upper()} | Horizon={horizon}B | Symbols={len(symbols)} | Signals={len(all_rows)})")
    print("=" * 84)
    for st_name, b in sorted(summary_by_strat.items()):
        n = b["count"]
        avg_mfe = sum(b["mfe"]) / n
        avg_mae = sum(b["mae"]) / n
        avg_ret = sum(b["ret_end"]) / n
        h5_pct = (b["hit5"] / n) * 100.0
        h10_pct = (b["hit10"] / n) * 100.0
        print(
            f"  {st_name:<22} | n={n:>4} | +5%Hit={h5_pct:5.1f}% | +10%Hit={h10_pct:5.1f}% "
            f"| AvgMFE={avg_mfe:+6.2f}% | AvgMAE={avg_mae:+6.2f}% | AvgRet={avg_ret:+6.2f}%"
        )
    print(f"Elapsed: {time.time() - t0:.2f}s" + (f" | CSV saved: {RESULTS_CSV}" if all_rows else ""))
    return {"signals": len(all_rows), "by_strategy": summary_by_strat}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NSE Swing Stock Screener Historical Forward Backtest")
    parser.add_argument("--sample", type=int, default=50)
    parser.add_argument("--timeframe", choices=["daily", "weekly"], default="daily")
    parser.add_argument("--horizon", type=int, default=20)
    args = parser.parse_args()
    run_historical_backtest(sample_size=args.sample, timeframe=args.timeframe, horizon=args.horizon)
