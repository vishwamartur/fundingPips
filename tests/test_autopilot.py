from __future__ import annotations

import pytest
from unittest.mock import Mock, patch
from fundingpips_guard.autopilot import Autopilot
from fundingpips_guard.config import ChallengeConfig, AccountConfig, InternalConfig, ExecutionConfig, MT5Config, NotificationConfig, StrategyConfig

@pytest.fixture
def dummy_config():
    return ChallengeConfig(
        account=AccountConfig(5000, "USD", "phase_1", 0.06, 0.06, 0.03, "Etc/GMT-3"),
        internal=InternalConfig(0.005, 0.0025, 0.03, 0.015, 0.010, 1.2, 0.0025, 2.5, 2, 2, True),
        execution=ExecutionConfig(False, ("EURUSD",), 451001, 10, 20.0),
        mt5=MT5Config("", "L", "P", "S"),
        notifications=NotificationConfig(False, "T", "C"),
        strategy=StrategyConfig(
            enabled=True, fast_ema=21, slow_ema=55, rsi_period=14, rsi_overbought=70, rsi_oversold=30,
            atr_period=14, atr_sl_multiplier=1.5, atr_tp_multiplier=3.75, timeframe="H1",
            scan_interval_seconds=60, session_start_utc=0, session_end_utc=24,
            trailing_stop=True, breakeven_at_r=1.0, trail_atr_factor=1.0
        )
    )

def test_autopilot_init(dummy_config):
    mock_service = Mock()
    mock_broker = Mock()
    mock_state = Mock()
    bot = Autopilot(dummy_config, mock_service, mock_broker, mock_state)
    assert bot is not None
    assert bot.strategy_config.enabled is True
