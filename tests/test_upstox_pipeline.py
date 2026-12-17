from datetime import datetime, timezone, timedelta
import gzip
import json
from app.instruments import resolve_watchlist, decode_master_payload
from app.upstox_feed import ClosedFiveMinuteBuilder, extract_tick, extract_minute_candle, MinuteCandle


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


def test_extract_v3_full_feed_and_reject_missing_volume():
    payload = {"fullFeed":{"marketFF":{"ltpc":{"ltp":101.5,"ltt":"1797500000000"},"vtt":"12000"}}}
    assert extract_tick("NSE_EQ|X", payload) == (101.5,1797500000000,12000)
    assert extract_tick("NSE_EQ|X", {"fullFeed":{"marketFF":{"ltpc":{"ltp":101}}}}) is None


def test_five_minute_builder_emits_only_complete_bucket():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = int(datetime(2026,12,17,4,0,tzinfo=timezone.utc).timestamp()*1000)
    out = []
    # first tick establishes vtt baseline; subsequent minute ticks add one unit
    for minute in range(6):
        out += builder.on_tick(key,100+minute,base+minute*60_000,1000+minute)
    assert len(out) == 1
    candle = out[0]
    assert candle.start == datetime(2026,12,17,4,0,tzinfo=timezone.utc)
    assert candle.open == 100
    assert candle.close == 104
    assert candle.volume == 4


def test_incomplete_or_gapped_five_minute_bucket_is_not_emitted():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = int(datetime(2026,12,17,4,0,tzinfo=timezone.utc).timestamp()*1000)
    out = []
    for minute in [0,1,2,4,5,6]:
        out += builder.on_tick(key,100+minute,base+minute*60_000,1000+minute)
    assert out == []


def test_feed_reset_discards_partial_bar_state():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = int(datetime(2026,12,17,4,0,tzinfo=timezone.utc).timestamp()*1000)
    builder.on_tick(key,100,base,1000)
    builder.on_tick(key,101,base+60_000,1001)
    builder.reset(key)
    out = []
    for minute in range(6):
        out += builder.on_tick(key,110+minute,base+minute*60_000,2000+minute)
    assert len(out) == 1
    assert out[0].volume == 4


def test_builder_discards_partial_bar_after_out_of_order_tick():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = int(datetime(2026,12,17,4,0,tzinfo=timezone.utc).timestamp()*1000)
    builder.on_tick(key,100,base,1000)
    builder.on_tick(key,101,base+60_000,1001)
    # Out-of-order timestamp must not mutate the active candle.
    assert builder.on_tick(key,99,base+30_000,1002) == []
    assert builder.on_tick(key,102,base+120_000,1003) == []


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


def test_authoritative_i1_builder_rejects_missing_minute():
    builder = ClosedFiveMinuteBuilder()
    key = "NSE_EQ|TEST"
    base = datetime(2026,12,17,4,0,tzinfo=timezone.utc)
    out = []
    for i in [0,1,3,4,5]:
        start = base + __import__("datetime").timedelta(minutes=i)
        out.extend(builder.on_minute(MinuteCandle(key,start,100,101,99,100,10)))
    assert out == []


def test_official_gzip_instrument_master_is_decompressed():
    raw = json.dumps([{"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"ABC","instrument_key":"NSE_EQ|ABC"}]).encode()
    assert decode_master_payload(gzip.compress(raw))[0]["trading_symbol"] == "ABC"


def test_plain_json_instrument_master_is_also_supported():
    raw = json.dumps([{"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"ABC","instrument_key":"NSE_EQ|ABC"}]).encode()
    assert decode_master_payload(raw)[0]["instrument_key"] == "NSE_EQ|ABC"
