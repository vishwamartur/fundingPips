"""Manage open positions: trailing stops and breakeven moves.

This module never opens new trades.  It only modifies the SL of existing
positions that were opened by the guard.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .config import StrategyConfig
from .models import Position, Side


@dataclass(frozen=True)
class StopUpdate:
    ticket: int
    symbol: str
    old_sl: float | None
    new_sl: float
    reason: str


class PositionManager:
    """Trailing stop and breakeven logic for positions opened by the guard."""

    def __init__(self, config: StrategyConfig) -> None:
        self.config = config

    def check_breakeven(
        self, position: Position, atr: float
    ) -> StopUpdate | None:
        """Move SL to breakeven + tiny buffer once profit reaches *breakeven_at_r* × risk."""
        if position.stop_loss is None:
            return None
        if not self.config.trailing_stop:
            return None

        initial_risk = abs(position.entry_price - position.stop_loss)
        if initial_risk <= 0:
            return None

        breakeven_target = initial_risk * self.config.breakeven_at_r

        if position.side == Side.BUY:
            current_profit = position.current_price - position.entry_price
            # Only act if not yet at breakeven.
            if current_profit >= breakeven_target and position.stop_loss < position.entry_price:
                # Small buffer above entry to cover spread/commission.
                buffer = atr * 0.1
                new_sl = position.entry_price + buffer
                return StopUpdate(
                    position.ticket, position.symbol, position.stop_loss, new_sl,
                    f"breakeven: profit {current_profit:.5f} >= {breakeven_target:.5f} risk",
                )
        else:  # SELL
            current_profit = position.entry_price - position.current_price
            if current_profit >= breakeven_target and position.stop_loss > position.entry_price:
                buffer = atr * 0.1
                new_sl = position.entry_price - buffer
                return StopUpdate(
                    position.ticket, position.symbol, position.stop_loss, new_sl,
                    f"breakeven: profit {current_profit:.5f} >= {breakeven_target:.5f} risk",
                )
        return None

    def check_trailing_stop(
        self, position: Position, atr: float
    ) -> StopUpdate | None:
        """Trail SL by *trail_atr_factor* × ATR behind the current price.

        A trailing stop is only tightened, never loosened.
        """
        if position.stop_loss is None:
            return None
        if not self.config.trailing_stop:
            return None

        trail_distance = atr * self.config.trail_atr_factor

        if position.side == Side.BUY:
            candidate_sl = position.current_price - trail_distance
            # Only move the stop up, never down.
            if candidate_sl > position.stop_loss and candidate_sl > position.entry_price:
                return StopUpdate(
                    position.ticket, position.symbol, position.stop_loss, candidate_sl,
                    f"trail: {candidate_sl:.5f} (ATR×{self.config.trail_atr_factor})",
                )
        else:  # SELL
            candidate_sl = position.current_price + trail_distance
            if candidate_sl < position.stop_loss and candidate_sl < position.entry_price:
                return StopUpdate(
                    position.ticket, position.symbol, position.stop_loss, candidate_sl,
                    f"trail: {candidate_sl:.5f} (ATR×{self.config.trail_atr_factor})",
                )
        return None

    def evaluate_position(
        self, position: Position, atr: float
    ) -> StopUpdate | None:
        """Run the full management pipeline on a single position.

        Breakeven check takes priority; trailing applies only after breakeven.
        """
        be_update = self.check_breakeven(position, atr)
        if be_update is not None:
            return be_update
        return self.check_trailing_stop(position, atr)


def apply_stop_update(mt5_module: Any, update: StopUpdate, magic: int, deviation: int) -> dict[str, Any]:
    """Send a TRADE_ACTION_SLTP request to MT5 to modify the stop-loss."""
    request = {
        "action": mt5_module.TRADE_ACTION_SLTP,
        "position": update.ticket,
        "symbol": update.symbol,
        "sl": update.new_sl,
        "tp": 0.0,  # Keep existing TP — MT5 requires a value; 0 means unchanged.
        "magic": magic,
        "deviation": deviation,
    }
    result = mt5_module.order_send(request)
    if result is None:
        return {"ticket": update.ticket, "ok": False, "error": str(mt5_module.last_error())}
    ok = result.retcode in {mt5_module.TRADE_RETCODE_DONE, mt5_module.TRADE_RETCODE_DONE_PARTIAL}
    outcome = {
        "ticket": update.ticket,
        "ok": ok,
        "retcode": int(result.retcode),
        "comment": str(result.comment),
        "old_sl": update.old_sl,
        "new_sl": update.new_sl,
        "reason": update.reason,
    }
    print(json.dumps({"severity": "INFO", "code": "SL_MODIFIED" if ok else "SL_MODIFY_FAILED", **outcome}), flush=True)
    return outcome
