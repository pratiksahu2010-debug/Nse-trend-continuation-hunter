# NSE Trend Continuation Hunter (Bot 3)

Independent NSE F&O **signal-only** engine. It does not import, call, or share strategy state with Momentum Explosion or Liquidity Sweep bots.

## Runtime design

- Python 3.11, one Render Free web service, FastAPI health endpoint and one in-process market-data supervisor.
- Neon PostgreSQL for durable signal deduplication, lifecycle, cooldowns and service state.
- Upstox official Python SDK `MarketDataStreamerV3` (V3 protobuf decoding is handled by the SDK).
- Telegram alerts; no order endpoints or order-placement code are included.
- IST session logic; decisions only on locally completed 5-minute candles. The 15-minute context is built only from three completed 5-minute candles.

## Strategy modules

**A — Trend Continuation (not pullback):** established directional trend, EMA 9/21 alignment and slope, session VWAP, ADX/DI confirmation, and a fresh close beyond the prior short continuation range. It does not require a retrace to EMA 9/21. A leg-level cooldown prevents repeated alerts.

**B — Consolidation Breakout:** 3–8 completed compact candles inside an established trend, then a completed close outside the range with directional DI/ADX and participation confirmation.

Indicators are deliberately limited to EMA 9, EMA 21, session VWAP, ADX 14, DI+/DI−, ATR 14 and RVOL 20. No MACD, RSI, Bollinger Bands or Supertrend.

## Important Render Free limitation

Render Free web services can spin down after inactivity and do not provide an always-on guarantee. An outbound Upstox WebSocket does not guarantee that the service stays awake. Therefore this plan is suitable for development/validation, **not a dependable production market-feed host**. Use an always-on paid instance or another continuously running host for reliable intraday operation. The health endpoint is not a market-data keepalive mechanism.

## Setup

1. Create a Neon PostgreSQL database and copy its pooled or direct connection string. Keep it secret.
2. Set Render environment variables from `.env.example`. Set `DATABASE_URL`, `UPSTOX_ACCESS_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and a comma-separated `WATCHLIST_SYMBOLS`.
3. `WATCHLIST_SYMBOLS` must contain NSE underlying symbols supported by your Upstox account, e.g. `RELIANCE,HDFCBANK,ICICIBANK`. The app resolves them against the daily Upstox JSON BOD instrument master; it does not hardcode or guess instrument keys.
4. Deploy the repo to Render. Build: `pip install -r requirements.txt`; start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
5. Configure a fresh Upstox access token each trading day as required by Upstox's token expiry. The service fails closed when the token is missing/expired or feed is stale.
6. Run tests locally: `pytest -q`.

## Safety and operating assumptions

- `SIGNAL_ONLY=true` and `ORDERS_ENABLED=false` are enforced. This code has no order placement implementation.
- Underlying technical levels are not option premium levels. This first release alerts on the underlying and optionally identifies the nearest eligible option from the instrument master; it does not fabricate option bid/ask, Greeks, premium stop, or lot cost.
- No signal is emitted during warm-up, on incomplete candles, on stale feeds, or without sufficient indicator history.
- Validate the strategy on timestamped historical data and out-of-sample periods before relying on alerts. Backtest results are not included and profitability is not claimed.
- This is a production-oriented initial implementation, but live deployment is **not certified** until you provide credentials, run integration tests against your Upstox account, verify instrument resolution, and complete historical walk-forward validation.

## Health

- `GET /ping`: health only; never scans or generates signals.
- `GET /health`: reports service, DB and feed status without exposing secrets.
- `GET /`: service identity.
