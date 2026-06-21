from __future__ import annotations

from datetime import datetime, timezone
import os
from typing import Any

from .config import ChallengeConfig
from .models import AccountSnapshot, OrderIntent, Position, Side, SymbolSpec


class MT5ConnectionError(RuntimeError):
    pass


class MetaTrader5Adapter:
    """Small, explicit wrapper around the official MetaTrader5 Python package."""

    def __init__(self, config: ChallengeConfig) -> None:
        self.config = config
        try:
            import MetaTrader5 as mt5
        except ImportError as exc:  # pragma: no cover - only reached on MT5 hosts
            raise MT5ConnectionError(
                "MetaTrader5 is unavailable. Run the live bridge on the Windows VPS that has the MT5 terminal installed."
            ) from exc
        self.mt5 = mt5

    def connect(self) -> None:
        path = self.config.mt5.terminal_path.strip()
        initialized = self.mt5.initialize(path) if path else self.mt5.initialize()
        if not initialized:
            raise MT5ConnectionError(f"MT5 initialize failed: {self.mt5.last_error()}")

        login_value = os.getenv(self.config.mt5.login_env)
        password = os.getenv(self.config.mt5.password_env)
        server = os.getenv(self.config.mt5.server_env)
        if any((login_value, password, server)):
            if not all((login_value, password, server)):
                raise MT5ConnectionError("Set MT5_LOGIN, MT5_PASSWORD, and MT5_SERVER together, or use an already logged-in terminal.")
            if not self.mt5.login(int(login_value), password=password, server=server):
                raise MT5ConnectionError(f"MT5 login failed: {self.mt5.last_error()}")

        info = self.mt5.account_info()
        if info is None:
            raise MT5ConnectionError(f"No MT5 account info: {self.mt5.last_error()}")
        if str(info.currency).upper() != self.config.account.currency.upper():
            raise MT5ConnectionError(
                f"Account currency is {info.currency}, but config expects {self.config.account.currency}. Refusing to continue."
            )

    def shutdown(self) -> None:
        self.mt5.shutdown()

    def snapshot(self) -> AccountSnapshot:
        info = self.mt5.account_info()
        if info is None:
            raise MT5ConnectionError(f"account_info failed: {self.mt5.last_error()}")
        raw_positions = self.mt5.positions_get()
        if raw_positions is None:
            raise MT5ConnectionError(f"positions_get failed: {self.mt5.last_error()}")
        positions = tuple(self._position_from_mt5(position) for position in raw_positions)
        return AccountSnapshot(
            captured_at=datetime.now(timezone.utc),
            balance=float(info.balance),
            equity=float(info.equity),
            free_margin=float(info.margin_free),
            currency=str(info.currency),
            positions=positions,
        )

    def symbol_spec(self, symbol: str) -> SymbolSpec:
        if not self.mt5.symbol_select(symbol, True):
            raise MT5ConnectionError(f"Could not select {symbol}: {self.mt5.last_error()}")
        info = self.mt5.symbol_info(symbol)
        if info is None:
            raise MT5ConnectionError(f"symbol_info failed for {symbol}: {self.mt5.last_error()}")
        return SymbolSpec(
            symbol=symbol,
            point=float(info.point),
            tick_size=float(info.trade_tick_size),
            tick_value=float(info.trade_tick_value),
            volume_min=float(info.volume_min),
            volume_max=float(info.volume_max),
            volume_step=float(info.volume_step),
            stops_level_points=int(info.trade_stops_level),
        )

    def market_price(self, symbol: str, side: Side) -> float:
        tick = self.mt5.symbol_info_tick(symbol)
        if tick is None:
            raise MT5ConnectionError(f"symbol_info_tick failed for {symbol}: {self.mt5.last_error()}")
        price = float(tick.ask if side == Side.BUY else tick.bid)
        if price <= 0:
            raise MT5ConnectionError(f"{symbol} has no executable {side.value} quote")
        return price

    def estimate_loss(self, side: Side, symbol: str, volume: float, from_price: float, to_price: float) -> float:
        order_type = self._order_type(side)
        result = self.mt5.order_calc_profit(order_type, symbol, volume, from_price, to_price)
        if result is None:
            return -1.0
        return max(0.0, -float(result))

    def fetch_rates(self, symbol: str, timeframe: str, count: int) -> list[dict[str, float]]:
        """Fetch *count* most-recent completed OHLCV bars for *symbol*."""
        from .market_data import fetch_ohlcv, timeframe_to_mt5

        tf_const = timeframe_to_mt5(self.mt5, timeframe)
        if not self.mt5.symbol_select(symbol, True):
            raise MT5ConnectionError(f"Could not select {symbol}: {self.mt5.last_error()}")
        return fetch_ohlcv(self.mt5, symbol, tf_const, count)

    def modify_position_sl(self, ticket: int, symbol: str, new_sl: float, current_tp: float | None) -> dict[str, Any]:
        """Modify the stop-loss (and optionally take-profit) of an open position."""
        tp_value = current_tp if current_tp is not None else 0.0
        request = {
            "action": self.mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": symbol,
            "sl": new_sl,
            "tp": tp_value,
            "magic": self.config.execution.magic,
            "deviation": self.config.execution.deviation_points,
        }
        result = self.mt5.order_send(request)
        if result is None:
            raise MT5ConnectionError(f"SL modify failed for ticket {ticket}: {self.mt5.last_error()}")
        ok = result.retcode in {self.mt5.TRADE_RETCODE_DONE, self.mt5.TRADE_RETCODE_DONE_PARTIAL}
        return {
            "ticket": ticket,
            "ok": ok,
            "retcode": int(result.retcode),
            "comment": str(result.comment),
            "new_sl": new_sl,
        }

    def timeframe_constant(self, tf_string: str) -> int:
        """Resolve a human-readable timeframe string to an MT5 constant."""
        from .market_data import timeframe_to_mt5

        return timeframe_to_mt5(self.mt5, tf_string)

    def send_market_order(self, intent: OrderIntent) -> dict[str, Any]:
        price = self.market_price(intent.symbol, intent.side)
        request = self._request_for_intent(intent, price)
        check = self.mt5.order_check(request)
        if check is None:
            raise MT5ConnectionError(f"order_check failed: {self.mt5.last_error()}")
        result = self.mt5.order_send(request)
        if result is None:
            raise MT5ConnectionError(f"order_send failed: {self.mt5.last_error()}")
        success_codes = {self.mt5.TRADE_RETCODE_DONE, self.mt5.TRADE_RETCODE_DONE_PARTIAL, self.mt5.TRADE_RETCODE_PLACED}
        if result.retcode not in success_codes:
            raise MT5ConnectionError(f"Order rejected ({result.retcode}): {result.comment}")
        return {
            "retcode": int(result.retcode),
            "comment": str(result.comment),
            "order": str(result.order),
            "deal": str(result.deal),
            "requested_price": price,
            "check_comment": str(getattr(check, "comment", "")),
        }

    def close_all_positions(self) -> list[dict[str, Any]]:
        raw_positions = self.mt5.positions_get()
        if raw_positions is None:
            raise MT5ConnectionError(f"positions_get failed while flattening: {self.mt5.last_error()}")
        outcomes: list[dict[str, Any]] = []
        for raw in raw_positions:
            position = self._position_from_mt5(raw)
            close_side = Side.SELL if position.side == Side.BUY else Side.BUY
            request = self._request_for_close(raw, position.symbol, close_side)
            result = self.mt5.order_send(request)
            if result is None:
                outcomes.append({"ticket": position.ticket, "ok": False, "error": str(self.mt5.last_error())})
                continue
            ok = result.retcode in {self.mt5.TRADE_RETCODE_DONE, self.mt5.TRADE_RETCODE_DONE_PARTIAL}
            outcomes.append({"ticket": position.ticket, "ok": ok, "retcode": int(result.retcode), "comment": str(result.comment)})
        return outcomes

    def _position_from_mt5(self, position: Any) -> Position:
        side = Side.BUY if position.type == self.mt5.POSITION_TYPE_BUY else Side.SELL
        raw_stop = float(position.sl)
        raw_target = float(position.tp)
        opened_at = datetime.fromtimestamp(int(position.time), timezone.utc) if getattr(position, "time", 0) else None
        return Position(
            ticket=int(position.ticket),
            symbol=str(position.symbol),
            side=side,
            volume=float(position.volume),
            entry_price=float(position.price_open),
            current_price=float(position.price_current),
            stop_loss=raw_stop if raw_stop > 0 else None,
            take_profit=raw_target if raw_target > 0 else None,
            profit=float(position.profit),
            opened_at=opened_at,
        )

    def _request_for_intent(self, intent: OrderIntent, price: float) -> dict[str, Any]:
        return {
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": intent.symbol,
            "volume": intent.volume,
            "type": self._order_type(intent.side),
            "price": price,
            "sl": intent.stop_loss,
            "tp": intent.take_profit,
            "deviation": self.config.execution.deviation_points,
            "magic": self.config.execution.magic,
            "comment": "fp-guard",
            "type_time": self.mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(intent.symbol),
        }

    def _request_for_close(self, raw_position: Any, symbol: str, close_side: Side) -> dict[str, Any]:
        return {
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(raw_position.volume),
            "type": self._order_type(close_side),
            "position": int(raw_position.ticket),
            "price": self.market_price(symbol, close_side),
            "deviation": self.config.execution.deviation_points,
            "magic": self.config.execution.magic,
            "comment": "fp-guard emergency flatten",
            "type_time": self.mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(symbol),
        }

    def _filling_mode(self, symbol: str) -> int:
        info = self.mt5.symbol_info(symbol)
        if info is None:
            raise MT5ConnectionError(f"symbol_info failed for {symbol}: {self.mt5.last_error()}")
        # SYMBOL_FILLING_* uses a bit mask (FOK=1, IOC=2). ORDER_FILLING_*
        # uses enum values (FOK=0, IOC=1, RETURN=2).
        mode = int(info.filling_mode)
        if mode & 2:
            return self.mt5.ORDER_FILLING_IOC
        if mode & 1:
            return self.mt5.ORDER_FILLING_FOK
        return self.mt5.ORDER_FILLING_RETURN

    def _order_type(self, side: Side) -> int:
        return self.mt5.ORDER_TYPE_BUY if side == Side.BUY else self.mt5.ORDER_TYPE_SELL
