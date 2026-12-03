"""
patterns/liquidity_signals.py — Liquidity Signal Lifecycle & History Manager
============================================================================
Manages persistent and in-memory state for bullish liquidity setups:
  - Tracks progression from PRE-SETUP BUY -> CONFIRMED BUY
  - Updates existing signal records in-place instead of creating duplicates
  - Tracks FVG mitigation status changes
  - Expires invalid (stop/sweep broken, FVG violated), target-hit, or outdated setups
  - Deduplicates alert notifications so the same setup never alerts repeatedly
  - Maintains bounded signal history
"""

import json
import os
import threading
import uuid
from typing import Any, Dict, List, Optional

from patterns.config import LIQ_MAX_HISTORY_RECORDS, LIQ_MAX_SETUP_AGE_BARS


def _bar_key(val: Any) -> str:
    s = str(val).strip()
    return s[:16] if len(s) >= 16 else s[:10]


def _format_tf_label(timeframe: str) -> str:
    tl = timeframe.lower().strip()
    if tl in ("1h", "1hr", "60m", "hourly"):
        return "1H"
    if tl in ("4h", "4hr", "240m"):
        return "4H"
    return tl.capitalize()


class LiquiditySignalManager:
    """Thread-safe signal lifecycle manager for Liquidity Scanner."""

    def __init__(self, storage_path: Optional[str] = None, persist: bool = True) -> None:
        self.storage_path = storage_path
        self.persist = bool(persist and storage_path)
        self._lock = threading.Lock()
        self.active_signals: Dict[str, Dict[str, Any]] = {}
        self.history: List[Dict[str, Any]] = []
        self.alerts: List[Dict[str, Any]] = []
        if self.persist and os.path.exists(self.storage_path):
            self._load()

    def _load(self) -> None:
        try:
            with open(self.storage_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.active_signals = data.get("active_signals", {}) or {}
                self.history = data.get("history", []) or []
                self.alerts = data.get("alerts", []) or []
        except Exception:
            pass

    def _save(self) -> None:
        if not self.persist or not self.storage_path:
            return
        tmp_path = self.storage_path + ".tmp"
        try:
            payload = {
                "active_signals": self.active_signals,
                "history": self.history[:LIQ_MAX_HISTORY_RECORDS],
                "alerts": self.alerts[:200],
            }
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            if os.path.exists(self.storage_path):
                os.replace(tmp_path, self.storage_path)
            else:
                os.rename(tmp_path, self.storage_path)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    @staticmethod
    def _is_same_setup_anchor(existing: Dict[str, Any], setup: Dict[str, Any]) -> bool:
        ex_ssl = float(existing.get("liquidity_level") or 0.0)
        new_ssl = float(setup.get("liquidity_level") or 0.0)
        ex_sweep_date = existing.get("sweep_date")
        new_sweep_date = setup.get("sweep_date")

        if ex_sweep_date and new_sweep_date and ex_sweep_date == new_sweep_date:
            return True
        if ex_ssl > 0 and new_ssl > 0 and abs(ex_ssl - new_ssl) / ex_ssl <= 0.025:
            return True
        # Allow Pre-Setup -> Confirmed BUY promotion on same active symbol/timeframe if recent
        if existing.get("stage") == "PRE-SETUP BUY" and setup.get("stage") == "CONFIRMED BUY":
            return True
        return False

    @staticmethod
    def _count_bars_between(candles: Optional[list], start_date: Optional[str], end_date: str) -> int:
        if not candles or not start_date:
            return 0
        count = 0
        for c in candles:
            d = _bar_key(c[0])
            if d > start_date and d <= end_date:
                count += 1
        return count

    def _emit_alert_if_new(self, rec: Dict[str, Any], setup: Dict[str, Any], event_date: str) -> Optional[Dict[str, Any]]:
        stage = setup["stage"]
        status = setup["status"]
        alerted_keys = set(rec.get("alerted_keys", []))

        # Emit alert once for Confirmed BUY, or once per meaningful Pre-Setup milestone
        if stage == "CONFIRMED BUY":
            alert_key = f"{rec['signal_id']}:CONFIRMED_BUY"
            alert_msg = (
                f"CONFIRMED BUY: {setup['symbol']} ({setup['timeframe']}) @ ₹{setup['buy_price']:.2f} "
                f"| SL ₹{setup['stop_loss']:.2f} | Target ₹{setup['target']:.2f} ({setup['risk_reward']})"
            )
        else:
            # Avoid noisy alerts for passive Liquidity Identified unless new sweep/developing milestone
            if status not in (
                "Potential Liquidity Sweep",
                "Liquidity Swept – Awaiting Confirmation",
                "Bullish Setup Developing",
            ):
                return None
            alert_key = f"{rec['signal_id']}:{stage}:{status}"
            alert_msg = (
                f"PRE-SETUP BUY ({status}): {setup['symbol']} ({setup['timeframe']}) "
                f"| SSL ₹{setup['liquidity_level']:.2f} | Target ₹{setup['target']:.2f}"
            )

        if alert_key in alerted_keys:
            return None

        alerted_keys.add(alert_key)
        rec["alerted_keys"] = sorted(alerted_keys)
        alert_obj = {
            "id": uuid.uuid4().hex[:10],
            "signal_id": rec["signal_id"],
            "symbol": setup["symbol"],
            "timeframe": setup["timeframe"],
            "stage": stage,
            "status": status,
            "date": event_date,
            "cmp": setup["cmp"],
            "buy_price": setup["buy_price"],
            "stop_loss": setup["stop_loss"],
            "target": setup["target"],
            "risk_reward": setup["risk_reward"],
            "message": alert_msg,
        }
        self.alerts.insert(0, alert_obj)
        if len(self.alerts) > 200:
            self.alerts = self.alerts[:200]
        return alert_obj

    def reconcile_scan(
        self,
        timeframe: str,
        detected_setups: List[Dict[str, Any]],
        candle_map: Optional[Dict[str, list]] = None,
        scan_date: Optional[str] = None,
        scanned_symbols: Optional[set] = None,
    ) -> Dict[str, Any]:
        """
        Reconciles current scan outputs against active signals for `timeframe`:
          - Updates matching active records in-place (tracking Pre-Setup -> Confirmed BUY)
          - Updates FVG mitigation status and transition history
          - Expires setups within `scanned_symbols` that are no longer valid
          - Emits deduplicated new alerts
        Returns {"new_alerts": [...], "active_count": int, "history_count": int}.
        """
        tf_norm = _format_tf_label(timeframe)
        candle_map = candle_map or {}
        new_alerts: List[Dict[str, Any]] = []
        seen_keys = set()

        with self._lock:
            for setup in detected_setups:
                sym = setup["symbol"]
                key = f"{sym}_{tf_norm}"
                seen_keys.add(key)

                candles = candle_map.get(sym)
                bar_date = scan_date or setup.get("pattern_end_date") or (
                    _bar_key(candles[-1][0]) if candles else ""
                )

                existing = self.active_signals.get(key)
                if existing and not self._is_same_setup_anchor(existing, setup):
                    # Archive previous distinct setup before creating new anchor record
                    archived = dict(existing)
                    archived["closed_date"] = bar_date
                    archived["outcome"] = "Superseded by New Setup"
                    self.history.insert(0, archived)
                    existing = None

                if existing is None:
                    tf_tag = tf_norm if tf_norm in ("1H", "4H") else tf_norm[:1]
                    sig_id = f"LIQ-{sym}-{tf_tag}-{uuid.uuid4().hex[:6].upper()}"
                    rec = {
                        "signal_id": sig_id,
                        "symbol": sym,
                        "company": setup.get("company", sym),
                        "timeframe": tf_norm,
                        "stage": setup["stage"],
                        "status": setup["status"],
                        "liquidity_level": setup.get("liquidity_level"),
                        "liquidity_type": setup.get("liquidity_type"),
                        "sweep_low": setup.get("sweep_low"),
                        "sweep_date": setup.get("sweep_date"),
                        "fvg_low": setup.get("fvg_low"),
                        "fvg_high": setup.get("fvg_high"),
                        "fvg_status": setup.get("fvg_status"),
                        "buy_price": setup.get("buy_price"),
                        "stop_loss": setup.get("stop_loss"),
                        "target": setup.get("target"),
                        "risk_reward": setup.get("risk_reward"),
                        "first_seen_date": bar_date,
                        "last_updated_date": bar_date,
                        "promoted_from_presetup": False,
                        "alerted_keys": [],
                        "transition_history": [
                            {
                                "date": bar_date,
                                "stage": setup["stage"],
                                "status": setup["status"],
                                "fvg_status": setup.get("fvg_status"),
                                "cmp": setup.get("cmp"),
                            }
                        ],
                    }
                    self.active_signals[key] = rec
                    al = self._emit_alert_if_new(rec, setup, bar_date)
                    if al:
                        new_alerts.append(al)
                else:
                    # Update existing record in-place (zero duplicates)
                    rec = existing
                    prev_stage = rec.get("stage")
                    prev_status = rec.get("status")
                    prev_fvg = rec.get("fvg_status")

                    if prev_stage == "PRE-SETUP BUY" and setup["stage"] == "CONFIRMED BUY":
                        rec["promoted_from_presetup"] = True

                    rec["stage"] = setup["stage"]
                    rec["status"] = setup["status"]
                    rec["liquidity_level"] = setup.get("liquidity_level")
                    rec["liquidity_type"] = setup.get("liquidity_type")
                    rec["sweep_low"] = setup.get("sweep_low") or rec.get("sweep_low")
                    rec["sweep_date"] = setup.get("sweep_date") or rec.get("sweep_date")
                    rec["fvg_low"] = setup.get("fvg_low")
                    rec["fvg_high"] = setup.get("fvg_high")
                    rec["fvg_status"] = setup.get("fvg_status")
                    rec["buy_price"] = setup.get("buy_price")
                    rec["stop_loss"] = setup.get("stop_loss")
                    rec["target"] = setup.get("target")
                    rec["risk_reward"] = setup.get("risk_reward")
                    rec["last_updated_date"] = bar_date

                    if (
                        prev_stage != setup["stage"]
                        or prev_status != setup["status"]
                        or prev_fvg != setup.get("fvg_status")
                    ):
                        rec.setdefault("transition_history", []).append({
                            "date": bar_date,
                            "stage": setup["stage"],
                            "status": setup["status"],
                            "fvg_status": setup.get("fvg_status"),
                            "cmp": setup.get("cmp"),
                        })

                    al = self._emit_alert_if_new(rec, setup, bar_date)
                    if al:
                        new_alerts.append(al)

                # Attach lifecycle metadata back onto the setup object for UI display
                setup["signal_id"] = rec["signal_id"]
                setup["first_seen_date"] = rec["first_seen_date"]
                setup["promoted_from_presetup"] = bool(rec.get("promoted_from_presetup"))
                setup["transition_count"] = len(rec.get("transition_history", []))

            # Expire active setups in the scanned universe on this timeframe that disappeared from detected_setups
            to_expire = [
                k for k, rec in self.active_signals.items()
                if rec.get("timeframe") == tf_norm
                and k not in seen_keys
                and (scanned_symbols is None or rec.get("symbol") in scanned_symbols)
            ]

            for k in to_expire:
                rec = self.active_signals.pop(k)
                sym = rec["symbol"]
                candles = candle_map.get(sym)
                latest_bar = candles[-1] if candles else None
                cur_date = scan_date or (_bar_key(latest_bar[0]) if latest_bar else rec.get("last_updated_date", ""))

                outcome = "Expired (Inactive)"
                if latest_bar:
                    bar_h = float(latest_bar[2])
                    bar_c = float(latest_bar[4])
                    sl = float(rec.get("stop_loss") or 0.0)
                    sw_low = float(rec.get("sweep_low") or 0.0)
                    fvg_low = rec.get("fvg_low")
                    tgt = float(rec.get("target") or 0.0)

                    bars_age = self._count_bars_between(candles, rec.get("first_seen_date"), cur_date)
                    if sl > 0 and bar_c < sl:
                        outcome = "Invalidated (Stop Broken)"
                    elif sw_low > 0 and bar_c < sw_low:
                        outcome = "Invalidated (Sweep Low Broken)"
                    elif fvg_low is not None and rec.get("stage") == "CONFIRMED BUY" and bar_c < float(fvg_low):
                        outcome = "Invalidated (FVG Violated)"
                    elif tgt > 0 and bar_h >= tgt:
                        outcome = "Target Reached (BSL Taken)"
                    elif bars_age >= LIQ_MAX_SETUP_AGE_BARS:
                        outcome = "Expired (Outdated)"

                rec["closed_date"] = cur_date
                rec["outcome"] = outcome
                rec.setdefault("transition_history", []).append({
                    "date": cur_date,
                    "stage": "EXPIRED",
                    "status": outcome,
                    "fvg_status": rec.get("fvg_status"),
                    "cmp": float(latest_bar[4]) if latest_bar else None,
                })
                self.history.insert(0, rec)

            if len(self.history) > LIQ_MAX_HISTORY_RECORDS:
                self.history = self.history[:LIQ_MAX_HISTORY_RECORDS]

            self._save()

            return {
                "new_alerts": new_alerts,
                "active_count": sum(1 for r in self.active_signals.values() if r.get("timeframe") == tf_norm),
                "history_count": len(self.history),
            }

    def get_snapshot(self, timeframe: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
        tf_norm = _format_tf_label(timeframe) if timeframe else None
        with self._lock:
            hist = [
                h for h in self.history
                if tf_norm is None or h.get("timeframe") == tf_norm
            ][:limit]
            al = [
                a for a in self.alerts
                if tf_norm is None or a.get("timeframe") == tf_norm
            ][:limit]
            active = [
                v for v in self.active_signals.values()
                if tf_norm is None or v.get("timeframe") == tf_norm
            ]
            return {
                "active": active,
                "history": hist,
                "alerts": al,
            }
