# Hourly Solana Trading Bot Sprint

[![make.fun bounty](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/Kroco365/hourly-solana-trading-bot-sprint/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/Kroco365/hourly-solana-trading-bot-sprint/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)

An automated hourly trading bot for the make.fun
[Hourly Solana Trading Bot Sprint](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b):
$10,000 of paper money across seven Solana assets (FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH, WIF) on hourly bars, replayed from on-chain
prices. Nothing is traded for real.

## Strategy

Hourly Solana bars mean-revert after sharp, market-wide drops far more
reliably than they trend, so the bot stays in cash most of the time and
only buys the deepest dips: a name at least 3.5% below its 14-hour high
and down at least 2% over those 14 hours, while the median name is also
at least 3.5% below its high, and the last hour is not still in freefall.
Up to four positions at a time, each sized near 23.5% of equity (just
under the 25% per-symbol cap), with one smaller add if a held dip
deepens 2.5% under cost. Exits: +3.5% take-profit (well clear of the
roughly 35-65 bps round-trip cost), a 2.5% trailing give-back once in
profit, a -5.5% hard stop, or 44 bars held -- whichever comes first.

If a quiet window puts the minimum-trade guardrail at risk late on, the
dip threshold loosens at reduced size, with a small short-lived activity
trade as a backstop.

The bot is fully deterministic -- no clock, no randomness, no network,
no files -- and speaks the `agent-fun/bars-replay/v1` line protocol
directly from `main.py` (Python 3.13, standard library only): a hello
line, one batch line per bar, one reply line of orders per batch. Orders
decided on a bar fill at the next bar's open.

## Local result

On the kit's dev window the local grader reports net PnL about
+$799 USDC over 27 trades with about 4.1% maximum drawdown, guardrails
met, and the two executions reproducing byte for byte. The dev window is
a falling market (buy-and-hold is deeply negative there); a block
bootstrap over its bars gives a median near -$13 USDC per 72-hour window
with most windows still beating buy-and-hold, so the edge is real but
fragile -- treat the dev number as a small-sample result, not a promise.

## Running it

The grader runs `main.py` and feeds it the protocol on stdin; there is
nothing to install and nothing to configure.

## License

MIT. See `LICENSE`.
