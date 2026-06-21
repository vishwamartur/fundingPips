from __future__ import annotations

from collections.abc import Callable

from .config import ChallengeConfig
from .models import (
    AccountSnapshot,
    DailyBaseline,
    Decision,
    DecisionKind,
    OrderIntent,
    Position,
    Side,
    SymbolSpec,
)

LossEstimator = Callable[[Side, str, float, float, float], float]


class GuardEngine:
    """Pure risk policy. It has no MT5 dependency, making policy tests deterministic."""

    def __init__(self, config: ChallengeConfig) -> None:
        self.config = config

    @property
    def static_firm_floor(self) -> float:
        a = self.config.account
        return a.initial_balance * (1 - a.firm_max_loss)

    def daily_firm_floor(self, baseline: DailyBaseline) -> float:
        return baseline.baseline * (1 - self.config.account.firm_daily_loss)

    def soft_daily_floor(self, baseline: DailyBaseline) -> float:
        return baseline.baseline * (1 - self.config.internal.soft_daily_loss)

    def _static_buffer(self) -> float:
        return self.config.account.initial_balance * self.config.internal.emergency_buffer

    def _daily_buffer(self, baseline: DailyBaseline) -> float:
        return baseline.baseline * self.config.internal.emergency_buffer

    def effective_risk_per_trade(self, snapshot: AccountSnapshot) -> float:
        reference_value = min(snapshot.balance, snapshot.equity)
        loss_from_start = max(0.0, (self.config.account.initial_balance - reference_value) / self.config.account.initial_balance)
        if loss_from_start >= self.config.internal.reduce_size_at_loss:
            return self.config.internal.reduced_risk_per_trade
        return self.config.internal.normal_risk_per_trade

    def health(self, snapshot: AccountSnapshot, baseline: DailyBaseline | None) -> Decision:
        """Return the account-level decision before considering a new order."""
        a = self.config.account
        if snapshot.currency.upper() != a.currency.upper():
            return Decision(
                DecisionKind.HALT,
                "ACCOUNT_CURRENCY_MISMATCH",
                f"MT5 reports {snapshot.currency}; configuration requires {a.currency}.",
            )
        if baseline is None:
            return Decision(
                DecisionKind.HALT,
                "DAILY_BASELINE_MISSING",
                "No verified UTC+3 opening balance/equity is stored for this platform day.",
            )

        static_floor = self.static_firm_floor
        daily_floor = self.daily_firm_floor(baseline)
        metrics = {
            "balance": round(snapshot.balance, 2),
            "equity": round(snapshot.equity, 2),
            "static_firm_floor": round(static_floor, 2),
            "daily_firm_floor": round(daily_floor, 2),
            "soft_daily_floor": round(self.soft_daily_floor(baseline), 2),
        }

        # The firm's static loss rule applies to either balance or equity. The
        # daily rule is equity based, using the higher daily opening value.
        if snapshot.balance <= static_floor or snapshot.equity <= static_floor:
            return Decision(
                DecisionKind.EMERGENCY_CLOSE,
                "STATIC_FIRM_LIMIT_TOUCHED",
                "Static 6% firm floor has been touched; close exposure and stop.",
                metrics,
            )
        if snapshot.equity <= daily_floor:
            return Decision(
                DecisionKind.EMERGENCY_CLOSE,
                "DAILY_FIRM_LIMIT_TOUCHED",
                "Daily 3% firm floor has been touched; close exposure and stop.",
                metrics,
            )

        if (
            snapshot.equity <= static_floor + self._static_buffer()
            or snapshot.balance <= static_floor + self._static_buffer()
        ):
            return Decision(
                DecisionKind.EMERGENCY_CLOSE,
                "STATIC_EMERGENCY_BUFFER",
                "Account is inside the static-loss emergency buffer; flatten immediately.",
                metrics,
            )
        if snapshot.equity <= daily_floor + self._daily_buffer(baseline):
            return Decision(
                DecisionKind.EMERGENCY_CLOSE,
                "DAILY_EMERGENCY_BUFFER",
                "Account is inside the daily-loss emergency buffer; flatten immediately.",
                metrics,
            )
        if snapshot.equity <= self.soft_daily_floor(baseline):
            return Decision(
                DecisionKind.HALT,
                "SOFT_DAILY_STOP",
                "Internal daily stop reached; do not open any new trades today.",
                metrics,
            )
        return Decision(DecisionKind.ALLOW, "ACCOUNT_HEALTHY", "Account is inside all configured risk buffers.", metrics)

    def preflight(
        self,
        snapshot: AccountSnapshot,
        baseline: DailyBaseline | None,
        daily_trade_count: int,
        intent: OrderIntent,
        spec: SymbolSpec,
        estimate_loss: LossEstimator,
    ) -> Decision:
        health = self.health(snapshot, baseline)
        if not health.allowed:
            return health
        assert baseline is not None  # narrowed by health()
        c, policy = self.config, self.config.internal

        if intent.symbol not in c.execution.allowed_symbols:
            return Decision(DecisionKind.BLOCK, "SYMBOL_NOT_ALLOWED", f"{intent.symbol} is not in execution.allowed_symbols.")
        if daily_trade_count >= policy.max_trades_per_day:
            return Decision(
                DecisionKind.HALT,
                "DAILY_TRADE_CAP",
                f"Daily trade cap ({policy.max_trades_per_day}) is already used.",
                {"daily_trade_count": daily_trade_count},
            )
        if len(snapshot.positions) >= policy.max_open_positions:
            return Decision(
                DecisionKind.BLOCK,
                "OPEN_POSITION_CAP",
                f"Open position cap ({policy.max_open_positions}) is already used.",
            )
        if policy.one_position_per_symbol and any(p.symbol == intent.symbol for p in snapshot.positions):
            return Decision(DecisionKind.BLOCK, "SYMBOL_ALREADY_OPEN", f"An open {intent.symbol} position already exists.")
        volume_ceiling = min(spec.volume_max, c.execution.max_lots_per_click)
        if not spec.volume_min <= intent.volume <= volume_ceiling:
            return Decision(
                DecisionKind.BLOCK,
                "VOLUME_OUT_OF_RANGE",
                f"Volume {intent.volume} is outside the permitted range {spec.volume_min}–{volume_ceiling}.",
            )
        if not self._is_volume_step_valid(intent.volume, spec):
            return Decision(
                DecisionKind.BLOCK,
                "VOLUME_STEP_INVALID",
                f"Volume {intent.volume} is not aligned to broker step {spec.volume_step}.",
            )
        shape_error = self._validate_order_shape(intent, spec)
        if shape_error:
            return shape_error

        candidate_loss = estimate_loss(
            intent.side, intent.symbol, intent.volume, intent.entry_price, intent.stop_loss  # type: ignore[arg-type]
        ) * policy.risk_slippage_multiplier
        if candidate_loss <= 0:
            return Decision(
                DecisionKind.HALT,
                "STOP_RISK_UNAVAILABLE",
                "MT5 could not calculate a positive account-currency loss to the stop; do not submit the order.",
            )

        existing_risk = self._open_stop_risk(snapshot.positions, estimate_loss)
        if existing_risk is None:
            return Decision(
                DecisionKind.HALT,
                "OPEN_POSITION_WITHOUT_STOP",
                "At least one existing position has no valid stop-loss; new risk is blocked.",
            )
        total_risk = existing_risk + candidate_loss
        individual_limit = snapshot.equity * self.effective_risk_per_trade(snapshot)
        portfolio_limit = snapshot.equity * policy.max_total_open_risk
        working_capacity = self._remaining_risk_capacity(snapshot, baseline)
        metrics = {
            "candidate_stop_risk": round(candidate_loss, 2),
            "existing_stop_risk": round(existing_risk, 2),
            "total_stop_risk": round(total_risk, 2),
            "individual_risk_limit": round(individual_limit, 2),
            "portfolio_risk_limit": round(portfolio_limit, 2),
            "remaining_floor_capacity": round(working_capacity, 2),
            "effective_risk_per_trade_pct": round(self.effective_risk_per_trade(snapshot) * 100, 3),
        }
        if candidate_loss > individual_limit:
            return Decision(
                DecisionKind.BLOCK,
                "PER_TRADE_RISK_EXCEEDED",
                "Stop-loss risk exceeds the current per-trade limit.",
                metrics,
            )
        if total_risk > portfolio_limit:
            return Decision(
                DecisionKind.BLOCK,
                "PORTFOLIO_RISK_EXCEEDED",
                "Combined stop-loss risk exceeds the open-risk cap.",
                metrics,
            )
        if total_risk > working_capacity:
            return Decision(
                DecisionKind.BLOCK,
                "INSUFFICIENT_FLOOR_BUFFER",
                "Combined stop-loss risk would consume the configured buffer to a loss floor.",
                metrics,
            )
        return Decision(DecisionKind.ALLOW, "ORDER_APPROVED", "Order fits all configured risk constraints.", metrics)

    def phase_progress(self, snapshot: AccountSnapshot) -> dict[str, float | bool]:
        target_balance = self.config.account.initial_balance * (1 + self.config.account.profit_target)
        closed_profit = snapshot.balance - self.config.account.initial_balance
        return {
            "target_balance": round(target_balance, 2),
            "closed_profit": round(closed_profit, 2),
            "target_progress_pct": round(max(0.0, closed_profit) / (target_balance - self.config.account.initial_balance) * 100, 2),
            "all_positions_closed": not snapshot.positions,
            "target_reached_with_positions_closed": snapshot.balance >= target_balance and not snapshot.positions,
        }

    def _remaining_risk_capacity(self, snapshot: AccountSnapshot, baseline: DailyBaseline) -> float:
        # Treat the buffer above a firm floor as already spent. This is a risk
        # budget, not a promise: market gaps and execution latency can exceed it.
        capacities = (
            snapshot.equity - self.static_firm_floor - self._static_buffer(),
            snapshot.equity - self.daily_firm_floor(baseline) - self._daily_buffer(baseline),
            snapshot.equity - self.soft_daily_floor(baseline),
        )
        return max(0.0, min(capacities))

    def _open_stop_risk(self, positions: tuple[Position, ...], estimate_loss: LossEstimator) -> float | None:
        total = 0.0
        for position in positions:
            if position.stop_loss is None:
                return None
            loss = estimate_loss(
                position.side,
                position.symbol,
                position.volume,
                position.current_price,
                position.stop_loss,
            )
            if loss < 0:
                return None
            total += loss * self.config.internal.risk_slippage_multiplier
        return total

    def _validate_order_shape(self, intent: OrderIntent, spec: SymbolSpec) -> Decision | None:
        if intent.stop_loss is None or intent.take_profit is None:
            return Decision(DecisionKind.BLOCK, "STOP_AND_TARGET_REQUIRED", "Every entry must include both a stop-loss and take-profit.")
        minimum_distance = spec.stops_level_points * spec.point
        stop_distance = abs(intent.entry_price - intent.stop_loss)
        if stop_distance <= 0 or stop_distance < minimum_distance:
            return Decision(
                DecisionKind.BLOCK,
                "STOP_TOO_CLOSE",
                f"Stop distance must be at least {minimum_distance:g} for {intent.symbol}.",
            )
        if intent.side == Side.BUY and not (intent.stop_loss < intent.entry_price < intent.take_profit):
            return Decision(DecisionKind.BLOCK, "BUY_PRICE_SHAPE_INVALID", "Buy orders require SL < entry < TP.")
        if intent.side == Side.SELL and not (intent.take_profit < intent.entry_price < intent.stop_loss):
            return Decision(DecisionKind.BLOCK, "SELL_PRICE_SHAPE_INVALID", "Sell orders require TP < entry < SL.")
        reward_risk = abs(intent.take_profit - intent.entry_price) / stop_distance
        if reward_risk + 1e-9 < self.config.internal.min_reward_risk:
            return Decision(
                DecisionKind.BLOCK,
                "REWARD_RISK_TOO_LOW",
                f"Reward:risk {reward_risk:.2f} is below the configured {self.config.internal.min_reward_risk:.2f}.",
                {"reward_risk": round(reward_risk, 3)},
            )
        return None

    @staticmethod
    def _is_volume_step_valid(volume: float, spec: SymbolSpec) -> bool:
        steps = (volume - spec.volume_min) / spec.volume_step
        return abs(steps - round(steps)) < 1e-8
