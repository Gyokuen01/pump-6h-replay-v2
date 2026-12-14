# Relay Ladder — Pump.fun 6h Paper Replay v2

[![make.fun competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/Gyokuen01/pump-6h-replay-v2/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/Gyokuen01/pump-6h-replay-v2/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic paper-trading bot for the make.fun Pump.fun 6h free
paper replay (Dec 13 round). Paper money only; no real funds are traded.

## Strategy

Five position slots, so dispersion is temporal: probe many coins
cheaply, cut losers fast, and ladder capital into the few runners.

- **Entry** — sustained net inflow over a 130-slot window from at least
  14 distinct buyers, sell ratio at most 45%, largest buyer at most 45%
  of buy flow, real reserves 3–38 SOL, age at least 18 slots, price
  near the window high and rising.
- **Sizing ladder** — 0.05 SOL probe (scaled by signal strength), then
  rising clips 0.10 → 0.65 SOL, at most 6 adds, only while the position
  is up at least 8% and price steps up at least 4% per rung. Clip size
  ramps with equity; a drawdown brake shrinks clips instead of freezing
  the book.
- **Exits** — 8% hard stop, 30% trailing stop armed at +80%, reserve
  lock at 78 SOL real reserves near graduation, flow-fade exit, dead
  and stale timeouts, partial take-profits at +150% and +400%, and
  re-entry after a cooldown so slots keep recycling into fresh flow.

## Dev grade (grade-local, process driver)

- Net PnL **+11.206 SOL** on 10 SOL paper capital
- 816 fills over 201 coins, 278 round trips, win rate 15.1%
- Max drawdown 23.6%, guardrails met, regrade reproduced byte for byte

The dev window is one sample; the final 6-hour window is different
data, so the dev score is not a promise of the final score. What the
dev run does show is the shape of the book: most probes lose a little,
a small number of runners pay for everything, and the top three coins
account for about half the gains rather than nearly all of them.
That dispersion is deliberate — with only five slots, the bot would
rather recycle a stale probe into fresh flow than sit on a coin that
has stopped moving, because the next runner can only be caught by a
slot that is free when its flow arrives.

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bot.py` — the kit's Python shim, unmodified
- `LICENSE` — MIT

Run by the grader as `python3 -P -s main.py`; it speaks the
agent-fun/replay/v2 protocol on stdin/stdout and never reads the
clock, the environment, or the network.
