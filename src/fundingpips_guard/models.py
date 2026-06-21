from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class DecisionKind(str, Enum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    HALT = "HALT"
    EMERGENCY_CLOSE = "EMERGENCY_CLOSE"


@dataclass(frozen=True)
class Position:
    ticket: int
    symbol: str
    side: Side
    volume: float
    entry_price: float
    current_price: float
    stop_loss: float | None
    take_profit: float | None
    profit: float
    opened_at: datetime | None = None


@dataclass(frozen=True)
class AccountSnapshot:
    captured_at: datetime
    balance: float
    equity: float
    free_margin: float
    currency: str
    positions: tuple[Position, ...] = ()


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    point: float
    tick_size: float
    tick_value: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level_points: int


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: Side
    volume: float
    entry_price: float
    stop_loss: float | None
    take_profit: float | None
    requested_at: datetime


@dataclass(frozen=True)
class DailyBaseline:
    trading_day: str
    opening_balance: float
    opening_equity: float
    baseline: float
    recorded_at: datetime


@dataclass(frozen=True)
class Decision:
    kind: DecisionKind
    code: str
    message: str
    metrics: dict[str, float | int | str] = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.kind == DecisionKind.ALLOW

