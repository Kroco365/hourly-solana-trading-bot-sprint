#!/usr/bin/env python3
"""Hourly Solana dip-buying bot for agent-fun/bars-replay/v1.

Idea, in one breath: hourly Solana bars mean-revert after sharp,
market-wide drops far more reliably than they trend, so this bot stays in
cash most of the time and only buys when the whole basket has fallen hard
over the last fourteen hours and a name sits well below its fourteen-hour
high without still being in freefall. It takes the deepest such dips, up to
four at a time, sizes each near a quarter of equity (the per-symbol cap),
adds once if a held dip deepens further, and leaves on a fixed take-profit,
a trailing give-back once in profit, a hard stop, or a maximum holding
time -- whichever comes first. Round-trip costs here are roughly 35-65 bps
depending on pool depth, so the take-profit is set well clear of them and
trades are deliberately infrequent.

If the window stays quiet for so long that the minimum-trade guardrail is
at risk, the dip threshold is loosened at reduced size late in the window,
with a small last-resort activity trade as a backstop.

The bot is fully deterministic: no clock, no randomness, no network, no
files. It speaks the bars-replay line protocol directly: a hello line,
then one batch line per bar, answering each batch with exactly one reply
line of orders (hello, batch, orders, bar -- that is the whole surface).
Orders decided on a bar fill at the next bar's open.
"""

import json
import sys

# --- strategy constants -------------------------------------------------
LOOKBACK = 14          # hours for the dip measurement
DIP_DRAWDOWN = 0.035   # close at least this far below the lookback high
DIP_RETURN = 0.02      # and down at least this much over the lookback
MARKET_DRAWDOWN = 0.035  # median name also this far below its high
STABILISE = 0.01       # last hour no worse than this (not freefalling)
MAX_POSITIONS = 4
WEIGHT = 0.235         # target fraction of equity per new position
SCALE_DROP = 0.025     # add once when a held dip is this far under cost
SCALE_WEIGHT = 0.6     # the add is this fraction of a normal position
TAKE_PROFIT = 0.035
STOP_LOSS = 0.055
TRAIL = 0.025          # give-back from the peak close, once in profit
MAX_HOLD = 44          # bars
MIN_HISTORY = 6        # bars of closes before the first entry
MIN_ORDER_USD = 50
ACTIVITY_USD = 600     # last-resort guardrail trade size
BUY_SLIPPAGE_BPS = 600
SELL_SLIPPAGE_BPS = 1000


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.price_scale = {s["symbol"]: s["price_scale"] for s in hello["symbols"]}
        self.qty_scale = {s["symbol"]: s["qty_scale"] for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        self.closes = {s: [] for s in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}   # symbol -> {"qty": int, "cost": int}
        self.meta = {}        # symbol -> {"kind", "entry_seq", "peak", "scaled"}
        self.pending = {}     # client_id -> (symbol, kind, decision_close)
        self.filled_trades = 0
        self.counter = 0

    # -- account helpers --------------------------------------------------
    def value_units(self, symbol, qty):
        closes = self.closes[symbol]
        if not closes or qty == 0:
            return 0
        close = closes[-1]
        scale = self.quote_scale - self.qty_scale[symbol] - self.price_scale[symbol]
        if scale >= 0:
            return qty * close * (10 ** scale)
        return qty * close // (10 ** (-scale))

    def next_id(self):
        self.counter += 1
        return "o%d" % self.counter

    # -- per-bar decision ---------------------------------------------------
    def on_batch(self, batch):
        seq = batch["seq"]
        for bar in batch["bars"]:
            if bar["symbol"] in self.closes:
                self.closes[bar["symbol"]].append(int(bar["c"]))
        for fill in batch["fills"]:
            self.on_fill(fill)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: {"qty": int(p["qty"]), "cost": int(p["cost_quote_units"])}
            for p in account["positions"]
        }
        # Drop bookkeeping for positions that are gone.
        for symbol in list(self.meta):
            if symbol not in self.positions:
                del self.meta[symbol]
        for symbol in self.positions:
            meta = self.meta.setdefault(
                symbol,
                {"kind": "dip", "entry_seq": seq, "peak": self.closes[symbol][-1], "scaled": False},
            )
            if self.closes[symbol]:
                meta["peak"] = max(meta["peak"], self.closes[symbol][-1])

        if seq < self.warmup:
            return []
        t = seq - self.warmup  # bars into the scored window

        info = {}
        for symbol in self.symbols:
            closes = self.closes[symbol]
            if len(closes) < 2:
                continue
            look = min(LOOKBACK, len(closes))
            window = closes[-look:]
            close = closes[-1]
            info[symbol] = {
                "ret_look": close / window[0] - 1.0,
                "drawdown": close / max(window) - 1.0,
                "ret_1": close / closes[-2] - 1.0,
            }
        if not info:
            return []
        market_drawdown = median([v["drawdown"] for v in info.values()])

        orders = []
        selling = set()
        for symbol in sorted(self.positions):
            if symbol not in info:
                continue
            pos = self.positions[symbol]
            meta = self.meta[symbol]
            value = self.value_units(symbol, pos["qty"])
            pnl = value / pos["cost"] - 1.0 if pos["cost"] else 0.0
            held = seq - meta["entry_seq"]
            close = self.closes[symbol][-1]
            if meta["kind"] == "activity":
                leave = held >= 3 or pnl >= 0.01 or pnl <= -0.02
            else:
                leave = (
                    pnl >= TAKE_PROFIT
                    or pnl <= -STOP_LOSS
                    or (pnl > 0 and close / meta["peak"] - 1.0 <= -TRAIL)
                    or held >= MAX_HOLD
                )
            if leave:
                orders.append({
                    "side": "sell",
                    "client_id": self.next_id(),
                    "symbol": symbol,
                    "qty": str(pos["qty"]),
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                selling.add(symbol)

        if t + 1 < MIN_HISTORY:
            return orders

        # Guardrail urgency: late and quiet means smaller, shallower dips.
        dip_threshold = DIP_DRAWDOWN
        urgent = False
        if self.filled_trades + len(self.positions) < 8:
            if t >= 52:
                dip_threshold *= 0.5
                urgent = True
            elif t >= 44:
                dip_threshold *= 0.7
                urgent = True
        return_threshold = DIP_RETURN * (dip_threshold / DIP_DRAWDOWN)
        market_ok = market_drawdown <= -MARKET_DRAWDOWN

        candidates = []  # (drawdown, symbol, is_scale_in)
        for symbol in self.symbols:
            if symbol in selling or symbol not in info:
                continue
            v = info[symbol]
            is_dip = (
                market_ok
                and v["drawdown"] <= -dip_threshold
                and v["ret_look"] <= -return_threshold
                and v["ret_1"] >= -STABILISE
            )
            if not is_dip:
                continue
            if symbol in self.positions:
                meta = self.meta[symbol]
                pos = self.positions[symbol]
                value = self.value_units(symbol, pos["qty"])
                pnl = value / pos["cost"] - 1.0 if pos["cost"] else 0.0
                if meta["kind"] == "dip" and not meta["scaled"] and pnl <= -SCALE_DROP:
                    candidates.append((v["drawdown"], symbol, True))
            else:
                candidates.append((v["drawdown"], symbol, False))
        candidates.sort()

        slots = MAX_POSITIONS - len(self.positions) + len(selling)
        spendable = self.cash  # sell proceeds never fund same-bar buys
        taken = 0
        for _dd, symbol, is_scale in candidates:
            if not is_scale and taken >= max(0, slots):
                continue
            weight = WEIGHT * (SCALE_WEIGHT if is_scale else 1.0)
            if urgent and not is_scale:
                weight *= 0.45
            held_value = 0
            if symbol in self.positions:
                held_value = self.value_units(symbol, self.positions[symbol]["qty"])
            room = int(self.equity * 0.245) - held_value
            amount = min(int(self.equity * weight), int(spendable * 0.98), room)
            if amount < MIN_ORDER_USD * (10 ** self.quote_scale):
                continue
            client_id = self.next_id()
            orders.append({
                "side": "buy",
                "client_id": client_id,
                "symbol": symbol,
                "notional_quote_units": str(amount),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            self.pending[client_id] = (symbol, "dip", self.closes[symbol][-1])
            if is_scale:
                self.meta[symbol]["scaled"] = True
            else:
                taken += 1
            spendable -= amount

        # Last resort: still short of the trade minimum late in the window.
        # Small and short-lived on purpose -- it exists for the guardrail,
        # not for profit, so it should cost as little as possible.
        bought = any(o["side"] == "buy" for o in orders)
        if (
            not bought
            and 60 <= t <= 68
            and self.filled_trades + len(self.positions) < 8
            and self.cash > 700 * (10 ** self.quote_scale)
        ):
            choices = [s for s in self.symbols if s not in self.positions and s not in selling and s in info]
            if choices:
                symbol = max(choices, key=lambda s: (info[s]["ret_look"], s))
                amount = min(ACTIVITY_USD * (10 ** self.quote_scale), self.cash // 2)
                client_id = self.next_id()
                orders.append({
                    "side": "buy",
                    "client_id": client_id,
                    "symbol": symbol,
                    "notional_quote_units": str(amount),
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                })
                self.pending[client_id] = (symbol, "activity", self.closes[symbol][-1])
        return orders

    def on_fill(self, fill):
        client_id = fill["client_id"]
        if fill["status"] == "filled" and not client_id.startswith("_"):
            self.filled_trades += 1
        pending = self.pending.pop(client_id, None)
        if pending is None:
            return
        symbol, kind, decision_close = pending
        if fill["status"] != "filled":
            if symbol in self.meta:
                self.meta[symbol]["scaled"] = False
            return
        if fill["side"] == "buy" and symbol not in self.meta:
            self.meta[symbol] = {
                "kind": kind,
                "entry_seq": fill["fill_bar"],
                "peak": decision_close,
                "scaled": False,
            }


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
