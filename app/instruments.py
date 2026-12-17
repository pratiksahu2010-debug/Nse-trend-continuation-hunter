from __future__ import annotations

import gzip
import logging
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)
NSE_BOD_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"


def _rows(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        # Accept documented JSON arrays and common wrapped exports without
        # silently accepting arbitrary malformed payloads.
        for key in ("data", "instruments", "records"):
            value = payload.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    raise ValueError("Unrecognized Upstox instrument-master JSON structure")


def resolve_watchlist(rows: list[dict], symbols: list[str], today=None) -> tuple[dict[str, str], list[str]]:
    """Resolve symbols to cash/index instrument keys; only retain active F&O underlyings."""
    today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
    wanted = {s.strip().upper() for s in symbols if s.strip()}
    equities: dict[str, dict] = {}
    indices: dict[str, dict] = {}
    active_fo: set[str] = set()

    for row in rows:
        segment = str(row.get("segment", "")).upper()
        kind = str(row.get("instrument_type", "")).upper()
        symbol = str(row.get("trading_symbol") or row.get("underlying_symbol") or "").upper()
        key = row.get("instrument_key")
        if not key or not symbol:
            continue
        if segment == "NSE_EQ" and kind == "EQ":
            equities[symbol] = row
        elif segment == "NSE_INDEX" and kind == "INDEX":
            indices[symbol] = row
        elif segment == "NSE_FO" and kind == "FUT":
            expiry = row.get("expiry")
            try:
                exp_date = datetime.fromtimestamp(float(expiry) / 1000, tz=timezone.utc).date()
            except (TypeError, ValueError, OSError):
                continue
            if exp_date >= today:
                active_fo.add(str(row.get("underlying_symbol", "")).upper())

    resolved: dict[str, str] = {}
    missing: list[str] = []
    for symbol in sorted(wanted):
        if symbol in indices:
            resolved[symbol] = str(indices[symbol]["instrument_key"])
        elif symbol in equities and symbol in active_fo:
            resolved[symbol] = str(equities[symbol]["instrument_key"])
        else:
            missing.append(symbol)
    return resolved, missing


async def load_nse_instruments(url: str = NSE_BOD_URL) -> list[dict]:
    """Download and parse the official daily NSE BOD master."""
    timeout = httpx.Timeout(30.0, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        response = await client.get(url, headers={"Accept": "application/json"})
        response.raise_for_status()
        raw = response.content
    if raw[:2] == b"\\x1f\\x8b":
        raw = gzip.decompress(raw)
    import json
    return _rows(json.loads(raw))


async def resolve_symbols(symbols: list[str]) -> tuple[dict[str, str], list[str]]:
    rows = await load_nse_instruments()
    resolved, missing = resolve_watchlist(rows, symbols)
    logger.info("Upstox BOD resolution: %d resolved, %d unresolved", len(resolved), len(missing))
    if missing:
        logger.warning("Unresolved or non-F&O watchlist symbols: %s", ", ".join(missing))
    return resolved, missing
