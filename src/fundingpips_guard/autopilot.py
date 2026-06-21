"""Autonomous trading loop — the orchestrator that ties strategy, guard, and broker together.

The autopilot:

1. Auto-records the daily opening baseline at UTC+3 day rollover.
2. Scans allowed symbols for strategy signals on new bar closes.
3. Routes every signal through the full guard preflight pipeline.
4. Manages open positions with trailing stops and breakeven moves.
5. Runs the emergency monitor every cycle.

It never bypasses the guard.  If the guard says no, the autopilot logs and moves on.
"""
from __future__ import annotations

import json
import signal
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from .config import ChallengeConfig, StrategyConfig
from .models import DecisionKind, Side
from .mt5_adapter import MetaTrader5Adapter
from .news import NewsFilter
from .notify import Notifier
from .position_manager import PositionManager
from .service import GuardService
from .state import StateStore, platform_day
from .strategy import SignalType, TrendStrategy


def _emit(data: Any) -> None:
    """Print a JSON event to stdout for logging and external consumption."""
    def _default(o: Any) -> Any:
        if hasattr(o, "isoformat"):
            return o.isoformat()
        if hasattr(o, "__dataclass_fields__"):
            return asdict(o)  # type: ignore[arg-type]
        raise TypeError(f"Cannot serialize {type(o)!r}")
    print(json.dumps(data, default=_default, sort_keys=True), flush=True)


class Autopilot:
    """Autonomous trading loop that connects strategy to the guard."""

    def __init__(
        self,
        config: ChallengeConfig,
        service: GuardService,
        broker: MetaTrader5Adapter,
        state: StateStore,
        notifier: Notifier | None = None,
    ) -> None:
        if config.strategy is None:
            raise ValueError(
                "The [strategy] section is missing from the configuration. "
                "Autopilot requires strategy settings."
            )
        self.config = config
        self.strategy_config: StrategyConfig = config.strategy
        self.service = service
        self.broker = broker
        self.state = state
        self.notifier = notifier or Notifier(config.notifications)
        self.strategy = TrendStrategy(self.strategy_config)
        self.position_manager = PositionManager(self.strategy_config)
        self.news_filter = NewsFilter(config.news) if config.news else None
        self._last_bar_times: dict[str, float] = {}
        self._last_baseline_day: str = ""
        self._shutdown_requested = False

    def run(self, *, live: bool, interval: float | None = None) -> None:
        """Main loop. Runs until SIGINT/SIGTERM or a fatal error."""
        scan_interval = interval or self.strategy_config.scan_interval_seconds

        # Graceful shutdown on signals.
        def _handle_signal(signum: int, frame: Any) -> None:
            self._shutdown_requested = True

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

        _emit({
            "severity": "INFO",
            "code": "AUTOPILOT_STARTED",
            "live": live,
            "strategy_enabled": self.strategy_config.enabled,
            "symbols": list(self.config.execution.allowed_symbols),
            "timeframe": self.strategy_config.timeframe,
            "scan_interval": scan_interval,
        })
        self.notifier.send(
            "INFO", "AUTOPILOT_STARTED",
            f"Autonomous mode {'LIVE' if live else 'DRY-RUN'}, "
            f"scanning {', '.join(self.config.execution.allowed_symbols)} "
            f"every {scan_interval}s"
        )

        while not self._shutdown_requested:
            try:
                self._tick(live=live)
            except Exception as exc:
                _emit({"severity": "ERROR", "code": "AUTOPILOT_TICK_ERROR", "error": str(exc)})
                self.notifier.send("ERROR", "AUTOPILOT_TICK_ERROR", str(exc))
            time.sleep(max(scan_interval, 1.0))

        _emit({"severity": "INFO", "code": "AUTOPILOT_STOPPED"})
        self.notifier.send("INFO", "AUTOPILOT_STOPPED", "Autopilot loop ended.")

    def _tick(self, *, live: bool) -> None:
        """One complete autopilot cycle."""
        # 1. Auto-record baseline at UTC+3 day boundary.
        self._auto_record_baseline()

        # 2. Health / emergency check (always runs, regardless of strategy enabled).
        monitor_result = self.service.monitor_once(live=live)
        account_decision = DecisionKind(monitor_result["decision"]["kind"])

        if account_decision == DecisionKind.EMERGENCY_CLOSE:
            _emit({"severity": "CRITICAL", "code": "EMERGENCY_DETECTED", "monitor": monitor_result})
            return  # Don't do anything else this cycle.

        # 3. Position management — trailing stops / breakeven on existing positions.
        self._manage_positions()

        # If account is halted or strategy is disabled, skip signal scan.
        if account_decision != DecisionKind.ALLOW:
            return
        if not self.strategy_config.enabled:
            return

        # 4. Signal scan on each allowed symbol.
        for symbol in self.config.execution.allowed_symbols:
            self._scan_symbol(symbol, live=live)

    def _auto_record_baseline(self) -> None:
        """Detect UTC+3 day rollover and auto-record the opening baseline from MT5."""
        try:
            snapshot = self.broker.snapshot()
        except Exception:
            return  # Will retry next tick.

        current_day = platform_day(snapshot.captured_at, self.config.account.platform_timezone)
        if current_day == self._last_baseline_day:
            return  # Same day, nothing to do.

        existing = self.state.get_baseline(current_day)
        if existing is not None:
            self._last_baseline_day = current_day
            return  # Already recorded (possibly manually).

        # Record from MT5's reported values.
        try:
            result = self.service.record_opening_baseline(
                snapshot.balance, snapshot.equity
            )
            self._last_baseline_day = current_day
            _emit({
                "severity": "INFO",
                "code": "AUTO_BASELINE_RECORDED",
                "trading_day": current_day,
                "balance": snapshot.balance,
                "equity": snapshot.equity,
                **result,
            })
            self.notifier.send(
                "INFO", "AUTO_BASELINE_RECORDED",
                f"Day {current_day}: balance={snapshot.balance:.2f}, "
                f"equity={snapshot.equity:.2f}"
            )
        except Exception as exc:
            _emit({"severity": "WARNING", "code": "AUTO_BASELINE_FAILED", "error": str(exc)})

    def _scan_symbol(self, symbol: str, *, live: bool) -> None:
        """Evaluate strategy on one symbol and submit if signal fires."""
        # Check news restriction first
        if self.news_filter:
            restricted, reason = self.news_filter.is_trading_restricted(symbol)
            if restricted:
                # To prevent spam, we don't emit continuously, just skip the scan.
                # (Optional: implement edge-triggered notification for news blocks)
                return

        # Check for new bar — avoid re-evaluating the same bar.
        try:
            bars = self.broker.fetch_rates(
                symbol, self.strategy_config.timeframe,
                self.strategy.required_bars + 5,
            )
        except Exception as exc:
            _emit({"severity": "WARNING", "code": "FETCH_RATES_FAILED", "symbol": symbol, "error": str(exc)})
            return

        if not bars:
            return

        latest_time = bars[-1]["time"]
        if self._last_bar_times.get(symbol) == latest_time:
            return  # Same bar, skip.
        self._last_bar_times[symbol] = latest_time

        # Evaluate strategy.
        sig = self.strategy.evaluate(symbol, bars)
        if sig.signal_type == SignalType.NO_SIGNAL:
            return

        assert sig.side is not None and sig.stop_loss is not None and sig.take_profit is not None

        _emit({
            "severity": "INFO",
            "code": "SIGNAL_GENERATED",
            "symbol": symbol,
            "side": sig.side.value,
            "entry": sig.entry_price,
            "sl": sig.stop_loss,
            "tp": sig.take_profit,
            "atr": sig.atr,
            "reason": sig.reason,
        })
        self.notifier.send(
            "INFO", "SIGNAL_GENERATED",
            f"{symbol} {sig.side.value} | SL={sig.stop_loss:.5f} TP={sig.take_profit:.5f} | {sig.reason}"
        )

        # Find the largest safe volume through the guard.
        try:
            size_result = self.service.maximum_safe_volume(
                symbol, sig.side, sig.stop_loss, sig.take_profit
            )
        except Exception as exc:
            _emit({"severity": "WARNING", "code": "SIZE_CALC_FAILED", "symbol": symbol, "error": str(exc)})
            return

        safe_volume = size_result.get("maximum_safe_volume", 0.0)
        if safe_volume <= 0:
            _emit({
                "severity": "INFO",
                "code": "SIGNAL_BLOCKED_BY_GUARD",
                "symbol": symbol,
                "size_result": size_result,
            })
            self.notifier.send(
                "INFO", "SIGNAL_BLOCKED_BY_GUARD",
                f"{symbol} {sig.side.value}: guard returned 0 lots — "
                f"{size_result.get('decision', {}).get('code', 'unknown')}"
            )
            return

        # Submit through the guard.
        try:
            submit_result = self.service.submit(
                symbol, sig.side, safe_volume,
                sig.stop_loss, sig.take_profit,
                live=live,
            )
        except Exception as exc:
            _emit({"severity": "ERROR", "code": "SUBMIT_FAILED", "symbol": symbol, "error": str(exc)})
            self.notifier.send("ERROR", "SUBMIT_FAILED", f"{symbol}: {exc}")
            return

        _emit({
            "severity": "INFO",
            "code": "ORDER_SUBMITTED",
            "symbol": symbol,
            "volume": safe_volume,
            "live": live,
            "result": submit_result,
        })

    def _manage_positions(self) -> None:
        """Apply trailing stop / breakeven to open positions."""
        if not self.strategy_config.trailing_stop:
            return

        try:
            snapshot = self.broker.snapshot()
        except Exception:
            return

        for position in snapshot.positions:
            # Only manage positions opened by this guard (check magic number).
            # Note: MT5 Position objects don't always carry magic; manage all
            # positions on this account as a safety measure.
            try:
                bars = self.broker.fetch_rates(
                    position.symbol, self.strategy_config.timeframe,
                    self.strategy.required_bars,
                )
                if not bars:
                    continue
                # Compute current ATR for trail distance.
                from .strategy import calculate_atr
                highs = [b["high"] for b in bars]
                lows = [b["low"] for b in bars]
                closes = [b["close"] for b in bars]
                atr_values = calculate_atr(highs, lows, closes, self.strategy_config.atr_period)
                current_atr = atr_values[-1]
                if current_atr != current_atr:  # NaN check
                    continue

                update = self.position_manager.evaluate_position(position, current_atr)
                if update is not None:
                    result = self.broker.modify_position_sl(
                        update.ticket, update.symbol, update.new_sl,
                        position.take_profit,
                    )
                    _emit({
                        "severity": "INFO",
                        "code": "POSITION_SL_UPDATED",
                        "ticket": update.ticket,
                        "symbol": update.symbol,
                        "old_sl": update.old_sl,
                        "new_sl": update.new_sl,
                        "reason": update.reason,
                        "broker_result": result,
                    })
            except Exception as exc:
                _emit({
                    "severity": "WARNING",
                    "code": "POSITION_MANAGE_ERROR",
                    "ticket": position.ticket,
                    "error": str(exc),
                })
