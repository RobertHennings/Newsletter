"""Offline tests for the exchange-hours section: sessions come from the free calendar
libraries (exchange_calendars / pandas_market_calendars) or config fallbacks, no network needed.

Run: python -m pytest tests/test_exchange_hours.py -q   (or: python tests/test_exchange_hours.py)
The fixed dates pin the daylight-saving behaviour: 23 Dec 2026 (winter, aligned clocks),
Mon 26 Oct 2026 (Europe back on standard time, US still on daylight saving),
Sun 22 Nov 2026 (Globex Sunday re-open spilling into Monday), Thu 24 Dec 2026
(library early closes / holidays) and Sat 26 Dec 2026 (config fallbacks still show
their regular schedules on a library holiday).
"""

import sys
from pathlib import Path
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import Newsletter as N


def _summary(day: str, generation: str) -> pd.DataFrame:
    """Status table for a fixed report day and generation time (Berlin)."""
    _, summary = N._exchange_sessions(pd.Timestamp(day), pd.Timestamp(generation), "Europe/Berlin")
    return summary.set_index("Market")


def test_regular_winter_day() -> None:
    """Offline test: aligned winter clocks — Xetra 09:00–17:30, NYSE core 15:30–22:00 Berlin."""
    summary = _summary("2026-12-23", "2026-12-23 10:00")
    xetra = summary.loc["Xetra / Euronext / SIX"]
    assert (xetra["Open"], xetra["Close"], xetra["Status"]) == ("09:00", "17:30", "Open")
    nyse = summary.loc["NYSE / Nasdaq (core)"]
    assert (nyse["Open"], nyse["Close"], nyse["Status"]) == ("15:30", "22:00", "Closed")
    assert nyse["Next"] == "opens 15:30"
    globex = summary.loc["CME Globex (WTI, Henry Hub)"]
    assert globex["Status"] == "Open" and globex["Open"] == "00:00" and globex["Close"] == "23:00"  # 17:00 ET in Berlin
    china = summary.loc["China futures (day)"]
    assert china["Open"] == "02:30" and china["Close"] == "08:00"  # XSHG 09:30–15:00 Beijing in winter Berlin time
    night = summary.loc["China futures (night)"]
    assert night["Close"] == "19:30" and "opens 14:00" in night["Next"]  # SHFE 21:00–02:30 Beijing (gold/silver/crude night)
    assert summary.loc["EPEX intraday (continuous)", "Status"] == "Open"


def test_dst_mismatch_week() -> None:
    """Offline test: Europe off DST, US still on EDT — every US session shifts one hour earlier."""
    summary = _summary("2026-10-26", "2026-10-26 10:00")
    nyse = summary.loc["NYSE / Nasdaq (core)"]
    assert (nyse["Open"], nyse["Close"]) == ("14:30", "21:00")
    globex = summary.loc["CME Globex (WTI, Henry Hub)"]
    assert globex["Status"] == "Open" and globex["Open"] == "23:00" and globex["Close"] == "22:00"  # library session has no daily break
    brent = summary.loc["ICE Brent"]
    assert (brent["Open"], brent["Close"]) == ("02:00", "00:00")  # London off DST: 01:00–23:00 -> 02:00–00:00


def test_sunday_reopen_spills_into_monday() -> None:
    """Offline test: Monday 00:00 Berlin is inside the Sunday-evening Globex/ICE re-open."""
    sessions, summary = N._exchange_sessions(
        pd.Timestamp("2026-12-21"), pd.Timestamp("2026-12-21 00:30"), "Europe/Berlin"
    )
    summary = summary.set_index("Market")
    globex = summary.loc["CME Globex (WTI, Henry Hub)"]
    assert globex["Status"] == "Open" and globex["Open"] == "00:00"
    assert summary.loc["ICE Brent", "Status"] == "Open"
    names = set(sessions["Market"])
    assert {"CME Globex (WTI, Henry Hub)", "ICE Brent", "China futures (day)"} <= names


def test_library_holidays_and_early_closes() -> None:
    """Offline test: Christmas Eve — library markets close early or stay shut, config rows ignore holidays."""
    sessions, summary = N._exchange_sessions(
        pd.Timestamp("2026-12-24"), pd.Timestamp("2026-12-24 10:00"), "Europe/Berlin"
    )
    summary = summary.set_index("Market")
    assert summary.loc["Xetra / Euronext / SIX", "Status"] == "Closed"  # XETR holiday
    nyse = summary.loc["NYSE / Nasdaq (core)"]
    assert nyse["Status"] == "Closed" and nyse["Close"] == "19:00"  # early close 13:00 ET
    names = set(sessions["Market"])
    assert "Xetra / Euronext / SIX" not in names  # no strip bar on a library holiday


def test_config_fallback_ignores_holidays() -> None:
    """Offline test: on a Saturday the config-only Brent row is empty (weekday schedule), EPEX 24/7 stays open."""
    summary = _summary("2026-12-26", "2026-12-26 10:00")
    brent = summary.loc["ICE Brent"]
    assert brent["Status"] == "Closed" and brent["Open"] == "—"
    assert summary.loc["EPEX intraday (continuous)", "Status"] == "Open"
    assert summary.loc["Xetra / Euronext / SIX", "Status"] == "Closed"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
