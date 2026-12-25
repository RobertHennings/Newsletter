"""Offline tests for NewsFeedClient.get_eurex_events: the Eurex RSS feed is mocked.

Run: python -m pytest tests/test_eurex_events.py -q   (or: python tests/test_eurex_events.py)
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import news_rss_feed_client as feeds


def _feed(entries: list) -> SimpleNamespace:
    """Offline test helper: minimal feedparser-shaped response."""
    return SimpleNamespace(
        bozo=False,
        entries=[{"published": p, "title": t} for p, t in entries],
    )


def test_eurex_events_wide_horizon() -> None:
    """Offline test: lower-case titles match and events inside 30 days are kept, distant ones dropped."""
    client = feeds.NewsFeedClient()
    feed = _feed(
        [
            ("Mon, 18 Jan 2027 00:00:00 GMT", "last trading day for ETF options"),
            ("Mon, 15 Feb 2027 00:00:00 GMT", "Last Trading Day for Three-Month EURIBOR Futures"),
            ("Mon, 18 Jan 2027 00:00:00 GMT", "No cash payment in JPY"),
        ]
    )
    start = pd.Timestamp("2026-12-24").tz_localize("Europe/Berlin")
    end = start + pd.Timedelta(days=30)
    with mock.patch.object(feeds.feedparser, "parse", return_value=feed), mock.patch.object(
        client, "http_get", return_value=SimpleNamespace(content=b"", headers={})
    ):
        events = client.get_eurex_events(start, end)
    assert list(events["Instrument"]) == ["Etf options"]
    assert events.iloc[0]["Published"] == "18-01-2027"


def test_eurex_events_week_mode() -> None:
    """Offline test: Week mode keeps every last-trading-day row in the window."""
    client = feeds.NewsFeedClient()
    feed = _feed(
        [
            ("Wed, 30 Dec 2026 00:00:00 GMT", "Last Trading Day for equity options (weekly expiration)"),
            ("Wed, 30 Dec 2026 00:00:00 GMT", "Last trading day for VSTOXX® Derivatives"),
        ]
    )
    start = pd.Timestamp("2026-12-24").tz_localize("Europe/Berlin")
    end = start + pd.Timedelta(days=7)
    with mock.patch.object(feeds.feedparser, "parse", return_value=feed), mock.patch.object(
        client, "http_get", return_value=SimpleNamespace(content=b"", headers={})
    ):
        events = client.get_eurex_events(start, end, mode="Week")
    assert len(events) == 2


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
