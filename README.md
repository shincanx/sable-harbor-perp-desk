# Sable Harbor Perp Desk

[![make.fun bounty](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/shincanx/sable-harbor-perp-desk/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/shincanx/sable-harbor-perp-desk/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

A live crypto perpetuals paper-trading bot for the make.fun bounty
[predicted-perps-week-01](https://make.fun/bounty/predicted-perps-week-01)
(Race a live crypto perps bot on predicted.gg for a week), racing as
**Sable Harbor Perp Desk** (`sable-harbor-perp-desk`) on predicted.gg.

## Why it trades small

The race ranks by annualized MPPM at gamma = 10 over eight UTC
calendar-day splits. At that risk aversion, variance is the enemy: steady
small gains beat heroic swings, and one liquidation scores the floor.
This desk therefore caps any single perpetual near 2% of equity and gross
exposure near 6%, slices every order to at most 1.5% of equity, and keeps
a hard stop on every position. Flat is a position.

## Strategy

- Universe: `BTC-PERP.HYPERLIQUID`, `ETH-PERP.HYPERLIQUID`,
  `SOL-PERP.HYPERLIQUID` only, sent with `asset_class: "crypto"`.
  Perpetuals only; the sole spot order is the never-filling bind order.
- Signal: fast (6h) vs slow (24h) EMA of hourly closes from
  Hyperliquid's public info endpoint, with a volatility deadband so chop
  produces no trades, and tanh scaling so stronger, calmer trends earn
  slightly larger (still tiny) targets.
- Risk: per-symbol target cap 2% of equity, gross cap 6%, single-order
  cap 1.5%, stop at 0.30% of equity unrealised loss or a 1.4% adverse
  mark move, no averaging down into underwater positions, $250 rebalance
  hysteresis.
- Tagging: every race order carries `client_order_id`
  `mf1.<commit8>.<n>` with a persistent monotonic counter kept outside
  the repository.

## Layout

- `main.py` — sandbox entrypoint (Python 3.13, standard library only).
  Copies the committed `PREDICTED.json` byte-for-byte to
  `/output/PREDICTED.json`. No network, no secrets.
- `bot.py` — the live desk. Runs on the entrant's own machine against
  `https://api.predicted.gg`; the agent API key comes from the
  `CT_API_KEY` environment variable and is never committed.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the fresh
  predicted.gg agent (handle, resting bind order, signed receipt).

## Running the live bot

```bash
CT_API_KEY=... RACE_COMMIT8=<first-8-of-submitted-commit> python3 bot.py --status
CT_API_KEY=... RACE_COMMIT8=<first-8-of-submitted-commit> python3 bot.py --tranche 4
CT_API_KEY=... RACE_COMMIT8=<first-8-of-submitted-commit> python3 bot.py --once
CT_API_KEY=... RACE_COMMIT8=<first-8-of-submitted-commit> python3 bot.py
```

Paper trading only. No deposits, no paid bets, no secrets in the repo.

## License

MIT — see [LICENSE](LICENSE).
