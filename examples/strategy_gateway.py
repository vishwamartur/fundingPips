"""Minimal integration shape for an existing signal engine.

Replace `get_validated_signal` with your own *already backtested* strategy. This
file does not contain an entry model and never enables live trading by itself.
"""
from __future__ import annotations

from pathlib import Path

from fundingpips_guard.config import load_config
from fundingpips_guard.models import Side
from fundingpips_guard.mt5_adapter import MetaTrader5Adapter
from fundingpips_guard.service import GuardService
from fundingpips_guard.state import StateStore


def route_signal(symbol: str, side: Side, volume: float, stop_loss: float, take_profit: float) -> dict:
    config = load_config(Path("config/live.toml"))
    broker = MetaTrader5Adapter(config)
    service = GuardService(config, StateStore("data/guard.sqlite3"), broker)
    try:
        broker.connect()
        # `live=False` is intentional. Promote this only after demo validation,
        # and only with execution.enabled=true in the live TOML.
        return service.submit(symbol, side, volume, stop_loss, take_profit, live=False)
    finally:
        broker.shutdown()
