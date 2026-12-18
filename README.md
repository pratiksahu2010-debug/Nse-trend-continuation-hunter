# NSE Trend Continuation Hunter — Bot 3

Independent NSE F&O signal-only project. It does not share code or strategy state with Momentum Explosion or Liquidity Sweep bots.

## Strategy engines
- **A — Pure Trend Continuation:** EMA 9/21 alignment and slope, session VWAP, ADX/DI, directional structure and a fresh close beyond a recent 3-bar continuation level. It does not require a pullback to EMA 9/21.
- **B — Consolidation Breakout:** 3–8 compact completed bars in a directional trend, then a confirmed close outside the range.
- Indicators: EMA9, EMA21, session VWAP, ADX14, DI+/DI−, ATR14, RVOL20 only.

## Signal quality scoring
Both modules share a dynamic 100-point quality score. EMA trend, VWAP and DI alignment are mandatory; ADX strength/slope, RVOL, candle-body quality, 15-minute context and EMA extension contribute variable points. The default 75-point threshold now filters weaker qualifying setups rather than every gated setup receiving a high fixed base score.

## Runtime
Python 3.11, FastAPI, Neon PostgreSQL, Upstox Python SDK V3 dependency, Telegram Bot API. Order placement is deliberately absent. SIGNAL_ONLY must be true and ORDERS_ENABLED false. The HTTP listener starts immediately; database setup, instrument resolution and historical warm-up run in the background. `/ping` remains available for liveness while `/health` stays `not_ready` until the database and live feed are ready.

## Render Free warning and market-session keepalive
Render Free can spin down after inactivity and does not guarantee continuous WebSocket uptime. The scheduled GitHub Actions workflow `market-session-keepalive.yml` sends `/ping` every ten minutes from 07:30 to 15:30 IST on weekdays and checks `/health`; starting before market open prevents the service from idling through the pre-market gap and reduces Render Free spin-down risk without paid infrastructure. GitHub scheduled runs can be delayed or dropped, so this is best-effort only and does not provide production-grade uptime. Use an always-on instance for dependable market-hours streaming. `/ping` is liveness-only and never triggers a scan. The `/health` response includes minute-update, discarded-update, queue-drop, ingestion-error, persistence-error, completed-5m-candle, strategy-invocation, signal-creation, strategy-failure, worker-liveness and Telegram-delivery counters so feed activity can be distinguished from strategy filtering.

## Current implementation status
Strategy calculations, separate A/B evaluators, indicator calculations, database helpers, Telegram formatter and health endpoints are committed. The current stage adds the official NSE BOD JSON resolver (including a check for an active NSE futures underlying), the official SDK's MarketDataStreamerV3 wrapper, V3 full-feed parsing, a closed 5-minute OHLCV builder based on exchange-stamped I1 one-minute candles and their authoritative minute volumes, and bounded historical 5m warm-up from Upstox V3 before streaming. The builder discards partial buckets and invalidates state on reconnect; the NSE BOD resolver correctly decompresses the official gzip master and maps index watchlist aliases to the nearest active futures contract so index RVOL uses traded futures volume; the live ingestion runtime persists closed bars to Neon. **Now wired:** completed 5m candles trigger both enabled strategy evaluators inside the configured NSE session; signals are persisted with a durable cooldown and unique-candle deduplication; Telegram delivery uses a PostgreSQL outbox with exponential retry. Messages explicitly identify CALL/PUT as underlying bias only because no option contract/strike/premium selector is connected. **The strategy now builds 15m context only from three consecutive completed 5m bars, rejects non-finite or misaligned OHLCV, and includes a chronological underlying-only holdout replay. Still required before production: live Upstox payload/session verification, reconnect and queue-pressure soak tests, real Neon/Telegram end-to-end validation, an out-of-sample dataset review with realistic symbol-specific costs, and deployment verification. Do not treat CI success as production certification.** Passing unit tests alone is not production certification.

## Setup when integration is completed
1. Create Neon PostgreSQL and set DATABASE_URL with SSL.
2. Set a valid Upstox OAuth access token and Telegram credentials as Render environment variables.
3. Set WATCHLIST_SYMBOLS to supported NSE underlyings; instrument keys must be resolved from the official daily instrument master, never guessed.
4. Deploy with render.yaml; run pytest -q.
5. Complete chronological walk-forward testing including spread, slippage, latency and option contract costs before relying on signals.

## Endpoints
GET /ping is liveness-only. GET /health reports database connectivity, Upstox WebSocket authorization/connection diagnostics, instrument warm-up, readiness and live-processing counters. No secrets or authorized socket URLs are returned. HEAD / returns HTTP 200 for platform probes.


## Chronological research backtest
Export 5-minute underlying candles to CSV with columns:
`symbol,start,open,high,low,close,volume` (timestamps should include timezone information).
Run:

```bash
python -m app.backtest candles.csv --cost-bps 10 --max-hold-bars 24 --output results.json
```

The replay evaluates only information available through each completed candle, enters at the next candle open, applies a conservative stop-first rule when stop and target are both touched in one bar, and reports Module A/B separately plus per-symbol results, MAE/MFE and net R. The final 30% of each symbol's chronology is the test segment; the first 70% is reserved as warm-up/training history and is not counted as test trades. This is an underlying-only proxy, not an option-premium backtest. The default 10 bps is an explicit editable cost assumption, not a claim about actual fills. Use clean, exchange-session-aligned historical data and realistic instrument-specific costs before interpreting results.

### Backtest data-quality and portfolio rules
- Input timestamps must be timezone-aware and represent regular NSE 5-minute candle starts (09:15 through 15:25 IST, weekdays). Invalid OHLCV rows and out-of-session rows are rejected.
- Signals are skipped if the recent 90-bar window contains an intraday 5-minute data gap. A simulated open trade exits at the previous completed close if a gap appears while it is active; positions do not carry across sessions.
- Module A and Module B results are reported independently. The combined portfolio permits only one open position per underlying symbol; when both modules trigger at the same entry time, the higher-scoring candidate is selected. This is a research portfolio rule, not a live execution rule.
- T1 touched is diagnostic only; the replay does not model partial exits. Costs are a single round-trip basis-point assumption on underlying notional, not broker-specific charges or option bid/ask spreads.
- Upstox historical-candle and instrument-master downloads retry transient transport errors, HTTP 429 and common 5xx responses up to three attempts, respecting a bounded Retry-After delay.
- Backtest CSV timestamps without an explicit timezone are rejected rather than silently interpreted as UTC.


## Production startup gates added
- `APP_ENV=production` now requires Neon/PostgreSQL with `sslmode=require` or stronger, Upstox credentials, Telegram credentials and a non-empty watchlist. Missing integrations stop startup instead of leaving a green but inactive service.
- Production startup requires at least 90 completed historical 5m candles for every resolved instrument. If the Upstox V3 WebSocket is temporarily unavailable, the HTTP service stays available in a degraded state; /health remains not_ready and no live strategy signals are generated until the feed reconnects.
- The live evaluator rejects a recent 90-bar window containing missing intraday bars, invalid timestamps or off-session candles.
- Historical warm-up rejects timezone-naive timestamps and out-of-session/weekend candles.
- `/ping` remains a liveness-only endpoint. `/health` reports readiness separately.
- Render Free remains a smoke-test tier only: it can sleep and cannot guarantee continuous market-hours feed coverage. Use an always-on worker/service for production signal coverage.


## Default 70-symbol NSE F&O universe

The default scanner universe contains 70 liquid, widely followed NSE F&O underlyings across banking/financials, IT, telecom, industrials, energy, consumer, auto, pharma and metals. The six original core symbols are retained. The configured list is a starting universe, not a promise that every symbol is currently eligible or equally liquid.

`RELIANCE, HDFCBANK, ICICIBANK, SBIN, INFY, TCS, AXISBANK, KOTAKBANK, INDUSINDBK, BAJFINANCE, BAJAJFINSV, SHRIRAMFIN, CHOLAFIN, MUTHOOTFIN, PFC, RECLTD, BHARTIARTL, LT, ADANIENT, ADANIPORTS, ADANIPOWER, NTPC, POWERGRID, ONGC, COALINDIA, ITC, HINDUNILVR, NESTLEIND, BRITANNIA, TATACONSUM, TITAN, TRENT, ASIANPAINT, ULTRACEMCO, GRASIM, MARUTI, M&M, TMPV, BAJAJ-AUTO, EICHERMOT, HEROMOTOCO, TVSMOTOR, ASHOKLEY, SUNPHARMA, DRREDDY, CIPLA, DIVISLAB, APOLLOHOSP, TATASTEEL, JSWSTEEL, HINDALCO, VEDL, JINDALSTEL, BEL, HAL, BHEL, SIEMENS, ABB, POLYCAB, WIPRO, TECHM, HCLTECH, LTM, PERSISTENT, CUMMINSIND, AMBUJACEM, COCHINSHIP, BHARATFORG, DLF, GODREJCP`

The default `MAX_SYMBOLS` cap is 70 (hard configurable ceiling 100). `WATCHLIST_SYMBOLS` overrides the default list; `MAX_SYMBOLS` can deliberately reduce the active count. At startup, the resolver checks each stock against the official daily NSE instrument master and requires a corresponding active futures underlying before the equity instrument is subscribed. Any unresolved symbol in production blocks readiness rather than silently reducing the watchlist. Refresh the official instrument master daily and review NSE F&O additions/removals before changing the list.

Scale in production by monitoring per-symbol tick freshness, completed-bar coverage, missing-minute counts, queue age/drops, CPU/memory and reconnect frequency. A 70-symbol configuration is not a claim of 70-symbol feed quality until it has passed a full market-session soak test. Keep signal-only mode enabled and order placement disabled.


### December 2026 instrument-master corrections

The watchlist uses `LTM` for the renamed IT company and `COCHINSHIP` as the F&O replacement for ACC. NSE notified that COCHINSHIP F&O contracts would be available from April 1, 2026, subject to the stated eligibility cycle. Both names still must resolve against the daily Upstox/NSE instrument master at each startup.
