"""Chronological, underlying-only replay for Module A and Module B.

CSV input columns: symbol,start,open,high,low,close,volume.
Signals are evaluated at a completed candle close and entered at the next bar open.
If stop and target are both touched in one bar, stop is assumed first.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from app.strategy import evaluate
from app.consolidation import evaluate_consolidation


def simulate_candidate(candidate, future: pd.DataFrame, cost_bps: float = 10.0,
                       max_hold_bars: int = 24) -> dict | None:
    if future.empty:
        return None
    signal_start = pd.Timestamp(candidate.candle_time)
    next_start = pd.Timestamp(future.iloc[0].start)
    if next_start != signal_start + pd.Timedelta(minutes=5):
        return None
    if next_start.date() != signal_start.date():
        return None
    side = 1 if candidate.direction == "CALL" else -1
    entry = float(future.iloc[0].open)
    stop = float(candidate.underlying_stop)
    target1 = float(candidate.target1)
    target2 = float(candidate.target2)
    risk = side * (entry - stop)
    if risk <= 0 or side * (target2 - entry) <= 0:
        return None

    bars = future.iloc[:max_hold_bars]
    exit_price = float(bars.iloc[-1].close)
    exit_reason = "TIME"
    t1_hit = False
    mae = 0.0
    mfe = 0.0
    entry_day = pd.Timestamp(future.iloc[0].start).date()
    previous_bar = None
    for bar in bars.itertuples(index=False):
        if pd.Timestamp(bar.start).date() != entry_day:
            if previous_bar is not None:
                exit_price = float(previous_bar.close)
                exit_reason = "SESSION_END"
            break
        # Track excursions on the underlying, measured from next-bar-open entry.
        if side == 1:
            mae = max(mae, entry - float(bar.low))
            mfe = max(mfe, float(bar.high) - entry)
            stop_hit = float(bar.low) <= stop
            target_hit = float(bar.high) >= target2
            t1_hit = t1_hit or float(bar.high) >= target1
            if stop_hit:  # Conservative stop-first resolution on ambiguous bars.
                exit_price = min(float(bar.open), stop)
                exit_reason = "STOP"
                break
            if target_hit:
                exit_price = target2
                exit_reason = "TARGET2"
                break
        else:
            mae = max(mae, float(bar.high) - entry)
            mfe = max(mfe, entry - float(bar.low))
            stop_hit = float(bar.high) >= stop
            target_hit = float(bar.low) <= target2
            t1_hit = t1_hit or float(bar.low) <= target1
            if stop_hit:
                exit_price = max(float(bar.open), stop)
                exit_reason = "STOP"
                break
            if target_hit:
                exit_price = target2
                exit_reason = "TARGET2"
                break
        previous_bar = bar

    gross = side * (exit_price - entry)
    costs = entry * max(0.0, cost_bps) / 10000.0
    net = gross - costs
    return {
        "symbol": candidate.symbol, "module": candidate.module,
        "direction": candidate.direction, "score": int(candidate.score),
        "signal_time": candidate.candle_time.isoformat(),
        "entry_time": pd.Timestamp(future.iloc[0].start).isoformat(),
        "entry": entry, "exit": exit_price, "exit_reason": exit_reason,
        "t1_touched": bool(t1_hit), "gross_points": gross,
        "estimated_cost_points": costs, "net_points": net,
        "risk_points": risk, "net_r": net / risk,
        "mae_points": mae, "mfe_points": mfe,
    }


def run_backtest(data: pd.DataFrame, cost_bps: float = 10.0,
                 max_hold_bars: int = 24, train_fraction: float = 0.70) -> list[dict]:
    required = {"symbol", "start", "open", "high", "low", "close", "volume"}
    missing = required - set(data.columns)
    if missing:
        raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))
    if not 0.5 <= train_fraction < 1.0:
        raise ValueError("train_fraction must be in [0.5, 1)")
    if cost_bps < 0:
        raise ValueError("cost_bps cannot be negative")
    if max_hold_bars < 1:
        raise ValueError("max_hold_bars must be at least 1")
    all_trades: list[dict] = []
    for symbol, raw in data.groupby("symbol", sort=True):
        frame = raw.copy()
        frame["start"] = pd.to_datetime(frame["start"], utc=True, errors="coerce")
        for col in ("open", "high", "low", "close", "volume"):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
        frame = frame.dropna(subset=["start", "open", "high", "low", "close", "volume"])
        frame = frame.sort_values("start").drop_duplicates("start", keep="last").reset_index(drop=True)
        if len(frame) < 100:
            continue
        split = int(len(frame) * train_fraction)
        blocked_until: dict[tuple[str, str], int] = {}
        for i in range(90, len(frame) - 1):
            history = frame.iloc[:i + 1]
            evaluators = (("A_TREND_CONTINUATION", evaluate),
                          ("B_CONSOLIDATION_BREAKOUT", evaluate_consolidation))
            for module, fn in evaluators:
                candidates = fn(history, str(symbol), 75)
                for candidate in candidates:
                    key = (module, candidate.direction)
                    if i < split or i <= blocked_until.get(key, -1):
                        continue
                    trade = simulate_candidate(candidate, frame.iloc[i + 1:],
                                               cost_bps, max_hold_bars)
                    if trade is None:
                        continue
                    trade["phase"] = "TEST"
                    trade["symbol"] = str(symbol)
                    all_trades.append(trade)
                    blocked_until[key] = i + max(1, int(30 / 5))
    return all_trades


def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0, "win_rate_pct": 0.0, "expectancy_r": 0.0,
                "profit_factor": 0.0, "net_points": 0.0}
    winners = [t for t in trades if t["net_points"] > 0]
    losers = [t for t in trades if t["net_points"] < 0]
    gross_win = sum(t["net_points"] for t in winners)
    gross_loss = abs(sum(t["net_points"] for t in losers))
    return {
        "trades": len(trades),
        "win_rate_pct": round(100 * len(winners) / len(trades), 2),
        "expectancy_r": round(sum(t["net_r"] for t in trades) / len(trades), 4),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else None,
        "net_points": round(sum(t["net_points"] for t in trades), 4),
        "avg_mae_points": round(sum(t["mae_points"] for t in trades) / len(trades), 4),
        "avg_mfe_points": round(sum(t["mfe_points"] for t in trades) / len(trades), 4),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE Trend Continuation chronological replay")
    parser.add_argument("csv", type=Path)
    parser.add_argument("--cost-bps", type=float, default=10.0,
                        help="Estimated round-trip underlying cost in basis points")
    parser.add_argument("--max-hold-bars", type=int, default=24)
    parser.add_argument("--output", type=Path, default=Path("backtest_results.json"))
    args = parser.parse_args()
    if args.cost_bps < 0 or args.max_hold_bars < 1:
        parser.error("--cost-bps must be non-negative and --max-hold-bars must be positive")
    data = pd.read_csv(args.csv)
    trades = run_backtest(data, args.cost_bps, args.max_hold_bars)
    report = {
        "warning": "Underlying-only research replay; not option premium P&L or a live execution simulation.",
        "assumptions": {"entry": "next 5m bar open", "same_bar_stop_target": "stop first",
                        "cost_bps": args.cost_bps, "max_hold_bars": args.max_hold_bars,
                        "train_fraction": 0.70},
        "overall_test": summarize(trades),
        "by_module": {m: summarize([t for t in trades if t["module"] == m])
                      for m in sorted({t["module"] for t in trades})},
        "by_symbol": {s: summarize([t for t in trades if t["symbol"] == s])
                      for s in sorted({t["symbol"] for t in trades})},
        "trades": trades,
    }
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "trades"}, indent=2))


if __name__ == "__main__":
    main()
