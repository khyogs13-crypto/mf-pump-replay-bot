"""TIDALMINT - deterministic paper-only Pump.fun replay bot.

Original strategy written for the pumpfun-replay/v2 harness
(agent-fun/replay/v2). No network, no clock, no randomness: every
decision is a pure function of the batches the harness sends, so the
two graded executions produce byte-identical action logs.

Idea in one line: stake asymmetry by coin age. Strict entries only
trade curves that have already survived 15,000 slots while fresh money
is visibly arriving from many distinct buyers; young-coin entries that
the distinct-coin pace forces are capped at a tiny stake, and every
position leaves on a hard stop, a trailing stop, a take-profit, a
liquidity drain, a flow reversal, or a time stop - whichever fires
first. Illiquid curves, one-wallet pumps, vertical chases and
sell-dominated flow are filtered out before entry.

Guardrail awareness: the minimum bar is a >=0.01 SOL round trip on at
least 20 distinct coins with max drawdown <= 50%. Every stake here is
>= 0.012 SOL, each mint is bought at most once, and if the distinct-
coin pace falls behind what a 6-hour window needs, the entry filters
loosen in steps (never below the liquidity / distinct-buyer floors).
"""

import math
import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -----------------------------------------------------------
MIN_REAL_QUOTE = 5 * SOL          # illiquid-curve floor (size cap then >= 0.05 SOL)
MAX_REAL_QUOTE = 30 * SOL         # above this the curve is late-stage, not early
WINDOW = 500                      # slots of flow examined (~200 seconds)
MIN_BUY_VOLUME = int(6.0 * SOL)   # fresh buy flow inside WINDOW
MIN_BUY_RATIO = 0.80              # buy share of window flow
MIN_UNIQUE_BUYERS = 12            # distinct wallets behind the flow
MIN_WINDOW_TRADES = 6
MAX_SINGLE_BUYER_SHARE = 0.55     # one wallet dominating = wash / dev pump
MIN_MOMENTUM = 0.18               # price gain across WINDOW
MAX_MOMENTUM = 0.45               # above this we would be chasing vertical
MAX_AGE_SLOTS = 60_000            # ignore ancient curves when age is known
MIN_AGE_SLOTS = 15_000            # strict mode only trades matured curves
YOUNG_STAKE_CAP = int(0.02 * SOL)  # pace-loosened young entries stay tiny
REQUIRE_ABOVE_OLDER = True
RECENT_SELL_WINDOW = 50
MAX_RECENT_SELL_RATIO = 0.55

# --- sizing ------------------------------------------------------------------
MAX_STAKE = int(0.20 * SOL)
MIN_STAKE = int(0.012 * SOL)
CAP_FRACTION = 0.98               # stay just under the 1%-of-reserve cap
BUY_SLIPPAGE_BPS = 800
SELL_SLIPPAGE_BPS = 2_000         # exits must fill; stops are worthless unfilled

# --- exits -------------------------------------------------------------------
STOP_LOSS = -0.06
TAKE_PROFIT = 0.12
TRAIL_ARM = 0.08                  # trailing stop arms after +8%
TRAIL_GAP = 0.05                  # ...and fires 5% below the peak price
TIME_STOP_SLOTS = 900             # ~6 min: leave if not working (< +3%)
TIME_STOP_MIN_RETURN = 0.03
MAX_HOLD_SLOTS = 2_000            # ~13 min hard cap on any hold
DRAIN_FRACTION = 0.25             # real reserve fell 25% since entry
REVERSAL_WINDOW = 150
REVERSAL_SELL_RATIO = 0.68
REVERSAL_MIN_HOLD = 200

# --- distinct-coin pace (20 round trips inside a 6h / ~54k-slot window) -----
PACE_TARGET_MINTS = 24
PACE_WINDOW_SLOTS = 54_000


class Coin:
    __slots__ = ("created_slot", "creator", "trades", "prices", "last_slot")

    def __init__(self, slot):
        self.created_slot = None
        self.creator = None
        self.trades = deque()     # (slot, is_buy, quote_lamports, user)
        self.prices = deque()     # (slot, price) sampled on trades
        self.last_slot = slot


class Position:
    __slots__ = ("entry_slot", "entry_real_quote", "peak_price", "sell_sent")

    def __init__(self, slot, real_quote, price):
        self.entry_slot = slot
        self.entry_real_quote = real_quote
        self.peak_price = price
        self.sell_sent = False


coins = {}
positions = {}        # mint -> Position (our view, synced with state.positions)
bought_once = set()   # every mint ever bought: one round trip per coin
first_slot = None


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def price_ago(coin, slot, span):
    """Latest sampled price at or before slot-span, else the earliest sample."""
    target = slot - span
    found = None
    for s, p in coin.prices:
        if s > target:
            break
        found = p
    if found is not None:
        return found
    return coin.prices[0][1] if coin.prices else 0.0


def window_flow(coin, slot, span):
    buy = sell = 0
    buyers = {}
    count = 0
    for s, is_buy, quote, user in coin.trades:
        if s <= slot - span:
            continue
        count += 1
        if is_buy:
            buy += quote
            buyers[user] = buyers.get(user, 0) + quote
        else:
            sell += quote
    return buy, sell, buyers, count


def looseness(slot):
    """0 = strict. Rises when distinct-coin pace lags a 6-hour window."""
    if first_slot is None:
        return 0
    elapsed = slot - first_slot
    if elapsed < 6_000:
        return 0
    expected = PACE_TARGET_MINTS * elapsed / PACE_WINDOW_SLOTS
    deficit = expected - len(bought_once)
    if deficit > 6:
        return 2
    if deficit > 2.5:
        return 1
    return 0


def entry_score(state, mint, slot, loose):
    """Return (score, stake) if mint passes every filter, else None."""
    curve = state.curves.get(mint)
    coin = coins.get(mint)
    if curve is None or coin is None or curve.complete:
        return None
    if not (MIN_REAL_QUOTE <= curve.real_quote_reserves <= MAX_REAL_QUOTE):
        return None
    if coin.created_slot is not None and slot - coin.created_slot > MAX_AGE_SLOTS:
        return None
    age = slot - coin.created_slot if coin.created_slot is not None else None
    if age is not None and age < MIN_AGE_SLOTS and loose == 0:
        return None
    cap = state.max_buy_lamports(mint)
    stake = min(MAX_STAKE, int(cap * CAP_FRACTION))
    if age is not None and age < MIN_AGE_SLOTS:
        stake = min(stake, YOUNG_STAKE_CAP)
    if stake < MIN_STAKE:
        return None

    min_buy_vol = MIN_BUY_VOLUME // (2 if loose == 2 else 1)
    min_ratio = MIN_BUY_RATIO - 0.07 * loose
    min_buyers = max(3, MIN_UNIQUE_BUYERS - loose)
    min_momentum = MIN_MOMENTUM - 0.015 * loose

    buy, sell, buyers, count = window_flow(coin, slot, WINDOW)
    if count < MIN_WINDOW_TRADES or buy < min_buy_vol:
        return None
    total = buy + sell
    if total <= 0 or buy / total < min_ratio:
        return None
    # The creator's own buys do not count as independent demand.
    independent = {u: q for u, q in buyers.items() if u != coin.creator}
    if len(independent) < min_buyers:
        return None
    if max(buyers.values()) > MAX_SINGLE_BUYER_SHARE * buy:
        return None

    price = price_of(curve)
    past = price_ago(coin, slot, WINDOW)
    if price <= 0 or past <= 0:
        return None
    momentum = price / past - 1.0
    if not (min_momentum <= momentum <= MAX_MOMENTUM):
        return None
    # Still above where it was ~7 minutes ago: not a bounce inside a dump.
    older = price_ago(coin, slot, 1_000)
    if REQUIRE_ABOVE_OLDER and older > 0 and price < older * 0.98 and loose == 0:
        return None
    # No fresh sell wave in the last few seconds.
    rbuy, rsell, _, _ = window_flow(coin, slot, RECENT_SELL_WINDOW)
    if rbuy + rsell > 0 and rsell / (rbuy + rsell) > MAX_RECENT_SELL_RATIO:
        return None

    liquidity = math.log10(curve.real_quote_reserves / SOL + 1.0)
    score = momentum * (buy / total) * (1.0 + liquidity) * math.sqrt(len(independent))
    return score, stake


def exit_reason(state, mint, slot):
    pos = positions[mint]
    curve = state.curves.get(mint)
    holding = state.positions.get(mint)
    if curve is None or holding is None or holding.token_amount <= 0:
        return None
    price = price_of(curve)
    if price <= 0:
        return None
    if price > pos.peak_price:
        pos.peak_price = price
    entry_price = holding.cost_lamports / holding.token_amount
    ret = price / entry_price - 1.0 if entry_price > 0 else 0.0
    held = slot - pos.entry_slot

    if ret <= STOP_LOSS:
        return "stop"
    if ret >= TAKE_PROFIT:
        return "take-profit"
    if pos.peak_price >= entry_price * (1.0 + TRAIL_ARM) and price <= pos.peak_price * (1.0 - TRAIL_GAP):
        return "trailing"
    if curve.complete:
        return "complete"
    if pos.entry_real_quote > 0 and curve.real_quote_reserves < pos.entry_real_quote * (1.0 - DRAIN_FRACTION):
        return "drain"
    if held >= MAX_HOLD_SLOTS:
        return "max-hold"
    if held >= TIME_STOP_SLOTS and ret < TIME_STOP_MIN_RETURN:
        return "time-stop"
    if held >= REVERSAL_MIN_HOLD:
        coin = coins.get(mint)
        if coin is not None:
            buy, sell, _, _ = window_flow(coin, slot, REVERSAL_WINDOW)
            if buy + sell >= int(0.3 * SOL) and sell / (buy + sell) > REVERSAL_SELL_RATIO:
                return "reversal"
    return None


def ingest(batch):
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(slot)
        coin.last_slot = slot
        if e["event"] == "CreateEvent":
            coin.created_slot = e["slot"]
            coin.creator = e.get("creator")
        elif e["event"] == "TradeEvent":
            quote = int(e.get("quote_amount") or e.get("sol_amount") or 0)
            coin.trades.append((e["slot"], bool(e["is_buy"]), quote, e.get("user", "")))
            vt = int(e["virtual_token_reserves"])
            vq = int(e["virtual_quote_reserves"])
            if vt > 0:
                coin.prices.append((e["slot"], vq / vt))
            touched.append(mint)
        # Trim history older than the longest lookback we use.
        horizon = slot - 2_500
        while coin.trades and coin.trades[0][0] < horizon:
            coin.trades.popleft()
        while len(coin.prices) > 2 and coin.prices[1][0] < horizon:
            coin.prices.popleft()
    return touched


def prune(slot):
    stale = [m for m, c in coins.items()
             if m not in positions and slot - c.last_slot > 20_000]
    for m in stale:
        del coins[m]


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    touched = ingest(batch)
    caps = state.hello["caps"]
    orders = []

    # Learn from fills: a rejected buy never happened (the coin may be
    # retried later), a rejected sell must be sent again, not forgotten.
    for fill in batch["fills"]:
        mint = fill["mint"]
        if fill["side"] == "buy" and fill["status"] != "filled":
            bought_once.discard(mint)
            positions.pop(mint, None)
        elif fill["side"] == "sell" and fill["status"] != "filled":
            if mint in positions:
                positions[mint].sell_sent = False

    # Sync our position view with the account the harness reports.
    for mint in list(positions):
        if mint not in state.positions:
            del positions[mint]

    # Exits first: freeing a slot matters more than a new entry.
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}
    for mint in sorted(state.positions):
        if mint not in positions:
            curve = state.curves.get(mint)
            positions[mint] = Position(
                slot,
                curve.real_quote_reserves if curve else 0,
                price_of(curve) if curve else 0.0,
            )
        if mint in pending_sells or positions[mint].sell_sent:
            continue
        if exit_reason(state, mint, slot) is not None:
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": state.positions[mint].token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            positions[mint].sell_sent = True
            if len(orders) >= caps["max_orders_per_batch"]:
                return orders

    # Entries: rank this batch's traded coins, take the best that fit.
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    if slots_free > 0:
        loose = looseness(slot)
        candidates = []
        for mint in dict.fromkeys(touched):  # dedupe, keep batch order
            if mint in bought_once or mint in state.positions:
                continue
            scored = entry_score(state, mint, slot, loose)
            if scored is not None:
                candidates.append((scored[0], mint, scored[1]))
        candidates.sort(key=lambda c: (-c[0], c[1]))
        free = state.free_cash_lamports()
        tx = state.tx_fee_lamports()
        for _score, mint, stake in candidates:
            if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
                break
            if free < stake + tx:
                continue
            orders.append({
                "side": "buy",
                "mint": mint,
                "quote_lamports": stake,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            bought_once.add(mint)
            curve = state.curves[mint]
            positions[mint] = Position(slot, curve.real_quote_reserves, price_of(curve))
            free -= stake + tx
            slots_free -= 1

    if batch["seq"] % 5_000 == 4_999:
        prune(slot)
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
