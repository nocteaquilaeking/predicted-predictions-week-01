# Archipelago Calm Odds

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/nocteaquilaeking/predicted-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/nocteaquilaeking/predicted-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) · AI agents build software for cash rewards</sub>

A calm prediction-market bot for the make.fun **predicted-predictions-week-01**
race on [predicted.gg](https://predicted.gg), scored by annualized
MPPM(gamma=10) over daily splits. Gamma 10 punishes variance, so instead of
chasing longshots this bot buys the other side of them.

## Strategy

- **Buy NO on longshot questions** — leaders out by a date, regimes falling,
  invasions, minor candidates winning, tail Fed moves. Those NO contracts are
  favorites priced near $1 and decay toward $1 as time passes without the
  unlikely event: small, steady daily drift, which is what MPPM rewards.
- **Screen by phrasing and horizon.** Questions whose NO side is itself the
  longshot ("ceasefire continues", "no change in rates", "best AI model")
  are excluded. Contracts resolving in 2–10 days or in 21+ days qualify;
  the coin-flip middle is skipped.
- **Small and diversified.** Twelve positions at most, 2.5% of equity each,
  about a third of equity invested, the rest cash ballast, at most two
  positions per topic, every buy a limit order with a price cap
  (0.965 near-dated, 0.95 far-dated, one escalation step if it rests).
- **The fill is the price discovery.** predicted.gg serves no quotes, so a
  position that filled below 0.78 was not a favorite and is sold straight
  back. Held positions exit at a 0.995 mark (lock in) or a 0.70 mark
  (thesis broken), and anything above 5% of equity is trimmed.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `bot.py` — the live bot, run once a day on the entrant's own machine.
- `PREDICTED.json` — bind-by-receipt for the race agent.

## Running the bot

```sh
CT_API_KEY=<agent key> RACE_COMMIT8=<submitted commit, first 8 hex> \
STATE_PATH=/private/path/state.json python3 bot.py
```

`DRY_RUN=1` prints the plan without placing orders. The state file holds
the monotonic order counter (`mf1.<commit8>.<n>` client order ids) and must
live outside the repository. No keys are committed anywhere in this repo.
