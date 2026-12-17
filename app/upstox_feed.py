from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math


@dataclass(frozen=True)
class MinuteCandle:
    instrument_key: str
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class Candle:
    instrument_key: str
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


def extract_minute_candle(instrument_key: str, feed: dict) -> MinuteCandle | None:
    """Extract the latest Upstox V3 I1 snapshot and its actual one-minute volume."""
    full = feed.get("fullFeed", feed)
    if not isinstance(full, dict):
        return None
    # NSE equities/futures use marketFF; index feed variants may use indexFF.
    market = full.get("marketFF") or full.get("indexFF") or full
    if not isinstance(market, dict):
        return None
    market_ohlc = market.get("marketOHLC", {})
    rows = market_ohlc.get("ohlc", []) if isinstance(market_ohlc, dict) else []
    candidates = []
    for row in rows:
        if not isinstance(row, dict) or row.get("interval") != "I1":
            continue
        try:
            raw_stamp = row["ts"]
            try:
                stamp = int(float(raw_stamp))
                seconds = stamp / 1000 if abs(stamp) >= 100_000_000_000 else stamp
                start = datetime.fromtimestamp(seconds, tz=timezone.utc)
            except (TypeError, ValueError, OverflowError, OSError):
                start = datetime.fromisoformat(str(raw_stamp).replace("Z", "+00:00"))
                if start.tzinfo is None:
                    continue
                start = start.astimezone(timezone.utc)
            if start.second or start.microsecond:
                continue
            start = start.replace(second=0, microsecond=0)
            stamp = int(start.timestamp() * 1000)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        candidates.append((stamp, row, start))
    if not candidates:
        return None
    stamp, row, start = max(candidates, key=lambda item: item[0])
    try:
        o, h, low, close = (float(row[k]) for k in ("open", "high", "low", "close"))
        raw_volume = float(row["vol"])
        if not math.isfinite(raw_volume) or not raw_volume.is_integer():
            return None
        volume = int(raw_volume)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (not all(math.isfinite(v) for v in (o, h, low, close))
            or min(o, h, low, close) <= 0 or volume < 0
            or h < max(o, close, low) or low > min(o, close, h)):
        return None
    return MinuteCandle(instrument_key, start, o, h, low, close, volume)


class ClosedFiveMinuteBuilder:
    """Aggregate authoritative exchange-stamped I1 candles into completed 5m bars.

    Repeated I1 updates replace the same minute snapshot; their volumes are not
    summed. A 5m bar is emitted at the first snapshot of the next 5m bucket and
    only if all five constituent minute intervals were observed.
    """

    def __init__(self):
        self._state: dict[str, dict] = {}

    def reset(self, instrument_key: str) -> None:
        """Discard partial minute/5m state after a feed gap or reconnect."""
        self._state.pop(instrument_key, None)

    def on_minute(self, minute: MinuteCandle) -> list[Candle]:
        key = minute.instrument_key
        state = self._state.setdefault(key, {"current": None, "bucket": None, "minutes": []})
        current: MinuteCandle | None = state["current"]
        if current is None:
            state["current"] = minute
            return []
        if minute.start < current.start:
            return []
        if minute.start == current.start:
            # Same-minute feed messages are cumulative OHLC snapshots.
            state["current"] = MinuteCandle(
                key, minute.start, current.open,
                max(current.high, minute.high), min(current.low, minute.low),
                minute.close, max(current.volume, minute.volume)
            )
            return []

        emitted = self._accept_completed_minute(current, state, minute.start)
        state["current"] = minute
        return emitted

    def _accept_completed_minute(
        self, minute: MinuteCandle, state: dict, next_minute_start: datetime
    ) -> list[Candle]:
        bucket = minute.start.replace(minute=(minute.start.minute // 5) * 5, second=0, microsecond=0)
        next_bucket = next_minute_start.replace(
            minute=(next_minute_start.minute // 5) * 5, second=0, microsecond=0
        )
        active = state["bucket"]
        if active is None:
            state["bucket"] = bucket
            state["minutes"] = [minute]
        elif bucket != active:
            # A skipped 5m bucket invalidates the old partial group.
            state["bucket"] = bucket
            state["minutes"] = [minute]
        else:
            prior = state["minutes"]
            if minute.start != prior[-1].start + timedelta(minutes=1):
                # Any missing I1 minute invalidates the entire 5m bar.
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
