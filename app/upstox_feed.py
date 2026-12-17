from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any


def _get(obj: Any, *path: str, default=None):
    value = obj
    for key in path:
        if isinstance(value, dict):
            value = value.get(key)
        else:
            value = getattr(value, key, None)
        if value is None:
            return default
    return value


def extract_tick(instrument_key: str, feed: dict) -> tuple[float, int, int] | None:
    """Return (ltp, exchange_trade_time_ms, cumulative_day_volume) from a V3 full feed."""
    full = feed.get("fullFeed", feed)
    market = full.get("marketFF", full) if isinstance(full, dict) else {}
    ltpc = market.get("ltpc") or full.get("ltpc") or {}
    ltp = ltpc.get("ltp")
    ltt = ltpc.get("ltt")
    vtt = market.get("vtt", full.get("vtt"))
    if ltp is None or ltt is None or vtt is None:
        return None
    try:
        price = float(ltp)
        timestamp_ms = int(float(ltt))
        cumulative_volume = int(float(vtt))
    except (TypeError, ValueError, OverflowError):
        return None
    if price <= 0 or timestamp_ms <= 0 or cumulative_volume < 0:
        return None
    return price, timestamp_ms, cumulative_volume


@dataclass(frozen=True)
class MinuteCandle:
    instrument_key: str
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


def extract_minute_candle(instrument_key: str, feed: dict) -> MinuteCandle | None:
    """Extract the latest exchange-stamped I1 OHLC snapshot and its actual minute volume."""
    full = feed.get("fullFeed", feed)
    if not isinstance(full, dict):
        return None
    market = full.get("marketFF", full)
    if not isinstance(market, dict):
        return None
    market_ohlc = market.get("marketOHLC", {})
    rows = market_ohlc.get("ohlc", []) if isinstance(market_ohlc, dict) else []
    candidates = [row for row in rows if isinstance(row, dict) and row.get("interval") == "I1"]
    if not candidates:
        return None
    row = max(candidates, key=lambda x: int(float(x.get("ts", 0) or 0)))
    try:
        stamp = int(float(row["ts"]))
        # Upstox V3 timestamps are epoch milliseconds.
        start = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).replace(second=0, microsecond=0)
        o, h, low, close = (float(row[k]) for k in ("open", "high", "low", "close"))
        volume = int(row["vol"])
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None
    if min(o, h, low, close) <= 0 or volume < 0 or h < max(o, close, low) or low > min(o, close, h):
        return None
    return MinuteCandle(instrument_key, start, o, h, low, close, volume)


@dataclass(frozen=True)
class Candle:
    instrument_key: str
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass
class _Minute:
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int

    def add(self, price: float, volume: int) -> None:
        self.high = max(self.high, price)
        self.low = min(self.low, price)
        self.close = price
        self.volume += volume


class ClosedFiveMinuteBuilder:
    """Builds 5m bars from exchange-time ticks and cumulative day volume.

    The first cumulative-volume observation is a baseline, not traded volume.
    A 5m bar is emitted only when all five constituent minute buckets exist.
    Missing minutes and reconnect gaps therefore cannot create fabricated bars.
    """

    def __init__(self):
        self._state: dict[str, dict] = {}
        self._minute_state: dict[str, dict] = {}

    @staticmethod
    def _minute_start(ts: datetime) -> datetime:
        return ts.replace(second=0, microsecond=0)

    def reset_volume_baseline(self, instrument_key: str) -> None:
        state = self._state.get(instrument_key)
        if state is not None:
            state["last_vtt"] = None

    def reset(self, instrument_key: str) -> None:
        """Discard partial minute/5m state after a feed gap or reconnect."""
        self._state.pop(instrument_key, None)
        self._minute_state.pop(instrument_key, None)

    def on_minute(self, minute: MinuteCandle) -> list[Candle]:
        """Aggregate authoritative Upstox I1 snapshots; volume is minute total, not tick delta."""
        key = minute.instrument_key
        state = self._minute_state.setdefault(key, {"current": None, "bucket": None, "minutes": []})
        current = state["current"]
        if current is None:
            state["current"] = minute
            return []
        if minute.start < current.start:
            return []
        if minute.start == current.start:
            # Feed updates are snapshots of the same minute: replace open/close/volume,
            # while retaining observed extremes in case the provider snapshot regresses.
            state["current"] = MinuteCandle(
                key, minute.start, current.open,
                max(current.high, minute.high), min(current.low, minute.low),
                minute.close, max(current.volume, minute.volume)
            )
            return []
        emitted = self._accept_authoritative_minute(current, state, minute.start)
        state["current"] = minute
        return emitted

    def _accept_authoritative_minute(self, minute: MinuteCandle, state: dict,
                                    next_minute_start: datetime) -> list[Candle]:
        bucket = minute.start.replace(minute=(minute.start.minute // 5) * 5, second=0, microsecond=0)
        next_bucket = next_minute_start.replace(
            minute=(next_minute_start.minute // 5) * 5, second=0, microsecond=0
        )
        active = state["bucket"]
        if active is None:
            state["bucket"] = bucket
            state["minutes"] = [minute]
        elif bucket != active:
            # A gap crossed a 5m boundary: discard the incomplete previous group.
            state["bucket"] = bucket
            state["minutes"] = [minute]
        else:
            prior = state["minutes"]
            if minute.start != prior[-1].start + timedelta(minutes=1):
                state["minutes"] = [minute]
            else:
                state["minutes"].append(minute)

        if next_bucket == bucket:
            return []
        prior = state["minutes"]
        result: list[Candle] = []
        if len(prior) == 5 and all(
            prior[i].start == bucket + timedelta(minutes=i) for i in range(5)
        ):
            result.append(Candle(
                minute.instrument_key, bucket, prior[0].open,
                max(x.high for x in prior), min(x.low for x in prior),
                prior[-1].close, sum(x.volume for x in prior)
            ))
        state["bucket"] = next_bucket
        state["minutes"] = []
        return result

    def on_tick(self, instrument_key: str, ltp: float, ltt_ms: int, vtt: int) -> list[Candle]:
        if ltp <= 0 or ltt_ms <= 0 or vtt < 0:
            return []
        ts = datetime.fromtimestamp(ltt_ms / 1000, tz=timezone.utc)
        minute_start = self._minute_start(ts)
        state = self._state.setdefault(instrument_key, {
            "last_vtt": None, "minute": None, "five_start": None, "minutes": []
        })

        previous_vtt = state["last_vtt"]
        state["last_vtt"] = vtt
        # A counter rollback means session reset or reconnect ambiguity. Never
        # turn the new counter value into a fictitious burst of volume.
        delta = 0 if previous_vtt is None or vtt < previous_vtt else vtt - previous_vtt

        emitted: list[Candle] = []
        current: _Minute | None = state["minute"]
        if current is None:
            state["minute"] = _Minute(minute_start, ltp, ltp, ltp, ltp, delta)
            return emitted

        if minute_start < current.start:
            # Out-of-order exchange ticks are ignored.
            return emitted
        if minute_start == current.start:
            current.add(ltp, delta)
            return emitted

        # Close the previous minute only when a later exchange-time minute arrives.
        emitted.extend(self._accept_minute(instrument_key, current, state, minute_start))
        state["minute"] = _Minute(minute_start, ltp, ltp, ltp, ltp, delta)
        return emitted

    def _accept_minute(self, key: str, minute: _Minute, state: dict,
                       next_minute_start: datetime | None = None) -> list[Candle]:
        bucket = minute.start.replace(minute=(minute.start.minute // 5) * 5, second=0, microsecond=0)
        five_start = state["five_start"]
        if five_start is None:
            state["five_start"] = bucket
            state["minutes"] = [minute]
            return []
        if bucket != five_start:
            # A missing-minute jump: discard the incomplete prior 5m bucket.
            state["five_start"] = bucket
            state["minutes"] = [minute]
            return []
        state["minutes"].append(minute)
        next_bucket = (next_minute_start or minute.start).replace(
            minute=((next_minute_start or minute.start).minute // 5) * 5,
            second=0, microsecond=0
        )
        if next_minute_start is None or next_bucket == five_start:
            return []
        prior = state["minutes"]
        result: list[Candle] = []
        if len(prior) == 5 and all(
            prior[i].start == five_start + timedelta(minutes=i) for i in range(5)
        ):
            result.append(Candle(
                key, five_start, prior[0].open, max(x.high for x in prior),
                min(x.low for x in prior), prior[-1].close,
                sum(x.volume for x in prior),
            ))
        state["five_start"] = next_bucket
        state["minutes"] = []
        return result

    def flush(self, instrument_key: str) -> list[Candle]:
        """Explicitly close the current minute; intended for deterministic tests only."""
        state = self._state.get(instrument_key)
        if not state or state["minute"] is None:
            return []
        minute = state["minute"]
        state["minute"] = None
        return self._accept_minute(instrument_key, minute, state)
