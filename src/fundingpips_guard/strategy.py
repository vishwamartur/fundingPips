"""Pure technical-analysis signal engine — no MT5 dependency.

Implements a trend-following EMA crossover strategy with RSI confirmation
and ATR-based stop/target placement.  All calculations use raw OHLCV data
passed in as plain lists so the strategy can be unit-tested deterministically.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from .config import StrategyConfig
from .models import Side


class SignalType(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    NO_SIGNAL = "NO_SIGNAL"


@dataclass(frozen=True)
class Signal:
    signal_type: SignalType
    symbol: str
    side: Side | None
    entry_price: float
    stop_loss: float | None
    take_profit: float | None
    atr: float
    reason: str
    generated_at: datetime


def calculate_ema(prices: list[float], period: int) -> list[float]:
    """Exponential moving average.  Returns a list the same length as *prices*;
    elements before index ``period - 1`` are set to ``NaN``."""
    if len(prices) < period:
        return [float("nan")] * len(prices)

    multiplier = 2.0 / (period + 1)
    ema_values: list[float] = [float("nan")] * (period - 1)
    # Seed with SMA of the first *period* values.
    sma = sum(prices[:period]) / period
    ema_values.append(sma)
    for price in prices[period:]:
        sma = price * multiplier + ema_values[-1] * (1 - multiplier)
        ema_values.append(sma)
    return ema_values


def calculate_rsi(prices: list[float], period: int) -> list[float]:
    """Relative Strength Index using the Wilder smoothing method."""
    if len(prices) < period + 1:
        return [float("nan")] * len(prices)

    rsi_values: list[float] = [float("nan")] * period
    deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [max(d, 0.0) for d in deltas[:period]]
    losses = [max(-d, 0.0) for d in deltas[:period]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    if avg_loss == 0:
        rsi_values.append(100.0)
    else:
        rs = avg_gain / avg_loss
        rsi_values.append(100.0 - 100.0 / (1.0 + rs))

    for delta in deltas[period:]:
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            rsi_values.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi_values.append(100.0 - 100.0 / (1.0 + rs))
    return rsi_values


def calculate_atr(
    highs: list[float], lows: list[float], closes: list[float], period: int
) -> list[float]:
    """Average True Range using Wilder smoothing."""
    if len(closes) < period + 1:
        return [float("nan")] * len(closes)

    true_ranges: list[float] = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        true_ranges.append(tr)

    atr_values: list[float] = [float("nan")] * (period - 1)
    first_atr = sum(true_ranges[:period]) / period
    atr_values.append(first_atr)
    for tr in true_ranges[period:]:
        first_atr = (first_atr * (period - 1) + tr) / period
        atr_values.append(first_atr)
    return atr_values


class TrendStrategy:
    """EMA crossover + RSI confirmation + ATR-based SL/TP."""

    def __init__(self, config: StrategyConfig) -> None:
        self.config = config
        # Enough bars to warm up the slowest indicator.
        self.required_bars = max(
            config.slow_ema, config.rsi_period, config.atr_period
        ) + 10

    def evaluate(self, symbol: str, bars: list[dict[str, Any]]) -> Signal:
        """Evaluate OHLCV *bars* (oldest first) and return a signal.

        Each bar dict must contain keys: ``open``, ``high``, ``low``,
        ``close``, ``time`` (UTC epoch seconds).
        """
        now = datetime.now(timezone.utc)
        no_signal = Signal(
            SignalType.NO_SIGNAL, symbol, None, 0.0, None, None, 0.0,
            "insufficient data", now,
        )

        if len(bars) < self.required_bars:
            return no_signal

        closes = [b["close"] for b in bars]
        highs = [b["high"] for b in bars]
        lows = [b["low"] for b in bars]

        # ---------- session filter ----------
        current_hour = now.hour
        if self.config.session_start_utc <= self.config.session_end_utc:
            in_session = self.config.session_start_utc <= current_hour < self.config.session_end_utc
        else:  # wraps midnight, e.g. 22 → 6
            in_session = current_hour >= self.config.session_start_utc or current_hour < self.config.session_end_utc
        if not in_session:
            return Signal(
                SignalType.NO_SIGNAL, symbol, None, 0.0, None, None, 0.0,
                "outside trading session", now,
            )

        fast_ema = calculate_ema(closes, self.config.fast_ema)
        slow_ema = calculate_ema(closes, self.config.slow_ema)
        rsi = calculate_rsi(closes, self.config.rsi_period)
        atr = calculate_atr(highs, lows, closes, self.config.atr_period)

        # We need at least the two most recent values for crossover detection.
        if any(
            v != v  # NaN check
            for v in (fast_ema[-1], fast_ema[-2], slow_ema[-1], slow_ema[-2], rsi[-1], atr[-1])
        ):
            return no_signal

        current_atr = atr[-1]
        entry_price = closes[-1]

        # ---------- crossover detection ----------
        # Current bar: fast above slow; previous bar: fast at or below slow → bullish cross.
        bullish_cross = fast_ema[-1] > slow_ema[-1] and fast_ema[-2] <= slow_ema[-2]
        bearish_cross = fast_ema[-1] < slow_ema[-1] and fast_ema[-2] >= slow_ema[-2]

        if bullish_cross and rsi[-1] < self.config.rsi_overbought:
            sl = entry_price - current_atr * self.config.atr_sl_multiplier
            tp = entry_price + current_atr * self.config.atr_tp_multiplier
            return Signal(
                SignalType.LONG, symbol, Side.BUY, entry_price, sl, tp,
                current_atr,
                f"EMA {self.config.fast_ema}/{self.config.slow_ema} bullish cross, "
                f"RSI {rsi[-1]:.1f}, ATR {current_atr:.5f}",
                now,
            )

        if bearish_cross and rsi[-1] > self.config.rsi_oversold:
            sl = entry_price + current_atr * self.config.atr_sl_multiplier
            tp = entry_price - current_atr * self.config.atr_tp_multiplier
            return Signal(
                SignalType.SHORT, symbol, Side.SELL, entry_price, sl, tp,
                current_atr,
                f"EMA {self.config.fast_ema}/{self.config.slow_ema} bearish cross, "
                f"RSI {rsi[-1]:.1f}, ATR {current_atr:.5f}",
                now,
            )

        return Signal(
            SignalType.NO_SIGNAL, symbol, None, entry_price, None, None,
            current_atr, "no crossover", now,
        )
