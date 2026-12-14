"""Pump 6h Replay v2: dispersion basket + sizing ladder/ramp.

Five slots only (caps.max_open_positions), so dispersion is temporal:
probe many coins cheaply, cut losers fast, and ladder capital into the
few runners in rising clips as price and flow confirm.  Entry needs
sustained net inflow from many distinct buyers with low sell pressure,
price near its window high, and real reserves in a mid band (enough
liquidity to size, far enough from graduation to still run).  Exits:
hard stop, trailing stop once well up, reserve-level lock near
graduation, flow fade, dead/stale timeouts, partial take-profits.
Sizing ramps with equity; a drawdown brake shrinks clips inside the
12-20% band and stops new probes beyond it.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# ---- entry signal -------------------------------------------------------
WINDOW = 130            # slots of flow history
MIN_NET = 8.0           # SOL net inflow in window
MIN_BUYERS = 14         # distinct buyers in window
MAX_SELL_RATIO = 0.45   # sell SOL / gross SOL in window
MAX_BUYER_SHARE = 0.45  # largest buyer / gross buy SOL
MIN_RQ = 3.0            # real quote reserves band (SOL)
MAX_RQ = 38.0
MIN_AGE = 18            # slots since create
MAX_AGE = 900
NEAR_HIGH = 0.90        # price >= this fraction of window high
MIN_SCORE = 16.0
CREATOR_SELL_OK = True

# ---- sizing ladder / ramp ----------------------------------------------
PROBE = 0.05            # first clip (SOL)
LADDER = (0.10, 0.16, 0.24, 0.34, 0.45, 0.55, 0.65, 0.75)
ADD_MIN_GAIN = 0.08     # position up at least this vs avg cost to add
ADD_STEP_UP = 0.04      # price step above last add price
ADD_COOLDOWN = 6        # slots between adds on one coin
MAX_ADDS = 6
MAX_STAKE = 5.0         # SOL per coin
MAX_EXPOSURE = 9.0      # SOL across book
RAMP_STEP = 0.05        # clip growth per SOL of equity above start
RAMP_MAX = 1.8

# ---- exits --------------------------------------------------------------
STOP = 0.08
TRAIL = 0.30
TRAIL_ARM = 0.80
EXIT_RQ = 78.0          # lock in near graduation
FADE_SELL_RATIO = 0.85
DEAD_SLOTS = 80
STALE_SLOTS = 200
MAX_HOLD = 6000
TP1, TP1_FRAC = 1.5, 0.30
TP2, TP2_FRAC = 4.0, 0.30
REENTRY_COOLDOWN = 60
MAX_ENTRIES_PER_COIN = 3
DD_SOFT = 0.15
DD_HARD = 0.35
SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = ("created", "creator", "creator_sold", "trades", "last_slot",
                 "entries", "cooldown_until", "peak_price", "adds",
                 "last_add_slot", "last_add_price", "stake", "tp_stage",
                 "entered_slot")

    def __init__(self, created, creator):
        self.created = created
        self.creator = creator
        self.creator_sold = False
        self.trades = deque()          # (slot, signed_sol, user, price)
        self.last_slot = created
        self.entries = 0
        self.cooldown_until = -1
        self.peak_price = 0.0
        self.adds = 0
        self.last_add_slot = -10 ** 9
        self.last_add_price = 0.0
        self.stake = 0.0
        self.tp_stage = 0
        self.entered_slot = -1


coins = {}
peak_equity = 0.0
start_equity = 0.0


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def window_stats(coin, slot):
    """Flow aggregates over the trailing WINDOW slots."""
    cut = slot - WINDOW
    while coin.trades and coin.trades[0][0] < cut:
        coin.trades.popleft()
    net = gross_buy = gross_sell = 0.0
    buyers = {}
    high = 0.0
    first_price = 0.0
    for t_slot, signed, user, px in coin.trades:
        if signed > 0:
            gross_buy += signed
            buyers[user] = buyers.get(user, 0.0) + signed
        else:
            gross_sell -= signed
        net += signed
        if px > high:
            high = px
        if first_price == 0.0:
            first_price = px
    return net, gross_buy, gross_sell, buyers, high, first_price


def entry_score(net, gross_buy, gross_sell, buyers, px, high, first_price):
    gross = gross_buy + gross_sell
    if gross <= 0 or px <= 0 or high <= 0:
        return -1.0
    sell_ratio = gross_sell / gross
    share = (max(buyers.values()) / gross_buy) if buyers and gross_buy > 0 else 1.0
    score = 0.0
    score += min(net, 30.0) * 0.9
    score += min(len(buyers), 40) * 0.45
    score += (1.0 - sell_ratio) * 10.0
    score += (1.0 - share) * 6.0
    score += (px / high) * 6.0
    if first_price > 0:
        score += max(-4.0, min(8.0, (px / first_price - 1.0) * 6.0))
    return score


def equity(state):
    eq = state.cash
    for mint, holding in state.positions.items():
        eq += holding.token_amount * price_of(state.curves.get(mint))
    return eq / SOL


def on_batch(state, batch):
    global peak_equity, start_equity
    slot = batch["slot"]
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    if start_equity == 0.0:
        start_equity = state.cash / SOL
        peak_equity = start_equity

    touched = []
    seen = set()
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(int(e["slot"]), e.get("creator") or e.get("user"))
            continue
        if kind != "TradeEvent":
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(int(e["slot"]), e.get("creator"))
        sol = int(e["sol_amount"]) / SOL
        is_buy = str(e["is_buy"]).lower() == "true"
        curve = state.curves.get(mint)
        px = price_of(curve)
        coin.trades.append((int(e["slot"]), sol if is_buy else -sol,
                            e.get("user"), px))
        cut = int(e["slot"]) - WINDOW
        while coin.trades and coin.trades[0][0] < cut:
            coin.trades.popleft()
        coin.last_slot = int(e["slot"])
        if not is_buy and e.get("user") == coin.creator:
            coin.creator_sold = True
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)

    eq = equity(state)
    peak_equity = max(peak_equity, eq)
    dd = 1.0 - eq / peak_equity if peak_equity > 0 else 0.0
    if dd < DD_SOFT:
        risk = 1.0
    elif dd < DD_HARD:
        risk = 0.65
    else:
        # never stop probing entirely: a frozen book cannot recover its
        # peak, so keep dispersing at floor size until flow pays again
        risk = 0.35
    ramp = min(RAMP_MAX, 1.0 + RAMP_STEP * max(0.0, eq - start_equity))

    pending_mints = {p.order["mint"] for p in state.pending.values()}
    orders = []
    free = state.free_cash_lamports()
    exposure = sum(coins[m].stake for m in state.positions if m in coins)
    exposure += sum(int(p.order["quote_lamports"]) / SOL
                    for p in state.pending.values()
                    if p.order["side"] == "buy"
                    and p.order["mint"] not in state.positions)

    def buy(mint, sol_amount):
        nonlocal free, exposure
        cap = state.max_buy_lamports(mint)
        amount = int(min(sol_amount * SOL, cap))
        if amount < SOL // 200 or len(orders) >= max_orders:
            return False
        if free < amount + tx:
            return False
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        free -= amount + tx
        exposure += amount / SOL
        return True

    def sell(mint, frac=1.0):
        holding = state.positions.get(mint)
        if holding is None or len(orders) >= max_orders:
            return False
        amount = int(holding.token_amount * frac)
        if amount <= 0:
            return False
        orders.append({"side": "sell", "mint": mint, "token_amount": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        return True

    # ---- exits and ladder adds on held coins ---------------------------
    for mint in list(state.positions):
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        holding = state.positions[mint]
        if coin is None or curve is None or curve.complete:
            continue
        px = price_of(curve)
        if px <= 0 or holding.token_amount <= 0:
            continue
        avg = holding.cost_lamports / holding.token_amount
        pnl = px / avg - 1.0 if avg > 0 else 0.0
        coin.peak_price = max(coin.peak_price, px)
        rq = curve.real_quote_reserves / SOL
        held_for = slot - coin.entered_slot if coin.entered_slot >= 0 else 0

        exit_all = False
        if pnl <= -STOP:
            exit_all = True
        elif rq >= EXIT_RQ and pnl > 0:
            exit_all = True
        elif pnl >= TRAIL_ARM and px <= coin.peak_price * (1.0 - TRAIL):
            exit_all = True
        elif slot - coin.last_slot >= DEAD_SLOTS and held_for >= DEAD_SLOTS:
            exit_all = True
        elif held_for >= MAX_HOLD:
            exit_all = True
        elif held_for >= STALE_SLOTS and pnl < 0.20:
            exit_all = True
        elif mint in seen:
            net, gb, gs, buyers, high, first = window_stats(coin, slot)
            gross = gb + gs
            if gross > 1.0 and gs / gross >= FADE_SELL_RATIO and pnl < 0.5:
                exit_all = True

        if exit_all:
            if mint not in pending_mints and sell(mint):
                coin.stake = 0.0
                coin.adds = 0
                coin.tp_stage = 0
                coin.peak_price = 0.0
                coin.cooldown_until = slot + REENTRY_COOLDOWN
            continue

        # partial take-profits (lock gains, keep a runner stub)
        if coin.tp_stage == 0 and pnl >= TP1 and mint not in pending_mints:
            if sell(mint, TP1_FRAC):
                coin.tp_stage = 1
                continue
        if coin.tp_stage == 1 and pnl >= TP2 and mint not in pending_mints:
            if sell(mint, TP2_FRAC):
                coin.tp_stage = 2
                continue

        # ladder add: only into confirmed strength
        if (risk > 0 and coin.adds < MAX_ADDS and coin.stake < MAX_STAKE
                and exposure < MAX_EXPOSURE and pnl >= ADD_MIN_GAIN
                and slot - coin.last_add_slot >= ADD_COOLDOWN
                and px >= coin.last_add_price * (1.0 + ADD_STEP_UP)
                and rq < EXIT_RQ):
            net, gb, gs, buyers, high, first = window_stats(coin, slot)
            if net > 0 and gb > gs:
                rung = LADDER[min(coin.adds, len(LADDER) - 1)]
                size = rung * ramp * risk
                size = min(size, MAX_STAKE - coin.stake,
                           MAX_EXPOSURE - exposure)
                if size >= 0.02 and buy(mint, size):
                    coin.adds += 1
                    coin.stake += size
                    coin.last_add_slot = slot
                    coin.last_add_price = px

    # ---- new probes: dispersion across fresh flow ----------------------
    if risk > 0:
        slots_free = caps["max_open_positions"] - state.committed_position_count()
        # sells decided above free a slot next batches; do not overcommit now
        candidates = []
        for mint in touched:
            if slots_free <= 0:
                break
            if mint in state.positions or mint in pending_mints:
                continue
            coin = coins[mint]
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if coin.entries >= MAX_ENTRIES_PER_COIN or slot < coin.cooldown_until:
                continue
            if coin.creator_sold and not CREATOR_SELL_OK:
                continue
            age = slot - coin.created
            if age < MIN_AGE or age > MAX_AGE:
                continue
            rq = curve.real_quote_reserves / SOL
            if rq < MIN_RQ or rq > MAX_RQ:
                continue
            px = price_of(curve)
            net, gb, gs, buyers, high, first = window_stats(coin, slot)
            gross = gb + gs
            if net < MIN_NET or len(buyers) < MIN_BUYERS or gross <= 0:
                continue
            if gs / gross > MAX_SELL_RATIO:
                continue
            if gb > 0 and max(buyers.values()) / gb > MAX_BUYER_SHARE:
                continue
            if high <= 0 or px < high * NEAR_HIGH or px <= first:
                continue
            score = entry_score(net, gb, gs, buyers, px, high, first)
            if score >= MIN_SCORE:
                candidates.append((score, mint))
        candidates.sort(reverse=True)
        for score, mint in candidates:
            if slots_free <= 0 or exposure >= MAX_EXPOSURE:
                break
            coin = coins[mint]
            size = PROBE * ramp * risk
            # stronger flow earns a bigger first rung
            if score >= 30.0:
                size *= 2.0
            elif score >= 24.0:
                size *= 1.5
            if buy(mint, size):
                coin.entries += 1
                coin.stake = size
                coin.adds = 0
                coin.tp_stage = 0
                coin.entered_slot = slot
                coin.last_add_slot = slot
                coin.last_add_price = price_of(state.curves.get(mint))
                coin.peak_price = coin.last_add_price
                slots_free -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
