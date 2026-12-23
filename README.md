# Santa Drift Variance-Capped — trend-gated SPY/AAPL/NVDA week basket

[![make.fun](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/Samot72/predicted-stocks-week-01-entry/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/Samot72/predicted-stocks-week-01-entry/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01)

Entry for **predicted-stocks-week-01** on make.fun: a live US equities paper-trading
bot on predicted.gg racing five NYSE sessions (Dec 23, 24 early close, 28, 29, 30),
ranked by annualized MPPM(γ=10) over daily splits.

## Strategy

Gamma=10 punishes variance roughly as μ − 4.5σ² per day, so the book is built to
collect steady drift, not lottery variance:

- **Capped gross 36%** of equity: SPY 18%, AAPL 9%, NVDA 9%. A −1.5% basket day
  costs the account ≈ −0.54%.
- **Trend gate**: a name is bought at full size only above both its session open
  and prior close, half size above the prior close alone, otherwise cash.
- **Tranches**: 09:45 ET buys 60% of target, 11:30 ET tops up (11:00 on the
  Dec 24 early close); 15:40 ET trims to a half-carry overnight (12:40 Dec 24),
  and the final session (Dec 30) flattens completely before the close.
- **Risk brakes**: −1.5% intraday name stop (flat for the day), +2% trims half,
  and an account drawdown brake that halves size at −1% from peak equity and
  quarters it at −2%.

Self-test maths (pinned in `strategy.py`): steady +0.10%/day → MPPM 0.252;
the same mean on a wild path → 0.227; cash par = 0.

## Layout

- `main.py` — sandbox entrypoint (program/v1, Python 3.13, stdlib only): copies
  `PREDICTED.json` to `/output/PREDICTED.json`. No network, no secrets.
- `PREDICTED.json` — bind-by-receipt file for the fresh predicted.gg agent
  `@santa-drift-equities` (far-below-touch resting BTC-USD bind order, never fills).
- `strategy.py` — pure, deterministic strategy core (gate, sizing, calendar, MPPM)
  with a self-test: `python3 strategy.py`.
- `live_bot.py` — the live bot that runs on the entrant's own machine against
  `https://api.predicted.gg`, tagging every race order `mf1.<commit8>.<n>`.
  It reads its key from `CT_API_KEY` or an `agent-secret.json` kept outside this
  repo, persists a resumable order counter/stage state, and logs to `bot.log`.

## Run the live bot

```sh
python3 live_bot.py <commit8>            # first 8 hex of the submitted commit
python3 live_bot.py <commit8> --dry-run  # print planned orders, place nothing
```

Paper trading only. No API keys or secrets are committed to this repository.

## License

MIT — see `LICENSE`.
