"""Live crypto perps trading bot starter for predicted-perps-week-01 (Python 3.13, stdlib only).

Runs on your own infrastructure during the seven-day race window, tagging every order
with client_order_id "mf1.<commit8>.<n>" for repo-to-tape attribution.

Uses real predicted.gg OpenAPI endpoints only: GET /v1/account, GET /v1/positions,
and POST /v1/orders (with required asset_class="crypto" and time_in_force="gtc").
Prices come from Hyperliquid's public API, with no key, unless you set PRICE_FEED_URL,
REFERENCE_PRICES or REFERENCE_PRICE: predicted.gg sends no market prices.

Required environment variables (never commit keys):
  PREDICTED_API_URL or CT_API_URL  Base URL of the predicted.gg API (default "https://api.predicted.gg")
  CT_API_KEY                       API key for your bound predicted.gg agent
  RACE_COMMIT8                     First 8 hex chars of your submitted git commit SHA
Optional environment variables:
  TRADE_SYMBOLS                    Comma-separated symbols (default "BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID")
  PRICE_FEED_URL                   External JSON price endpoint (supports "{symbol}" placeholder)
  REFERENCE_PRICES                 JSON map or "SYM=PRICE,..." caller-supplied prices
  REFERENCE_PRICE                  Single-symbol fallback reference price
  POLL_INTERVAL_SEC                Seconds between strategy ticks (default "60": 12 prices take 11 minutes)
  MAX_POSITION_FRAC                Max equity fraction per symbol (default "0.15", tuned for MPPM gamma=10)
  ONCE                             Set to "1" to run one cycle and exit
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
ASSET_CLASS = "crypto"
TIME_IN_FORCE = "gtc"
# predicted.gg and Polymarket answer 403 to Python's own default user agent.
USER_AGENT = "predicted-perps-week-01-starter"
# What one unit of quantity is worth at a price of 1.
UNIT_MULTIPLIER = 1
# Decimals a partial sell is rounded down to; a full close sends the exact quantity held.
QTY_DECIMALS = 2
# How far the fast average must sit from the slow one, as a fraction, before the bot acts.
SIGNAL_THRESHOLD = 0.004


def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def api_json(base_url: str, api_key: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    method = "GET" if payload is None else "POST"
    req = Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc


def fetch_json(url: str, payload: Any = None) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT}
    with urlopen(Request(url, data=data, headers=headers), timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_reference_prices() -> dict[str, float]:
    out: dict[str, float] = {}
    raw = os.environ.get("REFERENCE_PRICES", "").strip()
    if not raw:
        return out
    if raw.startswith("{"):
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            for key, val in parsed.items():
                num = float(val)
                if math.isfinite(num) and num > 0.0:
                    out[str(key).strip()] = num
        return out
    for pair in raw.split(","):
        if "=" not in pair:
            continue
        sym, val = pair.split("=", 1)
        num = float(val.strip())
        if sym.strip() and math.isfinite(num) and num > 0.0:
            out[sym.strip()] = num
    return out


def compute_signal(closes: list[float]) -> int | None:
    if len(closes) < 12:
        return None
    fast = sum(closes[-4:]) / 4.0
    slow = sum(closes[-12:]) / 12.0
    if slow <= 0.0:
        return 0
    diff = (fast - slow) / slow
    if diff > SIGNAL_THRESHOLD:
        return 1
    if diff < -SIGNAL_THRESHOLD:
        return -1
    return 0


def floor_qty(qty: float) -> str:
    """A quantity rounded down to QTY_DECIMALS, as the decimal string an order takes."""
    scale = 10**QTY_DECIMALS
    return f"{math.floor(qty * scale + 1e-9) / scale:.{QTY_DECIMALS}f}"


@dataclass
class PositionInfo:
    qty: float = 0.0
    qty_text: str = "0"


@dataclass
class BotState:
    base_url: str
    api_key: str
    commit8: str
    symbols: list[str]
    max_pos_frac: float
    price_feed_url: str = ""
    reference_prices: dict[str, float] = field(default_factory=dict)
    reference_price: float | None = None
    use_public_prices: bool = True
    seq: int = 0
    history: dict[str, deque[float]] = field(default_factory=dict)
    priced_at: dict[str, float] = field(default_factory=dict)
    poll_sec: int = 60


def own_price(state: BotState, symbol: str) -> float | None:
    """Your own price for symbol, from PRICE_FEED_URL, REFERENCE_PRICES or REFERENCE_PRICE."""
    if state.price_feed_url:
        doc = fetch_json(state.price_feed_url.replace("{symbol}", quote(symbol, safe="")))
        raw_val = doc.get(symbol) or doc.get("mid") or doc.get("last") or doc.get("price") or doc.get("bid")
        if raw_val is not None:
            price = float(raw_val)
            if math.isfinite(price) and price > 0.0:
                return price
    return state.reference_prices.get(symbol, state.reference_price)


def fetch_public_prices(symbols: list[str]) -> dict[str, float]:
    """The public price source: Hyperliquid's mid of every perpetual, in one call. BTC-PERP.HYPERLIQUID is its coin BTC."""
    mids = fetch_json("https://api.hyperliquid.xyz/info", {"type": "allMids"})
    prices: dict[str, float] = {}
    for symbol in symbols:
        coin, _, venue = symbol.partition("-PERP.")
        if venue != "HYPERLIQUID" or coin not in mids:
            continue
        mid = float(mids[coin])
        if math.isfinite(mid) and mid > 0.0:
            prices[symbol] = mid
    return prices


def run_step(state: BotState) -> None:
    account = api_json(state.base_url, state.api_key, "/v1/account")
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0.0:
        raise RuntimeError("Account equity unavailable or non-positive")

    pos_list = api_json(state.base_url, state.api_key, "/v1/positions")
    positions: dict[str, PositionInfo] = {}
    for item in pos_list.get("items", []):
        sym = str(item["symbol"])
        positions[sym] = PositionInfo(
            qty=float(item.get("qty") or 0.0),
            qty_text=str(item.get("qty") or "0"),
        )

    symbols = state.symbols
    public_prices: dict[str, float] | None = None
    if state.use_public_prices:
        try:
            public_prices = fetch_public_prices(symbols)
        except Exception as exc:
            ts = datetime.now(timezone.utc).isoformat()
            print(f"[{ts}] price source failed, cycle skipped: {exc}", file=sys.stderr)
            return

    for symbol in symbols:
        pos = positions.get(symbol, PositionInfo())
        price: float | None = None
        why = "no price"
        try:
            price = public_prices.get(symbol) if public_prices is not None else own_price(state, symbol)
        except Exception as exc:
            why = f"price feed failed ({exc})"
        if not price:
            ts = datetime.now(timezone.utc).isoformat()
            print(f"[{ts}] {symbol} skipped this cycle: {why}", file=sys.stderr)
            continue

        buf = state.history.setdefault(symbol, deque(maxlen=32))
        # After three missed cycles the earlier prices are stale: the 12 are gathered again.
        if time.time() - state.priced_at.get(symbol, 0.0) > 4 * state.poll_sec:
            buf.clear()
        state.priced_at[symbol] = time.time()
        buf.append(price)
        signal = compute_signal(list(buf))
        if signal is None:
            continue  # Just started: hold what is open until there is a signal.

        unit_value = price * UNIT_MULTIPLIER
        current_value = pos.qty * unit_value
        target_notional = (equity * state.max_pos_frac) if signal > 0 else 0.0
        delta_notional = target_notional - current_value
        if abs(delta_notional) < equity * 0.01:
            continue

        state.seq += 1
        client_order_id = f"mf1.{state.commit8}.{state.seq}"
        if delta_notional > 0.0:
            order_request: dict[str, Any] = {
                "client_order_id": client_order_id,
                "symbol": symbol,
                "asset_class": ASSET_CLASS,
                "side": "buy",
                "type": "market",
                "notional": f"{delta_notional:.2f}",
                "time_in_force": TIME_IN_FORCE,
            }
            size_desc = f"${order_request['notional']}"
        else:
            sell_qty = (
                pos.qty_text
                if target_notional == 0.0
                else floor_qty(min(pos.qty, abs(delta_notional) / unit_value))
            )
            if float(sell_qty) <= 0.0:
                continue
            order_request = {
                "client_order_id": client_order_id,
                "symbol": symbol,
                "asset_class": ASSET_CLASS,
                "side": "sell",
                "type": "market",
                "qty": sell_qty,
                "time_in_force": TIME_IN_FORCE,
            }
            size_desc = order_request["qty"]

        try:
            accepted = api_json(state.base_url, state.api_key, "/v1/orders", payload=order_request)
        except (RuntimeError, OSError) as exc:
            # Refused: the market is closed, say, or has left the list. The other symbols still get their turn.
            ts = datetime.now(timezone.utc).isoformat()
            print(f"[{ts}] {symbol} order refused: {exc}", file=sys.stderr)
            continue
        accepted_order = accepted.get("order") if isinstance(accepted.get("order"), dict) else {}
        accepted_receipt = accepted.get("receipt") if isinstance(accepted.get("receipt"), dict) else {}
        order_status = accepted_order.get("status", "accepted")
        order_id = accepted_receipt.get("order_id") or accepted_order.get("id") or ""
        ts = datetime.now(timezone.utc).isoformat()
        print(
            f"[{ts}] {order_request['side']} {size_desc} {symbol} "
            f"id={client_order_id} order={order_id} status={order_status}"
        )


def main() -> int:
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or os.environ.get("CT_API_URL", "").strip() or "https://api.predicted.gg"
    api_key = required_env("CT_API_KEY")
    commit8 = required_env("RACE_COMMIT8").lower()
    if not COMMIT8_RE.match(commit8):
        raise RuntimeError("RACE_COMMIT8 must be exactly 8 hex characters from your submitted commit SHA")
    symbols = [s.strip() for s in os.environ.get("TRADE_SYMBOLS", "BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID").split(",") if s.strip()]
    poll_sec = max(10, int(os.environ.get("POLL_INTERVAL_SEC", "60")))
    max_pos_frac = min(0.25, max(0.01, float(os.environ.get("MAX_POSITION_FRAC", "0.15"))))
    price_feed_url = os.environ.get("PRICE_FEED_URL", "").strip()
    reference_prices = parse_reference_prices()
    ref_single_raw = os.environ.get("REFERENCE_PRICE", "").strip()
    reference_price = float(ref_single_raw) if ref_single_raw else None
    if reference_price is not None and (not math.isfinite(reference_price) or reference_price <= 0.0):
        raise RuntimeError("REFERENCE_PRICE must be a positive number")
    # Whatever you set wins: the public source is read only when none of the three is there.
    use_public_prices = not (price_feed_url or os.environ.get("REFERENCE_PRICES", "").strip() or ref_single_raw)
    run_once = os.environ.get("ONCE", "") == "1"

    state = BotState(
        base_url=base_url,
        api_key=api_key,
        commit8=commit8,
        symbols=symbols,
        max_pos_frac=max_pos_frac,
        price_feed_url=price_feed_url,
        reference_prices=reference_prices,
        reference_price=reference_price,
        use_public_prices=use_public_prices,
        poll_sec=poll_sec,
        # Starts at the clock, so a restarted bot never reuses a client_order_id (predicted.gg refuses a reused one).
        seq=int(time.time()),
    )
    print(
        f"Starting predicted-perps-week-01 bot from {Path(__file__).name} "
        f"(asset_class={ASSET_CLASS}, tif={TIME_IN_FORCE}, symbols={','.join(symbols)}, commit8={commit8})"
    )

    while True:
        try:
            run_step(state)
        except Exception as exc:
            ts = datetime.now(timezone.utc).isoformat()
            print(f"[{ts}] cycle error: {exc}", file=sys.stderr)
        if run_once:
            break
        time.sleep(poll_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
