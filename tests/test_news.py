from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock

from fundingpips_guard.config import NewsConfig
from fundingpips_guard.news import NewsFilter, Event


def test_news_filter_restriction():
    config = NewsConfig(
        enabled=True,
        block_before_minutes=60,
        block_after_minutes=60,
        impact_levels=("High",),
        currencies=("USD", "EUR"),
    )
    nf = NewsFilter(config)
    now = datetime.now(timezone.utc)
    
    # Manually populate events
    nf._events = [
        Event(title="US CPI", country="USD", date=now, impact="High"),
        Event(title="EUR PMI", country="EUR", date=now + timedelta(hours=2), impact="Low"),
    ]
    nf._last_fetched = now
    
    # 1. High impact USD event right now should block EURUSD
    restricted, reason = nf.is_trading_restricted("EURUSD")
    assert restricted is True
    assert "US CPI" in reason
    
    # 2. It should not block GBPJPY
    restricted, reason = nf.is_trading_restricted("GBPJPY")
    assert restricted is False
    # 3. Change time to be 90 minutes after the event, should not be blocked
    with patch("fundingpips_guard.news.datetime") as mock_datetime:
        mock_datetime.now.return_value = now + timedelta(minutes=90)
        mock_datetime.timezone = timezone  # pass timezone through
        # Mock fetch_events so it doesn't try to fetch or run its internal datetime logic
        with patch.object(nf, "fetch_events", return_value=None):
            restricted, reason = nf.is_trading_restricted("EURUSD")
            assert restricted is False
