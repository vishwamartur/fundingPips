from __future__ import annotations

from datetime import datetime, timezone

import pytest

from fundingpips_guard.state import StateStore, platform_day


def test_platform_day_converts_to_utc_plus_three() -> None:
    moment = datetime(2026, 6, 20, 21, 30, tzinfo=timezone.utc)
    assert platform_day(moment, "Etc/GMT-3") == "2026-06-21"


def test_daily_baseline_is_immutable_without_explicit_replace(tmp_path) -> None:
    store = StateStore(tmp_path / "guard.sqlite3")
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    baseline = store.record_baseline("2026-06-20", 5000, 5010, now)
    assert baseline.baseline == 5010
    with pytest.raises(ValueError, match="already exists"):
        store.record_baseline("2026-06-20", 5000, 5000, now)
    replaced = store.record_baseline("2026-06-20", 5000, 5000, now, replace=True)
    assert replaced.baseline == 5000


def test_admitted_order_count_is_scoped_to_platform_day(tmp_path) -> None:
    store = StateStore(tmp_path / "guard.sqlite3")
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    store.record_admitted_order("2026-06-20", now, "EURUSD", 0.04, "123")
    assert store.count_admitted_orders("2026-06-20") == 1
    assert store.count_admitted_orders("2026-06-21") == 0
