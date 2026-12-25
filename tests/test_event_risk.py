"""Offline tests for MacroDataLoader.get_event_risk: the TradingView feed is mocked.

Run: python -m pytest tests/test_event_risk.py -q   (or: python tests/test_event_risk.py)
Fixed horizon: Wed 23 Dec 2026 + 7 days (fixtures only on a regular week,
plus pinned CME last-trading-day expectations).
"""

import sys
from pathlib import Path
from typing import Any
from unittest import mock
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_loading as dl


def _calendar_frame() -> pd.DataFrame:
    """TradingView-shaped frame: one energy row (matched) and one non-energy row (filtered out)."""
    return pd.DataFrame(
        [
            {
                "Date": "25-12-26",
                "Time": "14:30",
                "Title": "Crude Oil Inventories",
                "Country": "US",
                "Imp": "***",
            },
            {
                "Date": "24-12-26",
                "Time": "09:00",
                "Title": "Retail Sales",
                "Country": "US",
                "Imp": "**",
            },
        ]
    )


def test_event_risk_fixtures_and_macro() -> None:
    """Offline test: weekly fixtures inside the horizon, energy macro rows kept, others dropped."""
    loader = dl.MacroDataLoader()
    with mock.patch.object(
        dl.MacroDataLoader, "get_economic_calendar", return_value=_calendar_frame()
    ):
        events = loader.get_event_risk(pd.Timestamp("2026-12-23"))
    labels = set(events["Event"])
    assert "EIA petroleum inventories" in labels  # Wed 23 Dec 16:30 Berlin
    assert "EIA natural gas storage" in labels  # Thu 24 Dec 16:30
    assert "CFTC Commitments of Traders" in labels  # Fri 25 Dec 21:30
    assert "Baker Hughes rig count" in labels  # Fri 25 Dec 19:00
    assert "Crude Oil Inventories" in labels  # energy macro matched
    assert "Retail Sales" not in labels  # non-energy filtered out
    assert events["datetime"].is_monotonic_increasing


def test_event_risk_expiries() -> None:
    """Offline test: CME last-trading-day rules — Jan-2027 WTI on 21 Dec 2026, Feb-2027 on 20 Jan 2027."""
    loader = dl.MacroDataLoader()
    with mock.patch.object(
        dl.MacroDataLoader, "get_economic_calendar", return_value=pd.DataFrame()
    ):
        events = loader.get_event_risk(pd.Timestamp("2026-12-18"), days=40)
    expiries = events[events["Group"] == "Expiry"].sort_values("datetime")
    wti_dates = [str(d.date()) for d in expiries.loc[expiries["Event"] == "WTI last trading day", "datetime"]]
    assert "2026-12-21" in wti_dates
    henry_hub = expiries.loc[expiries["Event"] == "Henry Hub last trading day", "datetime"].iloc[0]
    assert str(henry_hub.date()) == "2026-12-29"  # Jan-2027 NG: 3 business days before 1 Jan, skipping 25 Dec holiday


def test_event_risk_calendar_outage() -> None:
    """Offline test: a failing TradingView feed still yields fixtures and expiries."""
    loader = dl.MacroDataLoader()

    def _boom(*args: Any, **kwargs: Any) -> pd.DataFrame:
        """Offline test helper."""
        raise RuntimeError("calendar down")

    with mock.patch.object(dl.MacroDataLoader, "get_economic_calendar", side_effect=_boom):
        events = loader.get_event_risk(pd.Timestamp("2026-12-23"))
    assert not events.empty and "EIA petroleum inventories" in set(events["Event"])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
