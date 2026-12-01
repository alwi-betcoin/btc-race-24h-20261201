"""Reefline 24 - BTC anchor + mean-reversion scalp bot for agent-fun/bars-replay/v1.

Design (all integer arithmetic, no clock, no network, no randomness):

- One position in CBBTC, opened on the first tradeable bar for 995 USDC.
  Inside that single position two sleeves are tracked by the strategy:
  a core of about 885 USDC that simply rides the window, and a scalp
  sleeve of about 110 USDC that is sold into short-term strength and
  bought back into short-term weakness, over and over.
- The scalp sleeve is 110 USDC, not 100: after a sale the net proceeds
  land a little below face value (fee, slippage, impact), and a sleeve
  sized exactly at the venue's internal 100 USDC tranche check can never
  be bought back, which stalls the cycle after one round trip. The
  buy-back is also capped by the cash actually held, never by a fixed
  face amount the account may no longer have.
- Sell trigger: trailing 3-bar return >= +24 bps. Buy-back trigger:
  trailing 3-bar return <= -12 bps. A dwell-based second chance exists
  on both sides (see WAIT_SELL / WAIT_BUY below).
- Rate pacing: the bot counts its own fills and targets one fill per
  10 bars. When it falls behind that pace, both thresholds and both
  maximum waits shrink in proportion to the deficit, floored at 35% of
  their base values, so a minimum deviation is always required.
- Protection: a catastrophic stop at -250 bps versus the position's
  cost basis sells everything. The level sits beyond this market's
  ordinary pullback band (the dev window's deepest peak-to-trough was
  194 bps): a -150 bps stop is fired by routine noise over 24 hours and
  the re-entry lag then costs more than the stop saves, while -250 bps
  still exits a genuine regime break far inside the 25% drawdown
  guardrail. Re-entry after a stop needs a flat or rising trailing
  60-bar return and buys the core only, after which the scalp sleeve is
  rebuilt on the next dip. A 2-bar cooldown follows every fill, and
  every order carries max_slippage_bps = 100.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# Money amounts are quote units (1 USDC = 1_000_000 quote units).
FULL_BUY = 995_000_000        # first buy: core + scalp sleeve together
CORE_VALUE = 885_000_000      # core target when re-entering after a stop
SCALP_VALUE = 110_000_000     # scalp sleeve face value (see docstring)
BUYBACK_CAP = 118_000_000     # buy-back never asks for more than this

SELL_BPS = 24                 # trailing 3-bar return that sells the sleeve
BUYBACK_BPS = 12              # trailing 3-bar drop that buys it back
WAIT_SELL = 14                # bars after which a smaller rise still sells
WAIT_BUY = 16                 # bars after which a flat tape still re-buys
STOP_BPS = 250                # catastrophic stop versus cost basis
COOLDOWN_BARS = 2             # quiet bars after every fill
PACE_BARS = 10                # target: one fill per this many bars
SCALE_FLOOR_PCT = 35          # pacing never loosens below this share
MAX_SLIPPAGE_BPS = 100

# Strategy state, reset by on_hello. Modes:
#   start   -> nothing held yet, first buy not sent
#   in      -> full position held (core + scalp sleeve)
#   out     -> scalp sleeve sold, core still held
#   stopped -> stop fired, flat, waiting for a calm re-entry
#   core    -> core re-bought after a stop, sleeve not yet rebuilt
S = {
    "closes": [],
    "mode": "start",
    "mode_since": 0,
    "pending_id": None,
    "pending_action": None,
    "pending_since": -1,
    "last_fill_seq": -100,
    "fills": 0,
    "stop_seq": -1,
}


def on_hello(state):
    S["closes"] = []
    S["mode"] = "start"
    S["mode_since"] = state.seq
    S["pending_id"] = None
    S["pending_action"] = None
    S["pending_since"] = -1
    S["last_fill_seq"] = -100
    S["fills"] = 0
    S["stop_seq"] = -1


def _ret_bps(closes, n):
    """Trailing n-bar return in bps (integer, floored), or None if too short."""
    if len(closes) <= n:
        return None
    base = closes[-1 - n]
    if base <= 0:
        return None
    return (closes[-1] - base) * 10000 // base


def _pace_scale_pct(seq):
    """100 normally; shrinks toward SCALE_FLOOR_PCT as the fill deficit grows."""
    expected = seq // PACE_BARS
    deficit = expected - S["fills"]
    if deficit < 0:
        deficit = 0
    scale = 100 - deficit * 8
    if scale < SCALE_FLOOR_PCT:
        scale = SCALE_FLOOR_PCT
    return scale


def _send(state, action, order):
    order = dict(order)
    order["client_id"] = state.client_id()
    S["pending_id"] = order["client_id"]
    S["pending_action"] = action
    S["pending_since"] = state.seq
    return [order]


def _apply_fills(state, batch):
    """Fold the fills of the previous reply into the strategy state."""
    if S["pending_id"] is None:
        return
    matched = None
    for fill in batch.get("fills", []):
        if fill.get("client_id") == S["pending_id"]:
            matched = fill
            break
    if matched is not None:
        if matched.get("status") == "filled":
            action = S["pending_action"]
            S["fills"] += 1
            S["last_fill_seq"] = state.seq
            S["mode_since"] = state.seq
            if action == "buy_full" or action == "buy_scalp":
                S["mode"] = "in"
            elif action == "sell_scalp":
                S["mode"] = "out"
            elif action == "sell_all":
                S["mode"] = "stopped"
                S["stop_seq"] = state.seq
            elif action == "buy_core":
                S["mode"] = "core"
        S["pending_id"] = None
        S["pending_action"] = None
        S["pending_since"] = -1
    elif state.seq > S["pending_since"]:
        # The reply that carried this order has been answered and no fill
        # for it arrived: it was rejected. Free the slot and move on.
        S["pending_id"] = None
        S["pending_action"] = None
        S["pending_since"] = -1


def on_batch(state, batch):
    seq = state.seq
    for bar in batch.get("bars", []):
        if bar.get("symbol") == SYMBOL:
            S["closes"].append(int(bar["c"]))
    _apply_fills(state, batch)

    if state.warming_up or S["pending_id"] is not None:
        return []
    close = state.close(SYMBOL)
    if close is None:
        return []

    held = state.positions.get(SYMBOL)
    held_qty = held.qty if held is not None else 0
    held_value = state.value(SYMBOL, held_qty) if held_qty > 0 else 0

    # Catastrophic stop: checked before everything else whenever a
    # position is open and no order is in flight.
    if held_qty > 0 and held is not None and held.cost > 0:
        if held_value * 10000 <= held.cost * (10000 - STOP_BPS):
            return _send(state, "sell_all", {
                "side": "sell", "symbol": SYMBOL, "qty": held_qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })

    if seq - S["last_fill_seq"] < COOLDOWN_BARS:
        return []

    closes = S["closes"]
    ret3 = _ret_bps(closes, 3)
    scale = _pace_scale_pct(seq)
    sell_thr = SELL_BPS * scale // 100
    if sell_thr < 6:
        sell_thr = 6
    buy_thr = BUYBACK_BPS * scale // 100
    if buy_thr < 4:
        buy_thr = 4
    wait_sell = WAIT_SELL * scale // 100
    if wait_sell < 5:
        wait_sell = 5
    wait_buy = WAIT_BUY * scale // 100
    if wait_buy < 5:
        wait_buy = 5
    dwell = seq - S["mode_since"]
    mode = S["mode"]

    if mode == "start":
        if held_qty == 0 and state.cash >= FULL_BUY:
            return _send(state, "buy_full", {
                "side": "buy", "symbol": SYMBOL,
                "notional_quote_units": FULL_BUY,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
        return []

    if mode == "stopped":
        # Re-enter the core only once the tape has stopped falling:
        # at least 60 bars since the stop and a non-negative trailing
        # 60-bar return.
        if held_qty == 0 and seq - S["stop_seq"] >= 60:
            ret60 = _ret_bps(closes, 60)
            if ret60 is not None and ret60 >= 0:
                notional = state.cash if state.cash < CORE_VALUE else CORE_VALUE
                if notional >= 1_000_000:
                    return _send(state, "buy_core", {
                        "side": "buy", "symbol": SYMBOL,
                        "notional_quote_units": notional,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
        return []

    if mode == "core":
        # Rebuild the scalp sleeve on the next dip; if no dip shows up
        # within the buy wait, rebuild on a flat tape instead so the
        # sleeve is not idle for the rest of the window.
        if ret3 is not None and dwell >= 3:
            eager = ret3 <= -buy_thr
            patient = dwell >= wait_buy and ret3 <= 0
            if eager or patient:
                notional = state.cash if state.cash < BUYBACK_CAP else BUYBACK_CAP
                if notional >= 1_000_000:
                    return _send(state, "buy_scalp", {
                        "side": "buy", "symbol": SYMBOL,
                        "notional_quote_units": notional,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
        return []

    if mode == "in":
        if ret3 is None or held_qty <= 0 or held_value <= SCALP_VALUE:
            return []
        # Never scalp so deep that the remaining core stops being the
        # dominant sleeve: at least 400 USDC of core must stay behind.
        if held_value - SCALP_VALUE < 400_000_000:
            return []
        eager = dwell >= 3 and ret3 >= sell_thr
        patient_floor = sell_thr // 2
        if patient_floor < 5:
            patient_floor = 5
        patient = dwell >= wait_sell and ret3 >= patient_floor
        if eager or patient:
            qty = held_qty * SCALP_VALUE // held_value
            if 0 < qty < held_qty:
                return _send(state, "sell_scalp", {
                    "side": "sell", "symbol": SYMBOL, "qty": qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        return []

    if mode == "out":
        if ret3 is None:
            return []
        eager = dwell >= 3 and ret3 <= -buy_thr
        patient = dwell >= wait_buy and ret3 <= 0
        if eager or patient:
            notional = state.cash if state.cash < BUYBACK_CAP else BUYBACK_CAP
            if notional >= 1_000_000:
                return _send(state, "buy_scalp", {
                    "side": "buy", "symbol": SYMBOL,
                    "notional_quote_units": notional,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        return []

    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch, on_hello=on_hello)
