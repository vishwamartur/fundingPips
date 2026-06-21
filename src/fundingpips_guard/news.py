"""Economic calendar fetcher and news filter.

Fetches the Forex Factory weekly JSON feed and blocks trades around high-impact events
for configured currencies.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

from .config import NewsConfig


@dataclass(frozen=True)
class Event:
    title: str
    country: str
    date: datetime
    impact: str


class NewsFilter:
    def __init__(self, config: NewsConfig) -> None:
        self.config = config
        self._events: list[Event] = []
        self._last_fetched: datetime | None = None
        self._cache_duration = timedelta(hours=1)
        self._url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

    def fetch_events(self) -> None:
        """Fetch and parse the weekly calendar from Forex Factory."""
        now = datetime.now(timezone.utc)
        if self._last_fetched and (now - self._last_fetched) < self._cache_duration:
            return  # Use cached events

        request = Request(self._url, headers={"User-Agent": "fundingpips-guard/1.0"})
        try:
            with urlopen(request, timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            # If we fail to fetch, we just use the stale cache or an empty list.
            # We log via the caller (Autopilot) catching exceptions or checking state.
            print(json.dumps({"severity": "WARNING", "code": "NEWS_FETCH_FAILED", "error": str(exc)}), flush=True)
            return

        events = []
        for item in data:
            try:
                # Dates from FF are ISO8601 with offset, e.g. "2026-06-23T21:30:00-04:00"
                event_date = datetime.fromisoformat(item["date"]).astimezone(timezone.utc)
                events.append(
                    Event(
                        title=item["title"],
                        country=item["country"].upper(),
                        date=event_date,
                        impact=item["impact"],
                    )
                )
            except Exception:
                continue

        self._events = sorted(events, key=lambda e: e.date)
        self._last_fetched = now

    def is_trading_restricted(self, symbol: str) -> tuple[bool, str]:
        """Check if trading for *symbol* is currently blocked due to news.
        
        Returns (is_restricted, reason).
        """
        if not self.config.enabled:
            return False, ""
        
        self.fetch_events()

        now = datetime.now(timezone.utc)
        symbol_upper = symbol.upper()

        for event in self._events:
            # Check if this event's impact is in our configured list (e.g. "High")
            if event.impact not in self.config.impact_levels:
                continue
            
            # Check if this event's country/currency is configured to be monitored
            if event.country not in self.config.currencies:
                continue
            
            # Check if the symbol contains the affected currency. 
            # e.g., EURUSD contains both EUR and USD.
            if event.country not in symbol_upper:
                continue

            # Calculate the restricted window
            block_start = event.date - timedelta(minutes=self.config.block_before_minutes)
            block_end = event.date + timedelta(minutes=self.config.block_after_minutes)

            if block_start <= now <= block_end:
                return True, f"Restricted: {event.impact} impact {event.country} news ('{event.title}') at {event.date.strftime('%H:%M UTC')}"

        return False, ""
