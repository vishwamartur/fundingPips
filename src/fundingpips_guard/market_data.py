"""Fetch OHLCV bars from the MT5 terminal and return structured data."""
from __future__ import annotations

from typing import Any


# MT5 timeframe string → constant mapping.  The constants are attributes on the
# MetaTrader5 module, so we resolve them at runtime via the adapter.
_TIMEFRAME_MAP: dict[str, str] = {
    "M1": "TIMEFRAME_M1",
    "M5": "TIMEFRAME_M5",
    "M15": "TIMEFRAME_M15",
    "M30": "TIMEFRAME_M30",
    "H1": "TIMEFRAME_H1",
    "H4": "TIMEFRAME_H4",
    "D1": "TIMEFRAME_D1",
    "W1": "TIMEFRAME_W1",
    "MN1": "TIMEFRAME_MN1",
}


def timeframe_to_mt5(mt5_module: Any, tf_string: str) -> int:
    """Map a human-readable timeframe string to the MT5 constant."""
    attr_name = _TIMEFRAME_MAP.get(tf_string.upper())
    if attr_name is None:
        raise ValueError(
            f"Unknown timeframe '{tf_string}'. "
            f"Supported: {', '.join(sorted(_TIMEFRAME_MAP))}"
        )
    return int(getattr(mt5_module, attr_name))


def fetch_ohlcv(
    mt5_module: Any, symbol: str, timeframe_const: int, count: int
) -> list[dict[str, float]]:
    """Return *count* most-recent completed bars as a list of dicts.

    Each dict has keys: ``time``, ``open``, ``high``, ``low``, ``close``,
    ``tick_volume``.  Bars are ordered oldest-first.
    """
    rates = mt5_module.copy_rates_from_pos(symbol, timeframe_const, 0, count)
    if rates is None or len(rates) == 0:
        raise RuntimeError(
            f"copy_rates_from_pos returned no data for {symbol} "
            f"(tf={timeframe_const}, count={count}): {mt5_module.last_error()}"
        )
    result: list[dict[str, float]] = []
    for rate in rates:
        result.append(
            {
                "time": float(rate[0]),    # epoch seconds
                "open": float(rate[1]),
                "high": float(rate[2]),
                "low": float(rate[3]),
                "close": float(rate[4]),
                "tick_volume": float(rate[5]),
            }
        )
    return result
