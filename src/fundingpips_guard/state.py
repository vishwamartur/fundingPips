from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from .models import DailyBaseline


def platform_day(moment: datetime, timezone_name: str) -> str:
    if moment.tzinfo is None:
        raise ValueError("All timestamps must be timezone-aware")
    return moment.astimezone(ZoneInfo(timezone_name)).date().isoformat()


class StateStore:
    """Tiny durable ledger for verified daily baselines and guard decisions."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS daily_baselines (
                    trading_day TEXT PRIMARY KEY,
                    opening_balance REAL NOT NULL,
                    opening_equity REAL NOT NULL,
                    baseline REAL NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS order_admissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trading_day TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    volume REAL NOT NULL,
                    order_ticket TEXT
                );
                CREATE INDEX IF NOT EXISTS order_admissions_day_idx
                    ON order_admissions(trading_day);
                CREATE TABLE IF NOT EXISTS guard_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )

    def get_baseline(self, trading_day: str) -> DailyBaseline | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM daily_baselines WHERE trading_day = ?", (trading_day,)
            ).fetchone()
        if row is None:
            return None
        return DailyBaseline(
            trading_day=row["trading_day"],
            opening_balance=row["opening_balance"],
            opening_equity=row["opening_equity"],
            baseline=row["baseline"],
            recorded_at=datetime.fromisoformat(row["recorded_at"]),
        )

    def record_baseline(
        self,
        trading_day: str,
        opening_balance: float,
        opening_equity: float,
        recorded_at: datetime,
        *,
        replace: bool = False,
    ) -> DailyBaseline:
        if opening_balance <= 0 or opening_equity <= 0:
            raise ValueError("Opening balance and equity must be positive")
        baseline = max(opening_balance, opening_equity)
        query = (
            "INSERT OR REPLACE INTO daily_baselines "
            "(trading_day, opening_balance, opening_equity, baseline, recorded_at) VALUES (?, ?, ?, ?, ?)"
            if replace
            else "INSERT INTO daily_baselines "
            "(trading_day, opening_balance, opening_equity, baseline, recorded_at) VALUES (?, ?, ?, ?, ?)"
        )
        try:
            with self._connect() as connection:
                connection.execute(
                    query,
                    (trading_day, opening_balance, opening_equity, baseline, recorded_at.isoformat()),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                f"A baseline already exists for {trading_day}; use --replace only after verifying it against the dashboard."
            ) from exc
        return DailyBaseline(trading_day, opening_balance, opening_equity, baseline, recorded_at)

    def count_admitted_orders(self, trading_day: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM order_admissions WHERE trading_day = ?", (trading_day,)
            ).fetchone()
        return int(row["count"])

    def record_admitted_order(
        self, trading_day: str, created_at: datetime, symbol: str, volume: float, order_ticket: str | None
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO order_admissions (trading_day, created_at, symbol, volume, order_ticket) VALUES (?, ?, ?, ?, ?)",
                (trading_day, created_at.isoformat(), symbol, volume, order_ticket),
            )

    def log_event(self, created_at: datetime, severity: str, code: str, detail: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO guard_events (created_at, severity, code, detail) VALUES (?, ?, ?, ?)",
                (created_at.isoformat(), severity, code, detail),
            )

