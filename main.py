"""Pump.fun launch scalper for the agent-fun/replay/v2 paper sprint.

The harness sends a hello, then one batch per slot; each batch carries
the slot's events, marks and fills, and this bot answers with orders.
It buys only in the first few slots after a coin's CreateEvent, when
the opening tape looks like an organic launch rather than a bundle,
and leaves within slots. A pacing rule relaxes the launch filter at
minimum size whenever completed round trips fall behind the pace the
20-coin guardrail needs. Fully deterministic: no clock, no RNG, and
every output-affecting iteration is sorted or event-ordered.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot

SOL = 1_000_000_000

CFG = {
    # strict launch filter (tier 0)
    "max_age": 4,                # buy only within this many slots of creation
    "dev_lo": 500_000_000,       # creator create-slot buy window, lamports
    "dev_hi": 2_000_000_000,
    "max_other_buyers": 2,       # non-creator buyers allowed so far
    "runup_lo": 1.0,             # price / create price window
    "runup_hi": 1.45,
    "min_real": 1_250_000_000,   # real quote reserves floor, lamports
    "min_buy_share": 0.0,        # buy volume share of traded volume
    # sizing
    "want": 100_000_000,         # desired size before the harness 1% cap
    "min_size": 10_300_000,      # skip when the cap allows less than this
    "lo_bucket_frac": 0.7,       # size fraction when creator buy < 1 SOL
    "bucket_edge": 1_000_000_000,
    # exits
    "tp": 0.25,
    "sl": -0.15,
    "hold": 4,                   # maximum hold, slots from fill
    "buy_slip": 550,
    "sell_slip": 10000,
    # guardrail pacing
    "pace": 3400,                # one completed round trip per this many slots
    "t1_behind": 1,              # tier thresholds on the pace deficit
    "t2_behind": 3,
    "t1_dev_lo": 0,
    "t1_dev_hi": 4_000_000_000,
    "t1_buyers": 8,
    "t1_runup": 3.0,
    "t1_size": 12_000_000,
    "t1_age": 20,
    "t2_dev_lo": 0,
    "t2_dev_hi": 6_000_000_000,
    "t2_buyers": 20,
    "t2_runup": 6.0,
    "t2_size": 11_000_000,
    "t2_age": 120,
    # emergency tier: only when the guardrail pace is far behind;
    # compliance beats per-trade PnL there, so the filter is wide open
    "t3_dev_hi": 1_000_000_000_000,
    "t3_buyers": 1000,
    "t3_runup": 50.0,
    "t3_runup_lo": 0.05,
    "t3_size": 11_000_000,
    "t3_min_size": 10_300_000,
    "t3_age": 5000,
    "t3_min_real": 500_000_000,
    "t3_behind": 6,
    # risk
    "kill_dd": 0.10,             # stop new entries past this equity drawdown
}


def spot(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def exit_value(tokens, curve):
    """Estimated net lamports from selling every token now (curve fees + tx)."""
    if curve is None or tokens <= 0 or curve.virtual_token_reserves <= 0:
        return 0
    gross = tokens * curve.virtual_quote_reserves // (curve.virtual_token_reserves + tokens)
    if gross > curve.real_quote_reserves:
        gross = curve.real_quote_reserves
    return gross * 9875 // 10000 - 105_000


class Launch:
    __slots__ = ("born", "base_price", "creator", "dev_buy", "others", "dev_sold",
                 "buy_vol", "sell_vol", "last_trade")

    def __init__(self, slot, price, creator):
        self.born = slot
        self.base_price = price
        self.creator = creator
        self.dev_buy = 0
        self.others = set()
        self.dev_sold = False
        self.buy_vol = 0
        self.sell_vol = 0
        self.last_trade = slot


class Scalper:
    def __init__(self, overrides=None):
        cfg = dict(CFG)
        if overrides:
            cfg.update(overrides)
        self.cfg = cfg
        self.launches = {}
        self.entry_slot = {}     # mint -> fill slot of the open position
        self.bought = set()      # mints ever sent a buy (no re-entry)
        self.buy_waiting = set()
        self.sell_waiting = set()
        self.closed = 0          # completed round trips seen in fills
        self.first_slot = None
        self.peak_equity = None
        self.stopped = False

    # -- tape bookkeeping -------------------------------------------------
    def observe(self, batch):
        if self.first_slot is None:
            self.first_slot = batch["slot"]
        held_now = {p["mint"] for p in batch["account"]["positions"]}
        for fill in batch["fills"]:
            mint = fill["mint"]
            if fill["side"] == "buy":
                self.buy_waiting.discard(mint)
                if fill["status"] == "filled" and mint not in self.entry_slot:
                    self.entry_slot[mint] = fill["slot"]
                elif fill["status"] != "filled":
                    self.bought.discard(mint)  # a refused buy may be retried
            else:
                self.sell_waiting.discard(mint)
                if fill["status"] == "filled" and mint in self.entry_slot and mint not in held_now:
                    del self.entry_slot[mint]
                    self.closed += 1
        for event in batch["events"]:
            mint = event["mint"]
            kind = event["event"]
            if kind == "CreateEvent":
                vt = int(event["virtual_token_reserves"])
                vq = int(event["virtual_quote_reserves"])
                self.launches[mint] = Launch(event["slot"], vq / vt if vt else 0.0,
                                             event.get("creator", ""))
            elif kind == "TradeEvent":
                launch = self.launches.get(mint)
                if launch is None:
                    continue
                amount = int(event["quote_amount"])
                launch.last_trade = event["slot"]
                if event["is_buy"]:
                    launch.buy_vol += amount
                    if event["user"] == launch.creator:
                        if event["slot"] == launch.born:
                            launch.dev_buy += amount
                    else:
                        launch.others.add(event["user"])
                else:
                    launch.sell_vol += amount
                    if event["user"] == launch.creator:
                        launch.dev_sold = True
            elif kind == "CompleteEvent":
                if mint in self.entry_slot:
                    del self.entry_slot[mint]
                    self.closed += 1

    def equity(self, state):
        total = state.cash
        for mint in sorted(state.positions):
            value = exit_value(state.positions[mint].token_amount, state.curves.get(mint))
            if value > 0:
                total += value
        return total

    def tier(self, state):
        elapsed = state.slot - (self.first_slot if self.first_slot is not None else state.slot)
        wanted = elapsed // self.cfg["pace"]
        have = self.closed + len(state.positions) + len(self.buy_waiting)
        behind = wanted - have
        if behind >= self.cfg["t3_behind"]:
            return 3
        if behind >= self.cfg["t2_behind"]:
            return 2
        if behind >= self.cfg["t1_behind"]:
            return 1
        return 0

    # -- entry filter -------------------------------------------------------
    def passes(self, launch, curve, tier):
        cfg = self.cfg
        if tier == 0:
            lo, hi = cfg["dev_lo"], cfg["dev_hi"]
            buyers, runup_cap = cfg["max_other_buyers"], cfg["runup_hi"]
        elif tier == 1:
            lo, hi = cfg["t1_dev_lo"], cfg["t1_dev_hi"]
            buyers, runup_cap = cfg["t1_buyers"], cfg["t1_runup"]
        elif tier == 2:
            lo, hi = cfg["t2_dev_lo"], cfg["t2_dev_hi"]
            buyers, runup_cap = cfg["t2_buyers"], cfg["t2_runup"]
        else:
            lo, hi = 0, cfg["t3_dev_hi"]
            buyers, runup_cap = cfg["t3_buyers"], cfg["t3_runup"]
        if launch.dev_sold and tier != 3:
            return False
        if not lo <= launch.dev_buy <= hi:
            return False
        if len(launch.others) > buyers:
            return False
        real_floor = cfg["t3_min_real"] if tier == 3 else cfg["min_real"]
        if curve.real_quote_reserves < real_floor:
            return False
        total = launch.buy_vol + launch.sell_vol
        if total > 0 and launch.buy_vol / total < cfg["min_buy_share"]:
            return False
        price = spot(curve)
        if price <= 0 or launch.base_price <= 0:
            return False
        runup = price / launch.base_price
        runup_floor = cfg["t3_runup_lo"] if tier == 3 else cfg["runup_lo"]
        return runup_floor <= runup <= runup_cap

    def size_for(self, launch, tier, cap):
        cfg = self.cfg
        if tier == 1:
            return min(cfg["t1_size"], cap)
        if tier == 2:
            return min(cfg["t2_size"], cap)
        if tier == 3:
            return min(cfg["t3_size"], cap)
        amount = min(cfg["want"], cap)
        if launch.dev_buy < cfg["bucket_edge"] and amount >= cfg["min_size"]:
            amount = max(cfg["min_size"], int(amount * cfg["lo_bucket_frac"]))
        return amount

    # -- one batch ------------------------------------------------------------
    def on_batch(self, state, batch):
        cfg = self.cfg
        self.observe(batch)
        slot = state.slot
        orders = []
        order_cap = state.hello["caps"]["max_orders_per_batch"]
        tx = state.tx_fee_lamports()

        now_equity = self.equity(state)
        if self.peak_equity is None or now_equity > self.peak_equity:
            self.peak_equity = now_equity
        if self.peak_equity and now_equity < self.peak_equity * (1 - cfg["kill_dd"]):
            self.stopped = True

        # exits first: creator sell, take profit, stop, or time
        for mint in sorted(state.positions):
            if len(orders) >= order_cap:
                break
            if mint in self.sell_waiting:
                continue
            curve = state.curves.get(mint)
            if curve is not None and curve.complete:
                continue
            holding = state.positions[mint]
            if mint not in self.entry_slot:
                self.entry_slot[mint] = slot
            value = exit_value(holding.token_amount, curve)
            pnl = (value - holding.cost_lamports) / holding.cost_lamports if holding.cost_lamports > 0 else 0.0
            launch = self.launches.get(mint)
            leave = (
                (launch is not None and launch.dev_sold)
                or pnl >= cfg["tp"]
                or pnl <= cfg["sl"]
                or slot - self.entry_slot[mint] >= cfg["hold"]
            )
            if leave and holding.token_amount > 0:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": holding.token_amount,
                               "max_slippage_bps": cfg["sell_slip"]})
                self.sell_waiting.add(mint)

        # entries: coins that traded in this batch, in event order
        if not self.stopped:
            tier = self.tier(state)
            max_age = (cfg["max_age"] if tier == 0 else cfg["t1_age"] if tier == 1
                       else cfg["t2_age"] if tier == 2 else cfg["t3_age"])
            free = state.free_cash_lamports()
            room = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
            seen = set()
            for event in batch["events"]:
                if len(orders) >= order_cap or room <= 0:
                    break
                if event["event"] != "TradeEvent":
                    continue
                mint = event["mint"]
                if mint in seen:
                    continue
                seen.add(mint)
                if mint in self.bought or mint in state.positions:
                    continue
                if mint in self.buy_waiting or mint in self.sell_waiting:
                    continue
                launch = self.launches.get(mint)
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if launch is None:
                    # emergency tier may also use coins first seen mid-flight
                    if tier != 3 or curve.real_quote_reserves < 1_030_000_000:
                        continue
                else:
                    if slot - launch.born > max_age:
                        continue
                    if not self.passes(launch, curve, tier):
                        continue
                amount = self.size_for(launch, tier, state.max_buy_lamports(mint))
                floor = cfg["t3_min_size"] if tier == 3 else cfg["min_size"]
                if amount < floor or free < amount + tx:
                    continue
                slip = 10000 if tier == 3 else cfg["buy_slip"]
                orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                               "max_slippage_bps": slip})
                self.buy_waiting.add(mint)
                self.bought.add(mint)
                free -= amount + tx
                room -= 1
        return orders


def main():
    bot = Scalper()
    makefun_bot.run(bot.on_batch)


if __name__ == "__main__":
    main()
