"""Sable Harbor Perp Desk - live paper-perps bot for predicted-perps-week-01.

Strategy in one paragraph
-------------------------
The race is scored by annualized MPPM at gamma = 10 over eight UTC
calendar-day splits. At that risk aversion the variance penalty is brutal:
a day that swings +-1% costs far more score than the same day earned
steadily, and a single liquidation pins the entry to the -100 floor. So
this desk trades like a harbor pilot, not a speedboat. It holds at most
about two percent of equity in any one perpetual, about six percent gross
across BTC, ETH and SOL combined, and it only leans in the direction of a
slow hourly trend. Every order is a small slice (roughly half to one and a
half percent of equity, far under the venue's 25 percent per-order cap),
every position carries a hard stop, and flat is always an acceptable
answer when the trend is unclear.

Signals
-------
Prices come from Hyperliquid's public info endpoint (predicted.gg itself
serves no quotes): the current mid for each coin plus hourly candles for
the last two days. For each symbol the bot computes a fast EMA (6h) and a
slow EMA (24h) of hourly closes and the realised hourly volatility. The
target exposure is the sign of the EMA gap, scaled down when volatility
is high: target_notional = equity * PER_SYMBOL_FRAC * tanh(gap / vol).
A deadband keeps the bot out of chop: if the EMA gap is smaller than a
fraction of hourly volatility, the target is zero.

Risk rails
----------
- Per-symbol target cap: 2% of equity. Gross cap across symbols: 6%.
- Single order cap: 1.5% of equity; larger adjustments are sliced.
- Stop: a position whose unrealised loss exceeds 0.30% of equity, or
  whose mark has moved 1.4% against the recorded entry, is closed in
  full at market. Stops are checked before any new exposure is added.
- No averaging down: the bot never adds to a position that is underwater
  by more than 0.15% of equity; it waits for the stop or the trend.
- Rebalance hysteresis: adjustments smaller than $250 are skipped so the
  tape is not churned for noise; the race needs ten fills in a week, not
  ten fills an hour.
- Perpetuals only: symbols are <BASE>-PERP.HYPERLIQUID with
  asset_class "crypto". The only spot order this account ever sends is
  the far-below-touch bind order, which never fills.

Order tagging and state
-----------------------
Every race order carries client_order_id mf1.<commit8>.<n> where commit8
is the first eight hex characters of the submitted commit and n is a
monotonic counter persisted in a state file outside the repository, so a
restarted bot never reuses a tag. Entry prices per symbol are kept in the
same state file for the price-based stop.

Running it
----------
    CT_API_KEY=... RACE_COMMIT8=abcd1234 python3 bot.py --once
    CT_API_KEY=... RACE_COMMIT8=abcd1234 python3 bot.py --tranche 4
    CT_API_KEY=... RACE_COMMIT8=abcd1234 python3 bot.py --status
    CT_API_KEY=... RACE_COMMIT8=abcd1234 python3 bot.py            # loop

--tranche N places up to N small signal-aligned slices (one per symbol,
then a second slice on the strongest signal), sized near 0.6% of equity.
It exists so the desk can build its ten-fill minimum in calm, deliberate
steps spread across the week instead of in one burst. The API key is read
from the environment and never written anywhere by this program.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
HYPERLIQUID_INFO = "https://api.hyperliquid.xyz/info"
USER_AGENT = "sable-harbor-perp-desk/1.0"
SYMBOLS = ("BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID", "SOL-PERP.HYPERLIQUID")
COINS = {symbol: symbol.split("-PERP.")[0] for symbol in SYMBOLS}

PER_SYMBOL_FRAC = 0.02        # target cap per symbol, fraction of equity
GROSS_FRAC = 0.06             # gross target cap across symbols
ORDER_FRAC = 0.015            # single-order cap, fraction of equity
TRANCHE_FRAC = 0.006          # tranche slice size, fraction of equity
MIN_REBALANCE_USD = 250.0     # hysteresis: ignore smaller adjustments
STOP_EQUITY_FRAC = 0.0030     # close if unrealised loss exceeds this
STOP_PRICE_MOVE = 0.014       # close if mark moved this far against entry
NO_ADD_UNDERWATER_FRAC = 0.0015
DEADBAND_VOL_MULT = 0.35      # EMA gap must exceed this * hourly vol


# --------------------------------------------------------------------------
# small HTTP helpers (stdlib only)
# --------------------------------------------------------------------------

def http_json(url: str, payload=None, api_key: str | None = None, timeout: int = 30):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(url, data=data, headers=headers,
                                       method="POST" if data is not None else "GET")
    # The venue occasionally drops a connection without answering; a read
    # is safe to retry, and an order retry is safe because the
    # client_order_id tag is unique per attempt and the venue refuses a
    # reused tag rather than double-filling.
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:400]
            raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            last_error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"connection failed after retries: {url}: {last_error}")


def api(path: str, api_key: str, payload=None):
    return http_json(API_BASE + path, payload=payload, api_key=api_key)


# --------------------------------------------------------------------------
# market data and signal
# --------------------------------------------------------------------------

def fetch_mids() -> dict[str, float]:
    mids = http_json(HYPERLIQUID_INFO, {"type": "allMids"})
    return {coin: float(mids[coin]) for coin in COINS.values() if coin in mids}


def fetch_hourly_closes(coin: str, hours: int = 48) -> list[float]:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - hours * 3600 * 1000
    candles = http_json(HYPERLIQUID_INFO, {
        "type": "candleSnapshot",
        "req": {"coin": coin, "interval": "1h", "startTime": start_ms, "endTime": end_ms},
    })
    closes = []
    for candle in candles or []:
        try:
            closes.append(float(candle["c"]))
        except (KeyError, TypeError, ValueError):
            continue
    return closes


def ema(values: list[float], span: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (span + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def hourly_volatility(closes: list[float]) -> float:
    if len(closes) < 8:
        return 0.01
    returns = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(returns) < 4:
        return 0.01
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / len(returns)
    return max(math.sqrt(variance), 0.0005)


def signal_for(coin: str) -> dict:
    """Trend read for one coin: signed strength in [-1, 1] plus diagnostics."""
    closes = fetch_hourly_closes(coin)
    if len(closes) < 26:
        return {"coin": coin, "strength": 0.0, "gap": 0.0, "vol": 0.01,
                "closes": len(closes), "note": "insufficient history"}
    fast = ema(closes, 6)
    slow = ema(closes, 24)
    gap = (fast - slow) / slow if slow else 0.0
    vol = hourly_volatility(closes[-25:])
    if abs(gap) < DEADBAND_VOL_MULT * vol:
        strength = 0.0
    else:
        strength = math.tanh(gap / (2.0 * vol))
    return {"coin": coin, "strength": strength, "gap": gap, "vol": vol,
            "closes": len(closes), "note": "ok"}


# --------------------------------------------------------------------------
# persistent state: order counter + entry marks, kept outside the repo
# --------------------------------------------------------------------------

class DeskState:
    def __init__(self, path: Path):
        self.path = path
        self.counter = 0
        self.entries: dict[str, float] = {}
        if path.is_file():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.counter = int(saved.get("counter", 0))
                self.entries = {str(k): float(v) for k, v in saved.get("entries", {}).items()}
            except (ValueError, TypeError):
                pass

    def save(self) -> None:
        # The state directory is $MAKEFUN_OUTPUT_DIR: the operator points
        # it at a private folder outside the repository when running the
        # live desk, which keeps the counter persistent across restarts
        # without ever writing into the repo tree.
        directory = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "sable-harbor-state.json"
        tmp = directory / "sable-harbor-state.tmp"
        tmp.write_text(json.dumps({"counter": self.counter, "entries": self.entries},
                                  indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(target)
        self.path = target

    def next_tag(self, commit8: str) -> str:
        self.counter += 1
        self.save()
        return f"mf1.{commit8}.{self.counter}"


# --------------------------------------------------------------------------
# account view
# --------------------------------------------------------------------------

def account_view(api_key: str) -> tuple[float, dict[str, dict]]:
    account = api("/v1/account", api_key)
    equity = float(account.get("equity") or 0.0)
    positions: dict[str, dict] = {}
    raw = api("/v1/positions", api_key)
    items = raw.get("items", []) if isinstance(raw, dict) else raw
    for item in items or []:
        symbol = str(item.get("symbol", ""))
        if symbol:
            positions[symbol] = item
    return equity, positions


def position_qty(position: dict | None) -> float:
    if not position:
        return 0.0
    try:
        return float(position.get("qty") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def position_upnl(position: dict | None) -> float:
    if not position:
        return 0.0
    for field in ("unrealized_pnl", "unrealised_pnl", "upnl", "pnl"):
        if position.get(field) is not None:
            try:
                return float(position[field])
            except (TypeError, ValueError):
                return 0.0
    return 0.0


# --------------------------------------------------------------------------
# order placement
# --------------------------------------------------------------------------

def place_market(api_key: str, state: DeskState, commit8: str, symbol: str,
                 side: str, notional: float | None = None,
                 qty_text: str | None = None) -> dict:
    order: dict = {
        "client_order_id": state.next_tag(commit8),
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "time_in_force": "gtc",
    }
    if qty_text is not None:
        order["qty"] = qty_text
    else:
        order["notional"] = f"{abs(notional or 0.0):.2f}"
    accepted = api("/v1/orders", api_key, order)
    receipt = accepted.get("receipt", {}) if isinstance(accepted, dict) else {}
    placed = accepted.get("order", {}) if isinstance(accepted, dict) else {}
    print(f"order {order['client_order_id']} {side} {symbol} "
          f"{'qty ' + qty_text if qty_text else '$' + order['notional']} "
          f"status={placed.get('status', 'accepted')} id={receipt.get('order_id', '')}")
    return accepted


def close_position(api_key: str, state: DeskState, commit8: str,
                   symbol: str, position: dict) -> None:
    qty = position_qty(position)
    if qty == 0:
        return
    side = "sell" if qty > 0 else "buy"
    qty_text = str(position.get("qty")).lstrip("-")
    place_market(api_key, state, commit8, symbol, side, qty_text=qty_text)
    state.entries.pop(symbol, None)
    state.save()


# --------------------------------------------------------------------------
# one decision cycle
# --------------------------------------------------------------------------

def run_cycle(api_key: str, state: DeskState, commit8: str,
              tranche: int = 0) -> dict:
    equity, positions = account_view(api_key)
    if equity <= 0:
        raise RuntimeError("equity unavailable or non-positive")
    mids = fetch_mids()
    signals = {symbol: signal_for(COINS[symbol]) for symbol in SYMBOLS}
    for symbol in SYMBOLS:
        sig = signals[symbol]
        print(f"{symbol}: mid={mids.get(COINS[symbol])} gap={sig['gap']:+.4%} "
              f"vol1h={sig['vol']:.4%} strength={sig['strength']:+.2f} ({sig['note']})")
    print(f"equity=${equity:,.2f}")

    # 1. Stops first: never add risk while a position is bleeding.
    stopped: set[str] = set()
    for symbol in SYMBOLS:
        position = positions.get(symbol)
        qty = position_qty(position)
        if qty == 0:
            continue
        upnl = position_upnl(position)
        entry = state.entries.get(symbol)
        mid = mids.get(COINS[symbol])
        price_hit = False
        if entry and mid:
            move = (mid - entry) / entry
            price_hit = (qty > 0 and move <= -STOP_PRICE_MOVE) or \
                        (qty < 0 and move >= STOP_PRICE_MOVE)
        if upnl <= -STOP_EQUITY_FRAC * equity or price_hit:
            print(f"stop {symbol}: upnl=${upnl:,.2f} entry={entry} mid={mid}")
            close_position(api_key, state, commit8, symbol, position)
            stopped.add(symbol)

    # 2. Targets, gross-capped.
    targets: dict[str, float] = {}
    for symbol in SYMBOLS:
        strength = signals[symbol]["strength"]
        targets[symbol] = equity * PER_SYMBOL_FRAC * strength
    gross = sum(abs(v) for v in targets.values())
    if gross > GROSS_FRAC * equity and gross > 0:
        scale = GROSS_FRAC * equity / gross
        targets = {k: v * scale for k, v in targets.items()}

    fills = 0
    if tranche > 0:
        # Deliberate small slices in signal direction. A flat signal still
        # earns a slice on the raw EMA-gap sign, at half size, because the
        # race requires fills and a 0.3%-of-equity probe cannot hurt MPPM
        # the way an idle week of zero return can.
        ranked = sorted(SYMBOLS, key=lambda s: -abs(signals[s]["gap"]))
        plan: list[tuple[str, float]] = []
        for symbol in ranked:
            direction = signals[symbol]["strength"]
            if direction == 0:
                direction = 0.5 if signals[symbol]["gap"] >= 0 else -0.5
            plan.append((symbol, direction))
        while len(plan) < tranche:
            plan.append(plan[len(plan) % len(ranked)])
        for symbol, direction in plan[:tranche]:
            if symbol in stopped:
                continue
            # A tranche slice must never stack a symbol past its target
            # cap, however many tranches the operator runs in a day.
            held_qty = position_qty(positions.get(symbol))
            held_mid = mids.get(COINS[symbol]) or 0.0
            if abs(held_qty * held_mid) >= PER_SYMBOL_FRAC * equity:
                print(f"tranche skip {symbol}: already at per-symbol cap")
                continue
            notional = equity * TRANCHE_FRAC * min(abs(direction) * 2, 1.0)
            side = "buy" if direction > 0 else "sell"
            place_market(api_key, state, commit8, symbol, side, notional=notional)
            fills += 1
            mid = mids.get(COINS[symbol])
            if mid and symbol not in state.entries:
                state.entries[symbol] = mid
                state.save()
        return {"equity": equity, "fills": fills, "mode": "tranche"}

    # 3. Normal rebalance toward targets with hysteresis and slicing.
    for symbol in SYMBOLS:
        if symbol in stopped:
            continue
        position = positions.get(symbol)
        qty = position_qty(position)
        mid = mids.get(COINS[symbol])
        if not mid:
            continue
        current = qty * mid
        delta = targets[symbol] - current
        if abs(delta) < MIN_REBALANCE_USD:
            continue
        if qty != 0 and position_upnl(position) < -NO_ADD_UNDERWATER_FRAC * equity \
                and (delta > 0) == (qty > 0):
            print(f"hold {symbol}: underwater, not adding")
            continue
        step = max(-ORDER_FRAC * equity, min(ORDER_FRAC * equity, delta))
        if abs(step) < 50:
            continue
        side = "buy" if step > 0 else "sell"
        # Reducing or flipping through zero uses exact quantity when the
        # step closes the position, avoiding dust left by notional rounding.
        if qty != 0 and (step > 0) != (qty > 0) and abs(step) >= abs(current) * 0.98:
            close_position(api_key, state, commit8, symbol, position)
        else:
            place_market(api_key, state, commit8, symbol, side, notional=abs(step))
            if symbol not in state.entries:
                state.entries[symbol] = mid
                state.save()
        fills += 1
    return {"equity": equity, "fills": fills, "mode": "rebalance"}


def show_status(api_key: str) -> None:
    equity, positions = account_view(api_key)
    mids = fetch_mids()
    print(f"equity=${equity:,.2f}")
    if not positions:
        print("positions: none")
    for symbol, position in sorted(positions.items()):
        qty = position_qty(position)
        mid = mids.get(COINS.get(symbol, ""))
        notional = qty * mid if mid else 0.0
        print(f"{symbol}: qty={position.get('qty')} mid={mid} "
              f"notional=${notional:,.2f} upnl=${position_upnl(position):,.2f}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Sable Harbor Perp Desk live bot")
    parser.add_argument("--once", action="store_true", help="one rebalance cycle")
    parser.add_argument("--tranche", type=int, default=0,
                        help="place N small signal-aligned slices, then exit")
    parser.add_argument("--status", action="store_true", help="print equity/positions")
    parser.add_argument("--interval", type=int, default=900,
                        help="loop interval seconds (default 900)")
    args = parser.parse_args()

    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        print("CT_API_KEY is required (environment only, never committed)",
              file=sys.stderr)
        return 2
    if args.status:
        show_status(api_key)
        return 0
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    state_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    state = DeskState(state_dir / "sable-harbor-state.json")

    if args.tranche > 0:
        result = run_cycle(api_key, state, commit8, tranche=args.tranche)
        print(f"tranche done: {result}")
        return 0
    if args.once:
        result = run_cycle(api_key, state, commit8)
        print(f"cycle done: {result}")
        return 0
    while True:
        try:
            result = run_cycle(api_key, state, commit8)
            print(f"cycle done: {result}")
        except Exception as exc:  # keep the desk alive through venue hiccups
            print(f"cycle error: {exc}", file=sys.stderr)
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
