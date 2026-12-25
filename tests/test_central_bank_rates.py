"""Offline tests for MacroDataLoader.get_central_bank_rates: BIS is primary, FRED is the fallback.

Run: python -m pytest tests/test_central_bank_rates.py -q   (or: python tests/test_central_bank_rates.py)
"""

import sys
from pathlib import Path
from typing import Any
from unittest import mock
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_loading as dl


def _bis_frame() -> pd.DataFrame:
    """BIS-shaped CSV frame: XM steady at 2.0, US cut from 4.50 to 4.25 on 2026-12-10."""
    rows = []
    for day in pd.date_range("2026-11-27", "2026-12-10", freq="D"):
        rows.append({"REF_AREA": "XM", "TIME_PERIOD": day.strftime("%Y-%m-%d"), "OBS_VALUE": 2.0})
    for day in pd.date_range("2026-11-27", "2026-12-09", freq="D"):
        rows.append({"REF_AREA": "US", "TIME_PERIOD": day.strftime("%Y-%m-%d"), "OBS_VALUE": 4.50})
    for day in pd.date_range("2026-12-10", "2026-12-23", freq="D"):
        rows.append({"REF_AREA": "US", "TIME_PERIOD": day.strftime("%Y-%m-%d"), "OBS_VALUE": 4.25})
    return pd.DataFrame(rows)


def test_bis_primary() -> None:
    """Offline test: BIS CSV parses into current/previous/change columns."""
    loader = dl.MacroDataLoader()
    areas = {"Euro area (ECB)": "XM", "United States (Fed)": "US"}
    with mock.patch.object(dl.MacroDataLoader, "read_csv_url", return_value=_bis_frame()):
        rates = loader.get_central_bank_rates(areas, days=900).set_index("Central bank")
    assert rates.loc["United States (Fed)", "Rate %"] == 4.25
    assert rates.loc["United States (Fed)", "Previous %"] == 4.50
    assert rates.loc["United States (Fed)", "Change (bp)"] == -25.0
    assert rates.loc["United States (Fed)", "Last change"] == "10.12.2026"
    assert np.isnan(rates.loc["Euro area (ECB)", "Previous %"])


def _fred_series(series_id: str, start: str = None) -> pd.Series:
    """Offline test helper: deterministic FRED-shaped series."""
    if series_id == "DFEDTARU":
        values = [4.75] * 10 + [4.50] * 10
    elif series_id == "DFEDTARL":
        values = [4.50] * 10 + [4.25] * 10
    elif series_id == "ECBDFR":
        values = [2.50] * 10 + [2.75] * 10
    else:
        values = [3.90, 3.95, 3.94]
    index = pd.date_range("2026-12-04", periods=len(values), freq="D")
    return pd.Series(values, index=index, name=series_id)


def test_fred_fallback() -> None:
    """Offline test: BIS failure falls back to FRED (target midpoint for the US, ECBDFR for EUR)."""
    loader = dl.MacroDataLoader()

    def _boom(*args: Any, **kwargs: Any) -> pd.DataFrame:
        """Offline test helper."""
        raise RuntimeError("503")

    with mock.patch.object(dl.MacroDataLoader, "read_csv_url", side_effect=_boom), mock.patch.object(
        dl.MacroDataLoader, "get_fred_series", side_effect=_fred_series
    ):
        rates = loader.get_central_bank_rates(
            {"Euro area (ECB)": "XM", "United States (Fed)": "US"}, days=900
        ).set_index("Central bank")
    assert rates.loc["United States (Fed)", "Rate %"] == 4.375  # midpoint of 4.50/4.25
    assert rates.loc["United States (Fed)", "Previous %"] == 4.625
    assert rates.loc["Euro area (ECB)", "Rate %"] == 2.75
    assert rates.loc["Euro area (ECB)", "Change (bp)"] == 25.0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
