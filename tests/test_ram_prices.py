"""Offline tests for RamPriceLoader: the GeniusTechLab history feed is mocked, so no network is needed.

Run: python -m pytest tests/test_ram_prices.py -q   (or: python tests/test_ram_prices.py)
The sample records follow the documented feed format (page_date + series prices).
"""

from typing import Any
import sys
from pathlib import Path
from unittest import mock
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_loading as dl


class _Resp:
    """Minimal requests.Response stand-in."""

    def __init__(self, payload: Any = None) -> None:
        """Offline test helper."""
        self._payload = payload

    def json(self) -> Any:
        """Offline test helper."""
        return self._payload


def _history_records() -> list:
    """Forty daily records with linear prices, one duplicate date and one fetched-only record."""
    days = pd.date_range("2026-09-01", periods=40)
    records = []
    for i, day in enumerate(days):
        record = {
            "fetched": day.strftime("%Y-%m-%d"),
            "page_date": day.strftime("%Y-%m-%d"),
            "source": "MemoryIndex",
            "series": {
                "RTL-32G": {"price": 400.0 + i, "desc": "Retail DDR5 32GB Kit"},
                "DDR5-16G": {"price": 50.0 + 0.5 * i, "desc": "DDR5 16Gb (2Gx8) 4800/5600"},
                "DDR4-16G": {"price": 90.0 - i, "desc": "DDR4 16Gb (2Gx8) 3200"},
            },
        }
        if i == 5:
            del record["page_date"]  # loader must fall back to the fetched date
        if i == 10:
            del record["series"]["DDR4-16G"]  # missing series on one day is a gap, not an error
        records.append(record)
    records.append(
        {
            "fetched": "2026-09-20",
            "page_date": "2026-09-01",
            "series": {"RTL-32G": {"price": 999.0}, "DDR5-16G": {"price": 50.0}},
        }
    )
    records.append({"fetched": "not-a-date", "series": "broken"})
    return records


def test_ram_prices() -> None:
    """Offline test with mocked feed responses."""
    loader = dl.RamPriceLoader()
    with mock.patch.object(dl.BaseLoader, "http_get", return_value=_Resp(_history_records())):
        prices = loader.get_ram_prices()
        assert prices.index.is_monotonic_increasing and len(prices) == 40
        assert set(prices.columns) == {
            "Retail DDR5 32GB kit (2x16GB)",
            "DDR5 16Gb spot chip",
            "DDR4 16Gb spot chip",
        }
        assert prices["Retail DDR5 32GB kit (2x16GB)"].iloc[0] == 999.0  # duplicate date: last record wins
        assert prices["Retail DDR5 32GB kit (2x16GB)"].iloc[-1] == 439.0
        assert np.isnan(prices["DDR4 16Gb spot chip"].loc["2026-09-11"])
        summary = loader.get_ram_price_summary(prices).set_index("Series")
        kit = summary.loc["Retail DDR5 32GB kit (2x16GB)"]
        assert kit["Latest (USD)"] == 439.0 and str(kit["As of"].date()) == "2026-10-10"
        assert abs(kit["7-day %"] - (439.0 / 432.0 - 1) * 100) < 1e-9
        assert abs(kit["30-day %"] - (439.0 / 409.0 - 1) * 100) < 1e-9
        assert abs(summary.loc["DDR5 16Gb spot chip", "30-day %"] - (69.5 / 54.5 - 1) * 100) < 1e-9
        index = loader.get_ram_price_index(prices)
        assert {"Date", "Series", "Index"} == set(index.columns)
        spot_index = index[index["Series"] == "DDR5 16Gb spot chip"].sort_values("Date")
        assert spot_index["Index"].iloc[0] == 100.0
        assert abs(spot_index["Index"].iloc[-1] - 69.5 / 50.0 * 100) < 1e-9


def test_ram_prices_empty_feed() -> None:
    """Offline test: an empty feed must raise instead of returning an empty frame."""
    loader = dl.RamPriceLoader()
    with mock.patch.object(dl.BaseLoader, "http_get", return_value=_Resp([])):
        try:
            loader.get_ram_prices()
        except RuntimeError as exc:
            assert "no history records" in str(exc)
        else:
            raise AssertionError("empty feed must raise RuntimeError")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
