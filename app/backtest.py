"""Chronological, underlying-only replay for Module A and Module B.

CSV columns: symbol,start,open,high,low,close,volume. Timestamps must be
timezone-aware. Only regular NSE 5-minute candles are accepted. Signals are
evaluated at a completed candle close and entered at the immediately following
5-minute bar open. Ambiguous stop/target bars resolve stop first.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from app.strategy import evaluate
from app.consolidation import evaluate_consolidation

IST = ZoneInfo("Asia/Kolkata")
PRICE_COLUMNS = ("open", "high", "low", "close", "volume")


def _parse_aware_timestamp(value):
    try:
        stamp = pd.Timestamp(value)
        if stamp.tzinfo is None:
            return pd.NaT
        return stamp.tz_convert("UTC")
    except (TypeError, ValueError, OverflowError):
        return pd.NaT


def prepare_symbol_frame(raw: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Normalize and validate candles; return (valid frame, rejected row count)."""
    frame = raw.copy()
    original_count = len(frame)
    frame["start"] = frame["start"].map(_parse_aware_timestamp)
    for col in PRICE_COLUMNS:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["start", *PRICE_COLUMNS])
    if frame.empty:
        return frame.reset_index(drop=True), original_count
    frame = frame.sort_values("start").drop_duplicates("start", keep="last")
    numeric = frame[list(PRICE_COLUMNS)].to_numpy(dtype=float)
    finite = pd.Series([all(math.isfinite(v) for v in row) for row in numeric],
                       index=frame.index)
    valid = finite
    valid &= (frame[["open", "high", "low", "close"]].gt(0).all(axis=1))
    valid &= frame["volume"].ge(0)
    valid &= frame["high"].ge(frame[["open", "close", "low"]].max(axis=1))
    valid &= frame["low"].le(frame[["open", "close", "high"]].min(axis=1))

    local = frame["start"].dt.tz_convert(IST)
    valid &= local.dt.weekday.lt(5)
    valid &= local.dt.minute.mod(5).eq(0)
    valid &= local.dt.second.eq(0) & local.dt.microsecond.eq(0)
    minute_of_day = local.dt.hour * 60 + local.dt.minute
    valid &= minute_of_day.ge(9 * 60 + 15) & minute_of_day.le(15 * 60 + 25)
    frame = frame.loc[valid].reset_index(drop=True)
    return frame, original_count - len(frame)


def _recent_intraday_gap(history: pd.DataFrame, lookback: int = 90) -> bool:
    starts = pd.to_datetime(history.start.tail(lookback), utc=True).tolist()
    for previous, current in zip(starts, starts[1:]):
        previous_local = previous.tz_convert(IST)
        current_local = current.tz_convert(IST)
        if previous_local.date() == current_local.date():
            if current - previous != pd.Timedelta(minutes=5):
                return True
    return False


def simulate_candidate(candidate, future: pd.DataFrame, cost_bps: float = 10.0,
                       max_hold_bars: int = 24) -> dict | None:
    if future.empty:
        return None
    if cost_bps < 0 or not math.isfinite(cost_bps) or max_hold_bars < 1:
        raise ValueError("cost_bps must be finite/non-negative and max_hold_bars positive")
    signal_start = pd.Timestamp(candidate.candle_time)
    next_start = pd.Timestamp(future.iloc[0].start)
    if next_start != signal_start + pd.Timedelta(minutes=5):
        return None
    if next_start.tzinfo is None or signal_start.tzinfo is None:
        return None
    if next_start.tz_convert(IST).date() != signal_start.tz_convert(IST).date():
        return None

    side = 1 if candidate.direction == "CALL" else -1
    entry = float(future.iloc[0].open)
    stop = float(candidate.underlying_stop)
    target1 = float(candidate.target1)
    target2 = float(candidate.target2)
    risk = side * (entry - stop)
    if not all(math.isfinite(v) for v in (entry, stop, target1, target2)):
        return None
    if risk <= 0 or side * (target2 - entry) <= 0:
        return None

    bars = future.iloc[:max_hold_bars]
    exit_price = float(bars.iloc[-1].close)
    exit_reason = "TIME"
    t1_hit = False
    mae = 0.0
    mfe = 0.0
    entry_day = next_start.tz_convert(IST).date()
    previous_bar = None
    exit_time = pd.Timestamp(bars.iloc[-1].start) + pd.Timedelta(minutes=5)

    for bar in bars.itertuples(index=False):
        bar_start = pd.Timestamp(bar.start)
        local_day = bar_start.tz_convert(IST).date()
        if local_day != entry_day:
            if previous_bar is not None:
                exit_price = float(previous_bar.close)
                exit_reason = "SESSION_END"
                exit_time = pd.Timestamp(previous_bar.start) + pd.Timedelta(minutes=5)
            break
        if previous_bar is not None and bar_start != pd.Timestamp(previous_bar.start) + pd.Timedelta(minutes=5):
            exit_price = float(previous_bar.close)
            exit_reason = "DATA_GAP"
            exit_time = pd.Timestamp(previous_bar.start) + pd.Timedelta(minutes=5)
            break

        exit_time = bar_start + pd.Timedelta(minutes=5)
        if side == 1:
            mae = max(mae, entry - float(bar.low))
            mfe = max(mfe, float(bar.high) - entry)
            stop_hit = float(bar.low) <= stop
            target_hit = float(bar.high) >= target2
            t1_hit = t1_hit or float(bar.high) >= target1
            if stop_hit:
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
    costs = entry * cost_bps / 10000.0
    net = gross - costs
    return {
        "symbol": candidate.symbol, "module": candidate.module,
        "direction": candidate.direction, "score": int(candidate.score),
        "signal_time": signal_start.isoformat(),
        "entry_time": next_start.isoformat(), "exit_time": exit_time.isoformat(),
        "entry": entry, "exit": exit_price, "exit_reason": exit_reason,
        "t1_touched": bool(t1_hit), "gross_points": gross,
        "estimated_cost_points": costs, "net_points": net,
        "risk_points": risk, "net_r": net / risk,
        "mae_points": mae, "mfe_points": mfe,
    }


def build_combined_portfolio(trades: list[dict]) -> list[dict]:
    """One concurrent underlying position per symbol; highest score wins ties."""
    ordered = sorted(trades, key=lambda t: (
        t["entry_time"], -t["score"], t["symbol"], t["module"]
    ))
    accepted: list[dict] = []
    available_at: dict[str, str] = {}
    for trade in ordered:
        symbol = trade["symbol"]
        if trade["entry_time"] < available_at.get(symbol, ""):
            continue
        accepted.append(trade)
        available_at[symbol] = trade["exit_time"]
    return accepted


def run_backtest(data: pd.DataFrame, cost_bps: float = 10.0,
                 max_hold_bars: int = 24, train_fraction: float = 0.70) -> list[dict]:
    required = {"symbol", "start", "open", "high", "low", "close", "volume"}
    missing = required - set(data.columns)
    if missing:
        raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))
    if not 0.5 <= train_fraction < 1.0:
        raise ValueError("train_fraction must be in [0.5, 1)")
    if cost_bps < 0 or not math.isfinite(cost_bps):
        raise ValueError("cost_bps must be finite and non-negative")
    if max_hold_bars < 1:
        raise ValueError("max_hold_bars must be at least 1")

    all_trades: list[dict] = []
    for symbol, raw in data.groupby("symbol", sort=True):
        frame, _rejected_rows = prepare_symbol_frame(raw)
        if len(frame) < 100:
            continue
        split = int(len(frame) * train_fraction)
        blocked_until: dict[tuple[str, str], int] = {}
        for i in range(90, len(frame) - 1):
            history = frame.iloc[:i + 1]
            if _recent_intraday_gap(history):
                continue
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
                    blocked_until[key] = i + 6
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
    if args.cost_bps < 0 or not math.isfinite(args.cost_bps) or args.max_hold_bars < 1:
        parser.error("--cost-bps must be finite/non-negative and --max-hold-bars must be positive")
    data = pd.read_csv(args.csv)
    trades = run_backtest(data, args.cost_bps, args.max_hold_bars)
    combined = build_combined_portfolio(trades)
    report = {
        "warning": "Underlying-only research replay; not option premium P&L or a live execution simulation.",
        "assumptions": {"entry": "next consecutive 5m bar open",
                        "same_bar_stop_target": "stop first",
                        "intraday_data_gap": "exit at previous completed bar close",
                        "session_boundary": "exit at previous session close",
                        "one_open_position_per_symbol_in_combined": True,
                        "cost_bps": args.cost_bps, "max_hold_bars": args.max_hold_bars,
                        "train_fraction": 0.70},
        "combined_test": summarize(combined),
        "independent_module_events": summarize(trades),
        "by_module_independent": {m: summarize([t for t in trades if t["module"] == m])
                                  for m in sorted({t["module"] for t in trades})},
        "by_symbol_combined": {s: summarize([t for t in combined if t["symbol"] == s])
                               for s in sorted({t["symbol"] for t in combined})},
        "overlap_events_excluded_from_combined": len(trades) - len(combined),
        "trades_combined": combined,
        "trades_independent_modules": trades,
    }
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items()
                      if k not in ("trades_combined", "trades_independent_modules")}, indent=2))


if __name__ == "__main__":
    main()
