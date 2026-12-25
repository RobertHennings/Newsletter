"""Offline tests for the forecast-update timeline: windows are computed from config, no network needed.

Run: python -m pytest tests/test_forecast_timeline.py -q   (or: python tests/test_forecast_timeline.py)
Fixed cases: Wed 23 Dec 2026 07:30 Berlin (inside the ECMWF 00Z window) and
Mon 26 Oct 2026 (DST mismatch week: US/Europe clocks differ).
"""

import sys
from pathlib import Path
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import Newsletter as N


def _summary(day: str, generation: str) -> tuple:
    """Bars and status table for a fixed report day and generation time (Berlin)."""
    return N._forecast_timeline(pd.Timestamp(day), pd.Timestamp(generation), "Europe/Berlin")


def test_model_windows_winter() -> None:
    """Offline test: ECMWF 00Z window 06:45–08:34 Berlin in winter; GFS 00Z at 04:30–06:12."""
    sessions, summary = _summary("2026-12-23", "2026-12-23 07:30")
    summary = summary.set_index("Source")
    ecmwf = summary.loc["ECMWF IFS"]
    assert ecmwf["Status"] == "Publishing"
    assert ecmwf["Window"] == "06:45–08:34"
    assert "window ends 08:34" in ecmwf["Next"]
    gfs_bars = sessions[(sessions["Market"] == "GFS") & (sessions["Start"].dt.date.astype(str) == "2026-12-23")]
    first = gfs_bars.sort_values("Start").iloc[0]
    assert str(first["Start"]) == "2026-12-23 04:30:00" and str(first["End"]) == "2026-12-23 06:12:00"


def test_fixed_events_weekday_filter() -> None:
    """Offline test: Wednesday shows EIA petroleum + EPEX events but not the Friday fixtures."""
    sessions, _ = _summary("2026-12-23", "2026-12-23 07:30")
    names = set(sessions["Market"])
    assert "EIA petroleum inventories" in names
    assert "EPEX SDAC gate closure" in names
    assert "CFTC Commitments of Traders" not in names
    assert "EIA natural gas storage" not in names


def test_dst_mismatch_week() -> None:
    """Offline test: Europe off DST, US still on EDT — UTC-anchored windows shift by one hour."""
    sessions, summary = _summary("2026-10-26", "2026-10-26 05:00")
    summary = summary.set_index("Source")
    assert "next 06:45" in summary.loc["ECMWF IFS", "Next"]  # 00Z + 5.75h in CET
    gfs_bars = sessions[(sessions["Market"] == "GFS") & (sessions["Start"].dt.date.astype(str) == "2026-10-26")].sort_values("Start")
    assert str(gfs_bars.iloc[0]["Start"]) == "2026-10-26 04:30:00"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
