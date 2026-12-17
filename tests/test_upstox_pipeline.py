from datetime import datetime, timezone, timedelta
import gzip
import json

from app.instruments import resolve_watchlist, decode_master_payload
from app.upstox_feed import ClosedFiveMinuteBuilder, extract_minute_candle, MinuteCandle


def test_resolver_only_maps_current_fno_underlyings_and_indices():
    today = datetime(2026, 12, 17, tzinfo=timezone.utc).date()
    rows = [
        {"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"RELIANCE","instrument_key":"NSE_EQ|REL"},
        {"segment":"NSE_FO","instrument_type":"FUT","underlying_symbol":"RELIANCE","instrument_key":"NSE_FO|REL","expiry":int(datetime(2027,1,28,tzinfo=timezone.utc).timestamp()*1000)},
        {"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"SMALLCAP","instrument_key":"NSE_EQ|SMALL"},
        {"segment":"NSE_INDEX","instrument_type":"INDEX","trading_symbol":"NIFTY 50","instrument_key":"NSE_INDEX|Nifty 50"},
        {"segment":"NSE_FO","instrument_type":"FUT","underlying_symbol":"NIFTY","instrument_key":"NSE_FO|NIFTY-FUT","expiry":int(datetime(2027,1,28,tzinfo=timezone.utc).timestamp()*1000)},
    ]
    resolved, missing = resolve_watchlist(rows, ["RELIANCE","SMALLCAP","NIFTY 50"], today)
    assert resolved == {"NIFTY 50":"NSE_FO|NIFTY-FUT","RELIANCE":"NSE_EQ|REL"}
    assert missing == ["SMALLCAP"]


def test_expired_future_does_not_qualify_as_fno_underlying():
    today = datetime(2026,12,17,tzinfo=timezone.utc).date()
    rows = [
        {"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"ABC","instrument_key":"NSE_EQ|ABC"},
        {"segment":"NSE_FO","instrument_type":"FUT","underlying_symbol":"ABC","instrument_key":"NSE_FO|ABC-OLD","expiry":int(datetime(2026,12,10,tzinfo=timezone.utc).timestamp()*1000)},
    ]
    resolved, missing = resolve_watchlist(rows, ["ABC"], today)
    assert resolved == {}
    assert missing == ["ABC"]


def test_extract_authoritative_i1_minute_ohlcv():
    ts = int(datetime(2026,12,17,4,0,tzinfo=timezone.utc).timestamp()*1000)
    feed = {"fullFeed":{"marketFF":{"marketOHLC":{"ohlc":[
        {"interval":"1d","ts":ts-86400000,"open":95,"high":105,"low":90,"close":100,"vol":9999},
        {"interval":"I1","ts":str(ts),"open":"100","high":"102","low":"99","close":"101","vol":"45"}
    ]}}}}
    minute = extract_minute_candle("NSE_EQ|TEST", feed)
    assert minute is not None
    assert minute.start == datetime(2026,12,17,4,0,tzinfo=timezone.utc)
    assert (minute.open,minute.high,minute.low,minute.close,minute.volume) == (100,102,99,101,45)


def test_extract_rejects_missing_or_malformed_i1_volume():
    feed = {"fullFeed":{"marketFF":{"marketOHLC":{"ohlc":[
        {"interval":"I1","ts":"bad","open":100,"high":101,"low":99,"close":100,"vol":20},
        {"interval":"I1","ts":"1797480000000","open":100,"high":101,"low":99,"close":100}
    ]}}}}
    assert extract_minute_candle("NSE_EQ|TEST", feed) is None


def test_authoritative_i1_builder_emits_complete_5m_with_exact_minute_volumes():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = datetime(2026,12,17,4,0,tzinfo=timezone.utc)
    out = []
    for i in range(6):
        start = base + timedelta(minutes=i)
        minute = MinuteCandle(key,start,100+i,102+i,99+i,101+i,10+i)
        out.extend(builder.on_minute(minute))
    assert len(out) == 1
    candle = out[0]
    assert candle.start == base
    assert candle.open == 100
    assert candle.high == 106
    assert candle.low == 99
    assert candle.close == 105
    assert candle.volume == sum(range(10,15))


def test_same_minute_snapshots_update_not_double_count_volume():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = datetime(2026,12,17,4,0,tzinfo=timezone.utc)
    assert builder.on_minute(MinuteCandle(key,base,100,101,99,100,10)) == []
    assert builder.on_minute(MinuteCandle(key,base,100,102,98,101,12)) == []
    state = builder._state[key]
    assert state["current"].volume == 12
    assert state["current"].high == 102
    assert state["current"].low == 98


def test_authoritative_i1_builder_rejects_missing_minute():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = datetime(2026,12,17,4,0,tzinfo=timezone.utc)
    out = []
    for i in [0,1,3,4,5]:
        start = base + timedelta(minutes=i)
        out.extend(builder.on_minute(MinuteCandle(key,start,100,101,99,100,10)))
    assert out == []


def test_feed_reset_discards_partial_authoritative_bar_state():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = datetime(2026,12,17,4,0,tzinfo=timezone.utc)
    builder.on_minute(MinuteCandle(key,base,100,101,99,100,10))
    builder.on_minute(MinuteCandle(key,base+timedelta(minutes=1),100,101,99,100,10))
    builder.reset(key)
    out = []
    for i in range(6):
        start = base + timedelta(minutes=i)
        out.extend(builder.on_minute(MinuteCandle(key,start,100+i,101+i,99+i,100+i,10)))
    assert len(out) == 1
    assert out[0].volume == 50


def test_official_gzip_instrument_master_is_decompressed():
    raw = json.dumps([{"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"ABC","instrument_key":"NSE_EQ|ABC"}]).encode()
    assert decode_master_payload(gzip.compress(raw))[0]["trading_symbol"] == "ABC"


def test_plain_json_instrument_master_is_also_supported():
    raw = json.dumps([{"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"ABC","instrument_key":"NSE_EQ|ABC"}]).encode()
    assert decode_master_payload(raw)[0]["instrument_key"] == "NSE_EQ|ABC"


def test_extract_accepts_iso8601_i1_timestamp_and_rejects_non_finite_prices():
    feed = {"fullFeed":{"marketFF":{"marketOHLC":{"ohlc":[
        {"interval":"I1","ts":"2026-12-17T09:15:00+05:30","open":100,"high":101,"low":99,"close":100,"vol":20}
    ]}}}}
    minute = extract_minute_candle("NSE_EQ|TEST", feed)
    assert minute is not None
    assert minute.start == datetime(2026,12,17,3,45,tzinfo=timezone.utc)
    feed["fullFeed"]["marketFF"]["marketOHLC"]["ohlc"][0]["open"] = float("nan")
    assert extract_minute_candle("NSE_EQ|TEST", feed) is None


def test_extract_rejects_non_finite_volume():
    feed = {"fullFeed":{"marketFF":{"marketOHLC":{"ohlc":[
        {"interval":"I1","ts":"1797480000000","open":100,"high":101,"low":99,"close":100,"vol":float("nan")}
    ]}}}}
    assert extract_minute_candle("NSE_EQ|TEST", feed) is None
