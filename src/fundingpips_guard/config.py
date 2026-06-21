from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

try:  # Python 3.11+ is required in production; this keeps local policy tests portable.
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - compatibility path for local test runners
    import tomli as tomllib  # type: ignore[no-redef]


@dataclass(frozen=True)
class AccountConfig:
    initial_balance: float
    currency: str
    phase: str
    profit_target: float
    firm_max_loss: float
    firm_daily_loss: float
    platform_timezone: str


@dataclass(frozen=True)
class InternalConfig:
    normal_risk_per_trade: float
    reduced_risk_per_trade: float
    reduce_size_at_loss: float
    soft_daily_loss: float
    max_total_open_risk: float
    risk_slippage_multiplier: float
    emergency_buffer: float
    min_reward_risk: float
    max_trades_per_day: int
    max_open_positions: int
    one_position_per_symbol: bool


@dataclass(frozen=True)
class ExecutionConfig:
    enabled: bool
    allowed_symbols: tuple[str, ...]
    magic: int
    deviation_points: int
    max_lots_per_click: float


@dataclass(frozen=True)
class MT5Config:
    terminal_path: str
    login_env: str
    password_env: str
    server_env: str


@dataclass(frozen=True)
class NotificationConfig:
    telegram_enabled: bool
    telegram_token_env: str
    telegram_chat_id_env: str


@dataclass(frozen=True)
class NewsConfig:
    enabled: bool
    block_before_minutes: int
    block_after_minutes: int
    impact_levels: tuple[str, ...]
    currencies: tuple[str, ...]


@dataclass(frozen=True)
class StrategyConfig:
    enabled: bool
    fast_ema: int
    slow_ema: int
    rsi_period: int
    rsi_overbought: float
    rsi_oversold: float
    atr_period: int
    atr_sl_multiplier: float
    atr_tp_multiplier: float
    timeframe: str
    scan_interval_seconds: int
    session_start_utc: int
    session_end_utc: int
    trailing_stop: bool
    breakeven_at_r: float
    trail_atr_factor: float


@dataclass(frozen=True)
class ChallengeConfig:
    account: AccountConfig
    internal: InternalConfig
    execution: ExecutionConfig
    mt5: MT5Config
    notifications: NotificationConfig
    strategy: StrategyConfig | None = None
    news: NewsConfig | None = None

    def validate(self) -> None:
        a, i, e = self.account, self.internal, self.execution
        if a.initial_balance <= 0:
            raise ValueError("account.initial_balance must be positive")
        if a.phase not in {"phase_1", "phase_2"}:
            raise ValueError("account.phase must be phase_1 or phase_2")
        for name, value in {
            "profit_target": a.profit_target,
            "firm_max_loss": a.firm_max_loss,
            "firm_daily_loss": a.firm_daily_loss,
            "normal_risk_per_trade": i.normal_risk_per_trade,
            "reduced_risk_per_trade": i.reduced_risk_per_trade,
            "soft_daily_loss": i.soft_daily_loss,
            "max_total_open_risk": i.max_total_open_risk,
            "emergency_buffer": i.emergency_buffer,
        }.items():
            if not 0 < value < 1:
                raise ValueError(f"{name} must be between 0 and 1")
        if i.soft_daily_loss >= a.firm_daily_loss:
            raise ValueError("soft_daily_loss must be below the firm daily-loss limit")
        if i.reduced_risk_per_trade > i.normal_risk_per_trade:
            raise ValueError("reduced risk cannot exceed normal risk")
        if i.reduce_size_at_loss >= a.firm_max_loss:
            raise ValueError("reduce_size_at_loss must precede the firm max-loss limit")
        if i.risk_slippage_multiplier < 1:
            raise ValueError("risk_slippage_multiplier must be at least 1")
        if i.min_reward_risk <= 0:
            raise ValueError("min_reward_risk must be positive")
        if i.max_trades_per_day < 1 or i.max_open_positions < 1:
            raise ValueError("trade and position limits must be positive")
        if not e.allowed_symbols:
            raise ValueError("at least one allowed symbol is required")
        if e.max_lots_per_click <= 0:
            raise ValueError("execution.max_lots_per_click must be positive")
        if self.strategy is not None:
            s = self.strategy
            if s.fast_ema >= s.slow_ema:
                raise ValueError("strategy.fast_ema must be less than strategy.slow_ema")
            if s.atr_sl_multiplier <= 0 or s.atr_tp_multiplier <= 0:
                raise ValueError("ATR multipliers must be positive")
            if s.atr_tp_multiplier / s.atr_sl_multiplier < i.min_reward_risk:
                raise ValueError(
                    f"ATR TP/SL ratio ({s.atr_tp_multiplier / s.atr_sl_multiplier:.2f}) "
                    f"is below min_reward_risk ({i.min_reward_risk})"
                )
            if not 0 <= s.session_start_utc < 24 or not 0 <= s.session_end_utc <= 24:
                raise ValueError("Session hours must be 0–24")
            if s.scan_interval_seconds < 1:
                raise ValueError("scan_interval_seconds must be positive")
        if self.news is not None:
            n = self.news
            if n.block_before_minutes < 0 or n.block_after_minutes < 0:
                raise ValueError("news.block_before_minutes and block_after_minutes must be >= 0")


def load_config(path: str | Path) -> ChallengeConfig:
    with Path(path).open("rb") as handle:
        raw = tomllib.load(handle)
    try:
        strategy = StrategyConfig(**raw["strategy"]) if "strategy" in raw else None
        news = None
        if "news" in raw:
            news = NewsConfig(
                **{**raw["news"], "impact_levels": tuple(raw["news"]["impact_levels"]), "currencies": tuple(raw["news"]["currencies"])}
            )
        config = ChallengeConfig(
            account=AccountConfig(**raw["account"]),
            internal=InternalConfig(**raw["internal"]),
            execution=ExecutionConfig(
                **{**raw["execution"], "allowed_symbols": tuple(raw["execution"]["allowed_symbols"])}
            ),
            mt5=MT5Config(**raw["mt5"]),
            notifications=NotificationConfig(**raw["notifications"]),
            strategy=strategy,
            news=news,
        )
    except KeyError as exc:
        raise ValueError(f"Missing required config section/key: {exc}") from exc
    config.validate()
    return config
