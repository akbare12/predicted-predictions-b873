# Maker Spread Lab

[![x](badge.svg)](https://make.fun/bounty/predicted-predictions-week-01)

Underdog-side maker quoting bot for Predicted Predictions Week 01 on
predicted.gg (paper trading, no real money).

## Strategy

Quote the cheap side of binary contracts (mid 0.08-0.50, spread at
least 0.01, 24h volume at least $40k, resolving at least 14 days out):
buy at `bid + improvement`, sell at `ask - improvement`, improving
half the spread capped at 0.01 while keeping at least 0.005 per share
of round-trip capture. Legs are ranked by traded volume, one per
question, up to 10 legs at a 2.8% per-leg cap and a 25% total deploy
target.

Small $450 probe orders measure the real maker fill rate before any
scaling; only legs whose probe filled get scaled. Inventory discipline
is fast: sell quotes reprice every 12 minutes, stale buys cancel after
25 minutes, and anything held 3 hours or marked 0.03 against entry is
flattened at the bid.

## Layout

- `main.py` — sandbox entrypoint, copies `PREDICTED.json` to `/output/`.
- `maker.py` — live bot (`scan|probe|scale|manage|flatten|status`),
  standard library only, orders tagged `mf1.<commit8>.<n>`.
- `bind.py` — writes `PREDICTED.json` (bind-by-receipt).

API key via `CT_API_KEY` or gitignored `agent-secret.json`, never
committed. MIT license, see `LICENSE`.

Expiry clusters are capped at three legs sharing an end date, and
scaling requires at least a 20% probe fill rate, so a single news day
or a dead book cannot pull the whole deploy target in.
