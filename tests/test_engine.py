from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fundingpips_guard.config import load_config
from fundingpips_guard.engine import GuardEngine
from fundingpips_guard.models import (
    AccountSnapshot,
    DailyBaseline,
    DecisionKind,
    OrderIntent,
    Position,
    Side,
    SymbolSpec,
)


CONFIG = load_config(Path(__file__).parents[1] / "config/challenge.toml")
ENGINE = GuardEngine(CONFIG)
NOW = datetime(2026, 6, 20, 8, tzinfo=timezone.utc)
BASELINE = DailyBaseline("2026-06-20", 5000.0, 5000.0, 5000.0, NOW)
SPEC = SymbolSpec("EURUSD", 0.00001, 0.00001, 1.0, 0.01, 20.0, 0.01, 0)


def snapshot(*, balance: float = 5000, equity: float = 5000, positions: tuple[Position, ...] = ()) -> AccountSnapshot:
    return AccountSnapshot(NOW, balance, equity, 5000, "USD", positions)


def intent(volume: float = 0.04) -> OrderIntent:
    return OrderIntent("EURUSD", Side.BUY, volume, 1.10000, 1.09500, 1.11250, NOW)


def estimated_loss(side: Side, symbol: str, volume: float, from_price: float, to_price: float) -> float:
    # $10/pip/lot, simplified for a deterministic EURUSD test contract.
    return abs(from_price - to_price) * 100_000 * volume


def test_missing_verified_daily_baseline_fails_closed() -> None:
    decision = ENGINE.health(snapshot(), None)
    assert decision.kind == DecisionKind.HALT
    assert decision.code == "DAILY_BASELINE_MISSING"


def test_static_firm_floor_uses_balance_or_equity_and_touches_fail() -> None:
    decision = ENGINE.health(snapshot(balance=4700, equity=4900), BASELINE)
    assert decision.kind == DecisionKind.EMERGENCY_CLOSE
    assert decision.code == "STATIC_FIRM_LIMIT_TOUCHED"


def test_daily_floor_uses_higher_opening_equity() -> None:
    higher_open = DailyBaseline("2026-06-20", 5000, 5100, 5100, NOW)
    # 5100 * 0.97 = 4947: equality is already a firm touch.
    decision = ENGINE.health(snapshot(balance=5000, equity=4947), higher_open)
    assert decision.kind == DecisionKind.EMERGENCY_CLOSE
    assert decision.code == "DAILY_FIRM_LIMIT_TOUCHED"


def test_soft_daily_stop_precedes_firm_daily_limit() -> None:
    decision = ENGINE.health(snapshot(equity=4925), BASELINE)
    assert decision.kind == DecisionKind.HALT
    assert decision.code == "SOFT_DAILY_STOP"


def test_order_within_half_percent_risk_is_approved() -> None:
    decision = ENGINE.preflight(snapshot(), BASELINE, 0, intent(), SPEC, estimated_loss)
    # Raw $20 risk becomes $24 after the 20% slippage haircut, below a $25 limit.
    assert decision.kind == DecisionKind.ALLOW
    assert decision.metrics["candidate_stop_risk"] == 24.0


def test_order_over_half_percent_risk_is_rejected() -> None:
    decision = ENGINE.preflight(snapshot(), BASELINE, 0, intent(0.05), SPEC, estimated_loss)
    assert decision.kind == DecisionKind.BLOCK
    assert decision.code == "PER_TRADE_RISK_EXCEEDED"


def test_risk_reduces_at_three_percent_loss_from_initial_balance() -> None:
    assert ENGINE.effective_risk_per_trade(snapshot(balance=4850, equity=4850)) == 0.0025


def test_unstopped_existing_position_blocks_all_new_risk() -> None:
    existing = Position(1, "GBPUSD", Side.SELL, 0.01, 1.2, 1.2, None, None, 0.0)
    decision = ENGINE.preflight(snapshot(positions=(existing,)), BASELINE, 0, intent(), SPEC, estimated_loss)
    assert decision.kind == DecisionKind.HALT
    assert decision.code == "OPEN_POSITION_WITHOUT_STOP"
