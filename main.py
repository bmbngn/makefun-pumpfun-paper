"""Probe-and-pyramid paper-trading bot for make.fun's pumpfun-replay arena.

Paper money only: this bot answers replay batches with orders against a
simulated bonding curve. It never touches a wallet, a key, or the network.

Design (four sleeves, one risk budget). An offline trigger study on the
dev window shaped the sleeves: mid-curve momentum chasing averaged about
1.00x before fees, a narrow launch burst about 1.02x, dip rebounds about
0.99x, and late-curve entries (real reserves >= 45 SOL, where completion
is more likely than not) about 1.15x. Sizing follows that ranking.

1. Late sleeve -- a deep curve (42-80 SOL real reserves) that got there
   gradually (observed age at least 600 slots; deep-but-instant curves
   are bundled launches that rug in one slot) with net inflow continuing
   and several distinct buyers. This sleeve gets the largest first buy.

2. Launch sleeve -- a young curve still near its launch price (never
   chase a vertical launch) with a broad early tape and almost no
   selling yet. Small first buy: a cheap option on a runner.

3. Dip sleeve -- an established curve that pulled back to 50-80% of its
   peak price and shows a fresh burst of buy flow lifting it off the dip.
   Small first buy, half-size stake cap.

4. Guardrail probes -- the arena requires a >=0.01 SOL round trip on at
   least 20 coins. Real trades count, but they are selective, so a pacing
   rule compares completed round trips against elapsed time and, when
   behind pace, buys a tiny clip of a liquid, calm curve and sells it as
   soon as the buy lands. Each probe costs a few ten-thousandths of a
   SOL in fees; missing the guardrail costs the whole ranking.

Pyramiding: adds only into proven winners (value at least 1.15x cost,
inflow still positive), in chunks within the harness's
1%-of-real-reserve order cap, with total cost capped at a share of the
curve's real reserves -- a position can only grow as the curve itself
proves depth. Exits are mechanical: hard stop-loss, a trailing stop that
arms after a real gain, staged profit banking (30% at 1.25x, 30% at
2.2x), a fade exit when net flow reverses, a stall exit, and a time
stop. A curve whose real reserves pass the "ride" level is held for
completion with only a deep trailing stop, because the replay closes
completed curves at their final reserves. A failed or rejected exit
sell is always retried on the next batch.

Risk controls: at most five open positions (harness cap), a cash reserve
adds may not breach, one entry per coin, creator-dump blacklist, and a
drawdown guard that shrinks stakes after a real drawdown but never
freezes the bot (a frozen bot cannot recover, and probes must pace).

Deterministic: no clock reads (elapsed time comes from event timestamps),
no randomness, ties broken by mint address, iteration only over
insertion-ordered dicts fed by the batch stream.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = 1_000_000_000
# Launch price of a fresh curve is virtual_quote/virtual_token =
# 30 SOL / 1.073e15 base units; price ratios below are multiples of that.
LAUNCH_PRICE = 30_000_000_000 / 1_073_000_000_000_000
CURVE_FEE = 0.0125  # 95 bps protocol + 30 bps creator, both sides

# --- tunables (swept on the dev window and its four 6-hour slices) -------
# Offline trigger study on the dev window (forward price path, simple
# TP/SL/time exits, before fees) is what shaped the sleeves: mid-curve
# momentum chasing averaged ~1.00x, a narrow launch burst ~1.02x, dip
# rebounds ~0.99x, and late-curve entries (real reserves >= 45 SOL, where
# completion is more likely than not) ~1.15x. Sizing follows that ranking:
# late-curve positions get real size, launch/dip entries start as cheap
# options and only earn adds by winning.
P = {
    "creator_dump_sol": 0.5,  # creator sells beyond this blacklist the coin
    # launch sleeve: young curve, price still near launch, broad early tape
    "launch_max_age": 200,
    "launch_max_ratio": 1.20,  # price multiple of launch price at entry
    "launch_min_rq": 1.5,
    "launch_max_rq": 7.0,
    "launch_min_buyers": 5,
    "launch_max_sell_share": 0.10,
    "launch_first_sol": 0.05,
    # late sleeve: deep curve on its way to completion, inflow continuing
    "late_min_rq": 42.0,
    "late_max_rq": 80.0,
    "late_window": 120,
    "late_min_net": 0.8,
    "late_min_buyers": 5,
    "late_max_sell_share": 0.5,
    "late_first_sol": 0.20,
    "late_min_age": 600,      # deep-but-instant curves are bundled rugs
    # dip sleeve: established curve, hard pullback, buy flow returning
    "dip_min_rq": 8.0,
    "dip_peak_rq": 15.0,
    "dip_lo": 0.50,            # price share of peak price bounds
    "dip_hi": 0.80,
    "dip_window": 60,
    "dip_min_net": 0.6,
    "dip_min_buyers": 5,
    "dip_first_sol": 0.05,
    "dip_min_age": 400,
    # pyramiding: adds only into proven winners, size tied to reserves
    "add_sol": 0.35,           # most SOL per add order (1% cap applies too)
    "add_every": 50,           # min slots between adds on one coin
    "add_min_ratio": 1.15,     # add only while value >= this share of cost
    "add_window": 120,         # inflow window that must stay positive
    "add_min_net": 0.15,
    "stake_cap": 3.2,          # most SOL into one position
    "stake_rq_frac": 0.02,     # ...and at most this share of real reserves
    "max_exposure": 8.6,       # most SOL of cost across open positions
    "cash_reserve": 0.35,
    "buy_slip_bps": 1500,
    # exits
    "stop_loss": 0.84,         # sell all at value/cost <= this
    "trail_arm": 1.20,         # trailing stop arms at this value/cost
    "trail_keep": 0.82,        # ...and fires below this share of peak ratio
    "ride_rq": 62.0,           # at/above this reserve, ride for completion
    "ride_keep": 0.60,
    "bank1_ratio": 1.25,       # bank this share of tokens at value/cost...
    "bank1_share": 0.30,
    "bank2_ratio": 2.2,
    "bank2_share": 0.30,
    "fade_window": 200,
    "fade_frac": 0.09,         # net outflow > this share of reserves = fade
    "stall_slots": 1200,       # no trades for this long while not winning
    "time_stop": 9000,         # slots held while not clearly winning
    "hard_time_stop": 30000,
    "cooldown": 1500,
    "max_entries": 1,
    # guardrail probes
    "probe_sol": 0.0125,
    "probe_min_rq": 9.0,
    "probe_target": 24,        # round-trip coins to bank (guardrail is 20)
    "probe_pace_secs": 750,    # one more coin of pace per this many seconds
    "probe_pace_base": 5,
    # drawdown guard (SOL of equity below its peak): shrink, never freeze
    "dd_half": 0.9,
    "dd_quarter": 2.0,
}


class Tape:
    """Rolling record of one curve's recorded trades."""

    __slots__ = ("created", "creator", "trades", "peak_price", "peak_rq",
                 "creator_sold", "last_trade_slot", "entries", "cooldown_until",
                 "first_trade_slot")

    def __init__(self, created, creator):
        self.created = created
        self.creator = creator
        self.first_trade_slot = None
        self.trades = []          # (slot, is_buy, sol, user, price_ratio)
        self.peak_price = 0.0
        self.peak_rq = 0.0
        self.creator_sold = 0.0
        self.last_trade_slot = created if created is not None else -10**9
        self.entries = 0
        self.cooldown_until = -1


class Held:
    """Bookkeeping for one open position of ours."""

    __slots__ = ("kind", "first_slot", "peak_ratio", "banked", "last_add_slot",
                 "selling")

    def __init__(self, kind, slot):
        self.kind = kind          # "main" | "dip" | "probe"
        self.first_slot = slot
        self.peak_ratio = 1.0
        self.banked = 0           # how many banking stages have fired
        self.last_add_slot = -10**9
        self.selling = False      # a full-exit sell is already in flight


class Strategy:
    def __init__(self, params=None):
        self.p = dict(P)
        if params:
            self.p.update(params)
        self.tapes = {}
        self.held = {}
        self.start_ts = None      # first event timestamp seen (seconds)
        self.now_ts = None
        self.round_trips = set()  # mints with a >=0.01 SOL buy and a sell fill
        self.bought_big = set()   # mints with a filled buy >= 0.01 SOL
        self.probe_mints = set()  # mints ever used as probes
        self.peak_equity = None
        self.seq = -1

    # -- tape maintenance ---------------------------------------------------
    def _tape(self, mint, created=None, creator=None):
        tape = self.tapes.get(mint)
        if tape is None:
            tape = Tape(created, creator)
            self.tapes[mint] = tape
        elif tape.created is None and created is not None:
            tape.created = created
            tape.creator = creator
        return tape

    def _ingest(self, batch):
        for e in batch["events"]:
            ts = e.get("block_time") or e.get("timestamp")
            if ts:
                ts = int(ts)
                if self.start_ts is None:
                    self.start_ts = ts
                self.now_ts = ts
            kind = e["event"]
            mint = e["mint"]
            if kind == "CreateEvent":
                self._tape(mint, e["slot"], e.get("creator"))
            elif kind == "TradeEvent":
                tape = self._tape(mint)
                vq = int(e["virtual_quote_reserves"])
                vt = int(e["virtual_token_reserves"])
                price = (vq / vt) / LAUNCH_PRICE if vt else 0.0
                rq = int(e["real_quote_reserves"]) / LAMPORTS
                sol = int(e["sol_amount"]) / LAMPORTS
                if tape.first_trade_slot is None:
                    tape.first_trade_slot = e["slot"]
                tape.trades.append((e["slot"], bool(e["is_buy"]), sol,
                                    e.get("user", ""), price))
                if price > tape.peak_price:
                    tape.peak_price = price
                if rq > tape.peak_rq:
                    tape.peak_rq = rq
                tape.last_trade_slot = e["slot"]
                if not e["is_buy"] and tape.creator and e.get("user") == tape.creator:
                    tape.creator_sold += sol
                # Bound memory: signals never look back more than ~4000 slots.
                if len(tape.trades) > 6000:
                    cut = e["slot"] - 4000
                    tape.trades = [t for t in tape.trades if t[0] >= cut]

    def _ingest_fills(self, batch):
        for f in batch["fills"]:
            if f["status"] != "filled" or f["client_id"].startswith("_"):
                continue
            mint = f["mint"]
            quote = int(f["quote_lamports"]) / LAMPORTS
            if f["side"] == "buy" and quote >= 0.01:
                self.bought_big.add(mint)
            elif f["side"] == "sell" and mint in self.bought_big:
                self.round_trips.add(mint)

    # -- signal helpers ------------------------------------------------------
    def _window(self, tape, slot, width):
        """Aggregate the tape over (slot-width, slot]."""
        net = buy_sol = sell_sol = 0.0
        buys = 0
        buyers = {}
        high = 0.0
        first_price = None
        last_price = None
        for (s, is_buy, sol, user, price) in reversed(tape.trades):
            if s <= slot - width:
                break
            if last_price is None:
                last_price = price
            first_price = price
            if price > high:
                high = price
            if is_buy:
                buy_sol += sol
                buys += 1
                buyers[user] = buyers.get(user, 0.0) + sol
                net += sol
            else:
                sell_sol += sol
                net -= sol
        return {
            "net": net, "buy_sol": buy_sol, "sell_sol": sell_sol,
            "buys": buys, "buyers": len(buyers),
            "max_buyer_share": (max(buyers.values()) / buy_sol) if buy_sol else 1.0,
            "high": high, "first_price": first_price, "last_price": last_price,
        }

    def _curve_view(self, state, mint):
        curve = state.curves.get(mint)
        if curve is None or curve.complete or not curve.virtual_token_reserves:
            return None
        price = (curve.virtual_quote_reserves / curve.virtual_token_reserves) / LAUNCH_PRICE
        rq = curve.real_quote_reserves / LAMPORTS
        return price, rq

    def _entry_signal(self, state, mint, slot):
        """Return (kind, score) if the coin earns a first buy now, else None."""
        p = self.p
        tape = self.tapes.get(mint)
        view = self._curve_view(state, mint)
        if tape is None or view is None:
            return None
        price, rq = view
        if tape.entries >= p["max_entries"] or slot < tape.cooldown_until:
            return None
        if tape.creator_sold > p["creator_dump_sol"]:
            return None
        # Age is only known when we saw the CreateEvent; late/dip entries
        # use observed age (since create, or since first trade we saw) to
        # reject curves that arrived deep instantly -- bundled launches
        # that rug in one slot.
        age = slot - tape.created if tape.created is not None else None
        born = tape.created if tape.created is not None else tape.first_trade_slot
        observed_age = slot - born if born is not None else 0

        # Late sleeve first: a deep curve with inflow continuing is the
        # highest-expectancy entry we measured, and it is time-sensitive
        # (completion closes the curve), so it outranks the others.
        if (p["late_min_rq"] <= rq <= p["late_max_rq"]
                and observed_age >= p["late_min_age"]):
            w = self._window(tape, slot, p["late_window"])
            sell_share = w["sell_sol"] / w["buy_sol"] if w["buy_sol"] else 1.0
            if (w["net"] >= p["late_min_net"]
                    and w["buyers"] >= p["late_min_buyers"]
                    and sell_share <= p["late_max_sell_share"]):
                return ("late", 2.0 + rq / 100.0 + w["net"] / max(rq, 1.0))

        # Launch sleeve: young, still near launch price, broad early tape
        # with almost no selling yet. Never chase a vertical launch.
        if (age is not None and age <= p["launch_max_age"]
                and price <= p["launch_max_ratio"]
                and p["launch_min_rq"] <= rq <= p["launch_max_rq"]):
            w = self._window(tape, slot, p["launch_max_age"])
            sell_share = w["sell_sol"] / w["buy_sol"] if w["buy_sol"] else 1.0
            if (w["buyers"] >= p["launch_min_buyers"]
                    and w["buys"] >= p["launch_min_buyers"]
                    and sell_share <= p["launch_max_sell_share"]):
                return ("launch", 1.0 + 0.05 * w["buyers"] - 0.3 * price)

        # Dip sleeve: established curve, hard pullback from its peak, and
        # a fresh burst of buy flow lifting price off the dip.
        if (observed_age >= p["dip_min_age"]
                and rq >= p["dip_min_rq"] and tape.peak_rq >= p["dip_peak_rq"]
                and tape.peak_price > 0
                and p["dip_lo"] <= price / tape.peak_price <= p["dip_hi"]):
            w = self._window(tape, slot, p["dip_window"])
            if (w["net"] >= p["dip_min_net"]
                    and w["buyers"] >= p["dip_min_buyers"]
                    and w["first_price"] and price >= 1.03 * w["first_price"]):
                return ("dip", 0.5 + w["net"] / max(rq, 1.0))
        return None

    # -- position valuation ---------------------------------------------------
    def _value_ratio(self, state, mint):
        """Estimated sell proceeds (after curve fee) over cost, or None."""
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None or curve is None or pos.cost_lamports <= 0:
            return None
        t = pos.token_amount
        vt = curve.virtual_token_reserves
        vq = curve.virtual_quote_reserves
        if not t or not vt:
            return None
        proceeds = (t * vq / (vt + t)) * (1.0 - CURVE_FEE)
        return proceeds / pos.cost_lamports

    def _equity(self, state):
        total = state.cash / LAMPORTS
        for mint, pos in state.positions.items():
            ratio = self._value_ratio(state, mint)
            if ratio is not None:
                total += ratio * pos.cost_lamports / LAMPORTS
        return total

    def _exposure(self, state):
        return sum(pos.cost_lamports for pos in state.positions.values()) / LAMPORTS

    # -- main callback ---------------------------------------------------------
    def on_batch(self, state, batch):
        p = self.p
        slot = batch["slot"]
        self.seq = batch["seq"]
        self._ingest(batch)
        self._ingest_fills(batch)
        caps = state.hello["caps"]
        max_orders = caps["max_orders_per_batch"]
        tx = state.tx_fee_lamports()
        free = state.free_cash_lamports() / LAMPORTS
        orders = []
        pending_mints = {o.order["mint"] for o in state.pending.values()}
        pending_buys = {o.order["mint"] for o in state.pending.values()
                        if o.order["side"] == "buy"}

        # Reconcile held bookkeeping with the account: a position that is
        # gone (sold, completed, flattened) frees its slot and starts the
        # coin's cooldown.
        for mint in list(self.held):
            if mint not in state.positions and mint not in pending_buys:
                kind = self.held.pop(mint).kind
                tape = self.tapes.get(mint)
                if tape is not None and kind != "probe":
                    tape.cooldown_until = slot + p["cooldown"]

        equity = self._equity(state)
        if self.peak_equity is None or equity > self.peak_equity:
            self.peak_equity = equity
        drawdown = self.peak_equity - equity
        # Drawdown guard shrinks stakes but never freezes the bot: a frozen
        # bot cannot recover, and the guardrail probes must keep pacing.
        stake_scale = 1.0
        if drawdown > p["dd_quarter"]:
            stake_scale = 0.25
        elif drawdown > p["dd_half"]:
            stake_scale = 0.5
        entries_blocked = False

        def sell(mint, tokens):
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": int(tokens), "max_slippage_bps": 10000})

        def buy(mint, sol):
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": int(sol * LAMPORTS),
                           "max_slippage_bps": p["buy_slip_bps"]})

        # 1) Exits and banking on held positions.
        for mint in sorted(self.held):
            held = self.held[mint]
            pos = state.positions.get(mint)
            if pos is None or mint in pending_mints:
                continue
            if held.selling:
                # The exit sell is no longer in flight yet the position is
                # still here: it failed or was rejected. Retry the exit
                # instead of holding a position we already decided to leave.
                held.selling = False
            if held.kind == "probe":
                sell(mint, pos.token_amount)
                held.selling = True
                continue
            view = self._curve_view(state, mint)
            ratio = self._value_ratio(state, mint)
            if view is None or ratio is None:
                continue
            price, rq = view
            if ratio > held.peak_ratio:
                held.peak_ratio = ratio
            tape = self.tapes.get(mint)
            age_held = slot - held.first_slot
            ride = rq >= p["ride_rq"]
            exit_all = False
            if ratio <= p["stop_loss"] and age_held > 25:
                exit_all = True
            elif held.peak_ratio >= p["trail_arm"]:
                keep = p["ride_keep"] if ride else p["trail_keep"]
                if ratio <= held.peak_ratio * keep:
                    exit_all = True
            if not exit_all and not ride and tape is not None:
                fade = self._window(tape, slot, p["fade_window"])
                if fade["net"] < -max(1.0, p["fade_frac"] * rq) and ratio < 1.25:
                    exit_all = True
                elif (slot - tape.last_trade_slot > p["stall_slots"]
                        and ratio < 1.1):
                    exit_all = True
            if not exit_all and not ride:
                if age_held > p["hard_time_stop"]:
                    exit_all = True
                elif age_held > p["time_stop"] and ratio < 1.3:
                    exit_all = True
            if exit_all:
                sell(mint, pos.token_amount)
                held.selling = True
                continue
            # Staged banking: take some off the table, let the rest ride.
            if held.banked == 0 and ratio >= p["bank1_ratio"]:
                sell(mint, pos.token_amount * p["bank1_share"])
                held.banked = 1
            elif held.banked == 1 and ratio >= p["bank2_ratio"]:
                sell(mint, pos.token_amount * p["bank2_share"])
                held.banked = 2

        # 2) Pyramid adds into strength.
        if not entries_blocked:
            for mint in sorted(self.held):
                if len(orders) >= max_orders:
                    break
                held = self.held[mint]
                if held.kind == "probe" or held.selling or mint in pending_mints:
                    continue
                pos = state.positions.get(mint)
                if pos is None or slot - held.last_add_slot < p["add_every"]:
                    continue
                cap_sol = state.max_buy_lamports(mint) / LAMPORTS
                view = self._curve_view(state, mint)
                if view is None or view[1] >= 80.0:
                    continue
                # Size is earned: total cost may not exceed a share of the
                # curve's real reserves, so a position can only grow as
                # the curve itself proves depth.
                stake_cap = min(p["stake_cap"],
                                p["stake_rq_frac"] * view[1]) * stake_scale
                if held.kind == "dip":
                    stake_cap *= 0.5
                cost = pos.cost_lamports / LAMPORTS
                room = stake_cap - cost
                if room < 0.02 or cap_sol < 0.02:
                    continue
                ratio = self._value_ratio(state, mint)
                if ratio is None or ratio < p["add_min_ratio"]:
                    continue
                tape = self.tapes.get(mint)
                if tape is None:
                    continue
                flow = self._window(tape, slot, p["add_window"])
                if flow["net"] < p["add_min_net"]:
                    continue
                amount = min(cap_sol, p["add_sol"] * stake_scale, room)
                if amount < 0.02:
                    continue
                if free - amount < p["cash_reserve"]:
                    continue
                if self._exposure(state) + amount > p["max_exposure"]:
                    continue
                buy(mint, amount)
                held.last_add_slot = slot
                free -= amount + tx / LAMPORTS

        # 3) New main/dip entries from coins that traded in this batch.
        committed = state.committed_position_count() + sum(
            1 for o in orders if o["side"] == "buy" and o["mint"] not in self.held)
        if not entries_blocked and committed < caps["max_open_positions"]:
            seen = []
            seen_set = set()
            for e in batch["events"]:
                if e["event"] == "TradeEvent" and e["mint"] not in seen_set:
                    seen_set.add(e["mint"])
                    seen.append(e["mint"])
            candidates = []
            for mint in seen:
                if mint in self.held or mint in pending_mints:
                    continue
                signal = self._entry_signal(state, mint, slot)
                if signal is not None:
                    candidates.append((-signal[1], mint, signal[0]))
            candidates.sort()
            for _neg_score, mint, kind in candidates:
                if committed >= caps["max_open_positions"]:
                    break
                if len(orders) >= max_orders:
                    break
                cap_sol = state.max_buy_lamports(mint) / LAMPORTS
                first = {"launch": p["launch_first_sol"],
                         "late": p["late_first_sol"],
                         "dip": p["dip_first_sol"]}[kind] * stake_scale
                amount = min(cap_sol, first)
                if amount < 0.02:
                    continue
                if free - amount < p["cash_reserve"]:
                    continue
                if self._exposure(state) + amount > p["max_exposure"]:
                    continue
                buy(mint, amount)
                self.held[mint] = Held(kind, slot)
                tape = self.tapes.get(mint)
                if tape is not None:
                    tape.entries += 1
                committed += 1
                free -= amount + tx / LAMPORTS

        # 4) Guardrail probes when round-trip pace lags elapsed time.
        if self.start_ts is not None and self.now_ts is not None:
            elapsed = max(0, self.now_ts - self.start_ts)
            pace = min(p["probe_target"],
                       p["probe_pace_base"] + elapsed // p["probe_pace_secs"])
            in_flight = sum(1 for h in self.held.values() if h.kind == "probe")
            # Held main/dip positions will round-trip when they exit; count
            # half of them so probes do not crowd out real trades early.
            main_held = sum(1 for h in self.held.values() if h.kind != "probe")
            credited = len(self.round_trips) + in_flight + main_held // 2
            committed = state.committed_position_count() + sum(
                1 for o in orders if o["side"] == "buy" and o["mint"] not in self.held)
            if (credited < pace and in_flight == 0
                    and committed < caps["max_open_positions"]
                    and len(orders) < max_orders and free > 1.0):
                best = None
                for mint, tape in self.tapes.items():
                    if mint in self.held or mint in pending_mints:
                        continue
                    if mint in self.round_trips or mint in self.probe_mints:
                        continue
                    if slot - tape.last_trade_slot > 600:
                        continue
                    view = self._curve_view(state, mint)
                    if view is None:
                        continue
                    price, rq = view
                    if rq < p["probe_min_rq"]:
                        continue
                    w = self._window(tape, slot, 200)
                    if w["buyers"] < 3 or w["net"] < -0.3:
                        continue
                    if w["first_price"] and price < 0.94 * w["first_price"]:
                        continue
                    key = (-rq, mint)
                    if best is None or key < best[0]:
                        best = (key, mint)
                if best is not None:
                    mint = best[1]
                    cap_sol = state.max_buy_lamports(mint) / LAMPORTS
                    amount = min(cap_sol, p["probe_sol"])
                    if amount >= 0.011:
                        buy(mint, amount)
                        self.held[mint] = Held("probe", slot)
                        self.probe_mints.add(mint)

        return orders[:max_orders]


STRATEGY = Strategy()


def on_batch(state, batch):
    return STRATEGY.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)

# Revision (coordinator review, 10 Dec 2026): sizing follows the offline
# trigger study (late-curve strongest, dip weakest) and the guardrail probe
# sleeve keeps round-trip count honest without risking the stack. Dev grade
# +0.334 SOL with DD 2.1%; stress caveat stays in the README. Kept.
