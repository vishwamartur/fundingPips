from __future__ import annotations

import argparse
from dataclasses import asdict, is_dataclass
import json
from pathlib import Path
import time
from typing import Any

from .config import load_config
from .models import Side
from .mt5_adapter import MT5ConnectionError, MetaTrader5Adapter
from .notify import Notifier
from .service import GuardService
from .state import StateStore


def _json_default(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"Cannot serialize {type(value)!r}")


def _emit(value: Any) -> None:
    print(json.dumps(value, default=_json_default, indent=2, sort_keys=True))


def _side(value: str) -> Side:
    try:
        return Side(value.upper())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("side must be BUY or SELL") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fail-closed MT5 challenge execution guard")
    parser.add_argument("--config", default="config/challenge.toml", help="Path to challenge TOML")
    parser.add_argument("--state", default="data/guard.sqlite3", help="Path to local guard state database")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Validate MT5 connectivity and print account status")
    commands.add_parser("status", help="Show guard health and phase progress")

    opening = commands.add_parser("record-opening", help="Record the verified 00:00 UTC+3 dashboard opening values")
    opening.add_argument("--opening-balance", type=float, required=True)
    opening.add_argument("--opening-equity", type=float, required=True)
    opening.add_argument("--replace", action="store_true", help="Overwrite today's value only after dashboard verification")

    for name, help_text in (("preflight", "Check an order without sending it"), ("trade", "Preflight and optionally send an order"), ("size", "Find the largest preflight-approved volume")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--symbol", required=True)
        command.add_argument("--side", type=_side, required=True)
        command.add_argument("--sl", type=float, required=True, help="Absolute stop-loss price")
        command.add_argument("--tp", type=float, required=True, help="Absolute take-profit price")
        if name != "size":
            command.add_argument("--volume", type=float, required=True)
        if name == "trade":
            command.add_argument("--live", action="store_true", help="Actually send; requires execution.enabled=true too")

    monitor = commands.add_parser("monitor", help="Watch limits and optionally flatten in an emergency")
    monitor.add_argument("--once", action="store_true", help="Run one check instead of looping")
    monitor.add_argument("--interval", type=float, default=5.0, help="Polling interval in seconds")
    monitor.add_argument("--live", action="store_true", help="Permit emergency flattening (never opens a trade)")

    autopilot = commands.add_parser("autopilot", help="Run the autonomous trading loop")
    autopilot.add_argument("--live", action="store_true", help="Actually send trades; requires execution.enabled=true")
    autopilot.add_argument("--interval", type=float, default=None, help="Scan interval in seconds (overrides config)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config(args.config)
    broker = MetaTrader5Adapter(config)
    state = StateStore(Path(args.state))
    service = GuardService(config, state, broker, Notifier(config.notifications))
    try:
        broker.connect()
        if args.command == "doctor":
            _emit(service.status())
        elif args.command == "status":
            _emit(service.status())
        elif args.command == "record-opening":
            _emit(service.record_opening_baseline(args.opening_balance, args.opening_equity, replace=args.replace))
        elif args.command == "preflight":
            decision, intent = service.preflight(args.symbol, args.side, args.volume, args.sl, args.tp)
            _emit({"intent": intent, "decision": decision})
        elif args.command == "trade":
            _emit(service.submit(args.symbol, args.side, args.volume, args.sl, args.tp, live=args.live))
        elif args.command == "size":
            _emit(service.maximum_safe_volume(args.symbol, args.side, args.sl, args.tp))
        elif args.command == "monitor":
            while True:
                _emit(service.monitor_once(live=args.live))
                if args.once:
                    break
                time.sleep(max(args.interval, 0.25))
        elif args.command == "autopilot":
            from .autopilot import Autopilot
            bot = Autopilot(config, service, broker, state, Notifier(config.notifications))
            bot.run(live=args.live, interval=args.interval)
        return 0
    except (ValueError, MT5ConnectionError) as exc:
        _emit({"error": str(exc)})
        return 2
    finally:
        broker.shutdown()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
