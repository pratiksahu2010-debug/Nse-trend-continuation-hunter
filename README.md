# NSE Trend Continuation Hunter — Bot 3

Independent NSE F&O signal-only project. It does not share code or strategy state with Momentum Explosion or Liquidity Sweep bots.

## Strategy engines
- **A — Pure Trend Continuation:** EMA 9/21 alignment and slope, session VWAP, ADX/DI, directional structure and a fresh close beyond a recent 3-bar continuation level. It does not require a pullback to EMA 9/21.
- **B — Consolidation Breakout:** 3–8 compact completed bars in a directional trend, then a confirmed close outside the range.
- Indicators: EMA9, EMA21, session VWAP, ADX14, DI+/DI−, ATR14, RVOL20 only.

## Runtime
Python 3.11, FastAPI, Neon PostgreSQL, Upstox Python SDK V3 dependency, Telegram Bot API. Order placement is deliberately absent. SIGNAL_ONLY must be true and ORDERS_ENABLED false.

## Render Free warning
Render Free can spin down and does not guarantee continuous WebSocket uptime. This configuration is for deployment smoke tests and development, not reliable live intraday feed coverage. Use an always-on instance for dependable market-hours streaming. /ping is health-only and never triggers a scan.

## Current implementation status
Strategy calculations, separate A/B evaluators, indicator calculations, database schema/persistence helper, Telegram message formatter, health endpoints and starter unit tests are committed. **Live Upstox feed ingestion, BOD instrument-master resolution, historical warm-up, candle-volume aggregation, lifecycle/cooldown orchestration and end-to-end integration tests are not yet complete. Do not deploy this commit as a live signal bot.** The repository is being built in stages; passing unit tests alone is not production certification.

## Setup when integration is completed
1. Create Neon PostgreSQL and set DATABASE_URL with SSL.
2. Set a valid Upstox OAuth access token and Telegram credentials as Render environment variables.
3. Set WATCHLIST_SYMBOLS to supported NSE underlyings; instrument keys must be resolved from the official daily instrument master, never guessed.
4. Deploy with render.yaml; run pytest -q.
5. Complete chronological walk-forward testing including spread, slippage, latency and option contract costs before relying on signals.

## Endpoints
GET /ping is health-only. GET /health reports configuration presence only. No secrets are returned.
