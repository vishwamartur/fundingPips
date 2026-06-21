from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import math
from typing import Any

from .config import ChallengeConfig
from .engine import GuardEngine
from .models import Decision, DecisionKind, OrderIntent, Side
from .mt5_adapter import MetaTrader5Adapter
from .notify import Notifier
from .state import StateStore, platform_day


class GuardService:
    def __init__(
        self,
        config: ChallengeConfig,
        state: StateStore,
        broker: MetaTrader5Adapter,
        notifier: Notifier | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.broker = broker
        self.engine = GuardEngine(config)
        self.notifier = notifier or Notifier(config.notifications)

    def status(self) -> dict[str, Any]:
        snapshot = self.broker.snapshot()
        day = platform_day(snapshot.captured_at, self.config.account.platform_timezone)
        baseline = self.state.get_baseline(day)
        decision = self.engine.health(snapshot, baseline)
        return {
            "trading_day": day,
            "baseline": asdict(baseline) if baseline else None,
            "account": {
                "balance": snapshot.balance,
                "equity": snapshot.equity,
                "free_margin": snapshot.free_margin,
                "currency": snapshot.currency,
                "open_positions": len(snapshot.positions),
            },
            "phase": self.config.account.phase,
            "phase_progress": self.engine.phase_progress(snapshot),
            "daily_trade_count": self.state.count_admitted_orders(day),
            "decision": asdict(decision),
        }

    def record_opening_baseline(
        self, opening_balance: float, opening_equity: float, *, replace: bool = False
    ) -> dict[str, Any]:
        snapshot = self.broker.snapshot()
        day = platform_day(snapshot.captured_at, self.config.account.platform_timezone)
        baseline = self.state.record_baseline(
            day,
            opening_balance,
            opening_equity,
            datetime.now(timezone.utc),
            replace=replace,
        )
        self.state.log_event(datetime.now(timezone.utc), "INFO", "DAILY_BASELINE_RECORDED", f"{day}: {baseline.baseline:.2f}")
        return {"trading_day": day, "baseline": asdict(baseline)}

    def preflight(self, symbol: str, side: Side, volume: float, stop_loss: float, take_profit: float) -> tuple[Decision, OrderIntent]:
        snapshot = self.broker.snapshot()
        day = platform_day(snapshot.captured_at, self.config.account.platform_timezone)
        baseline = self.state.get_baseline(day)
        intent = OrderIntent(
            symbol=symbol,
            side=side,
            volume=volume,
            entry_price=self.broker.market_price(symbol, side),
            stop_loss=stop_loss,
            take_profit=take_profit,
            requested_at=datetime.now(timezone.utc),
        )
        decision = self.engine.preflight(
            snapshot=snapshot,
            baseline=baseline,
            daily_trade_count=self.state.count_admitted_orders(day),
            intent=intent,
            spec=self.broker.symbol_spec(symbol),
            estimate_loss=self.broker.estimate_loss,
        )
        return decision, intent

    def submit(self, symbol: str, side: Side, volume: float, stop_loss: float, take_profit: float, *, live: bool) -> dict[str, Any]:
        decision, intent = self.preflight(symbol, side, volume, stop_loss, take_profit)
        result: dict[str, Any] = {"intent": asdict(intent), "decision": asdict(decision)}
        if not decision.allowed:
            self._event_for_decision(decision)
            return result
        if not live or not self.config.execution.enabled:
            result["execution"] = "NOT_SENT: pass --live and set execution.enabled = true after demo verification."
            return result
        # Preflight is deliberately run immediately before order_send. It cannot
        # eliminate gaps/slippage, which is why the engine applies a risk haircut.
        order_result = self.broker.send_market_order(intent)
        day = platform_day(datetime.now(timezone.utc), self.config.account.platform_timezone)
        self.state.record_admitted_order(day, datetime.now(timezone.utc), symbol, volume, order_result.get("order"))
        self.state.log_event(datetime.now(timezone.utc), "INFO", "ORDER_SENT", f"{symbol} {side.value} {volume}: {order_result}")
        self.notifier.send("INFO", "ORDER_SENT", f"{symbol} {side.value} {volume}; ticket={order_result.get('order')}")
        result["execution"] = order_result
        return result

    def maximum_safe_volume(self, symbol: str, side: Side, stop_loss: float, take_profit: float) -> dict[str, Any]:
        """Find the largest broker-step volume that the exact preflight permits."""
        spec = self.broker.symbol_spec(symbol)
        ceiling = min(spec.volume_max, self.config.execution.max_lots_per_click)
        first, _ = self.preflight(symbol, side, spec.volume_min, stop_loss, take_profit)
        if not first.allowed:
            return {"maximum_safe_volume": 0.0, "decision": asdict(first)}

        steps = int(math.floor((ceiling - spec.volume_min) / spec.volume_step + 1e-9))
        low, high = 0, steps
        approved = 0
        while low <= high:
            middle = (low + high) // 2
            volume = round(spec.volume_min + middle * spec.volume_step, 8)
            decision, _ = self.preflight(symbol, side, volume, stop_loss, take_profit)
            if decision.allowed:
                approved = middle
                low = middle + 1
            elif decision.code in {
                "PER_TRADE_RISK_EXCEEDED",
                "PORTFOLIO_RISK_EXCEEDED",
                "INSUFFICIENT_FLOOR_BUFFER",
            }:
                high = middle - 1
            else:
                return {"maximum_safe_volume": 0.0, "decision": asdict(decision)}
        maximum = round(spec.volume_min + approved * spec.volume_step, 8)
        final, intent = self.preflight(symbol, side, maximum, stop_loss, take_profit)
        return {"maximum_safe_volume": maximum, "intent": asdict(intent), "decision": asdict(final)}

    def monitor_once(self, *, live: bool) -> dict[str, Any]:
        status = self.status()
        raw_decision = status["decision"]
        kind = DecisionKind(raw_decision["kind"])
        if kind != DecisionKind.ALLOW:
            self.notifier.send(kind.value, raw_decision["code"], raw_decision["message"])
            self.state.log_event(datetime.now(timezone.utc), kind.value, raw_decision["code"], raw_decision["message"])
        if kind == DecisionKind.EMERGENCY_CLOSE and live:
            outcomes = self.broker.close_all_positions()
            status["emergency_flatten"] = outcomes
            self.notifier.send("CRITICAL", "EMERGENCY_FLATTEN", f"Attempted to close {len(outcomes)} position(s).")
        return status

    def _event_for_decision(self, decision: Decision) -> None:
        if decision.kind != DecisionKind.ALLOW:
            self.state.log_event(datetime.now(timezone.utc), decision.kind.value, decision.code, decision.message)
            self.notifier.send(decision.kind.value, decision.code, decision.message)
