from datetime import datetime, timezone
from app.instruments import resolve_watchlist
from app.upstox_feed import ClosedFiveMinuteBuilder, extract_tick


def test_resolver_only_maps_current_fno_underlyings_and_indices():
    today = datetime(2026, 12, 17, tzinfo=timezone.utc).date()
    rows = [
        {"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"RELIANCE","instrument_key":"NSE_EQ|REL"},
        {"segment":"NSE_FO","instrument_type":"FUT","underlying_symbol":"RELIANCE","instrument_key":"NSE_FO|REL","expiry":int(datetime(2027,1,28,tzinfo=timezone.utc).timestamp()*1000)},
        {"segment":"NSE_EQ","instrument_type":"EQ","trading_symbol":"SMALLCAP","instrument_key":"NSE_EQ|SMALL"},
        {"segment":"NSE_INDEX","instrument_type":"INDEX","trading_symbol":"NIFTY 50","instrument_key":"NSE_INDEX|Nifty 50"},
    ]
    resolved, missing = resolve_watchlist(rows, ["RELIANCE","SMALLCAP","NIFTY 50"], today)
    assert resolved == {"NIFTY 50":"NSE_INDEX|Nifty 50","RELIANCE":"NSE_EQ|REL"}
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
