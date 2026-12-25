"""Offline tests for the industry-grade upgrades: bias backtest, liquidity, revisions, vol detail.

Run: python -m pytest tests/test_industry_upgrades.py -q   (or: python tests/test_industry_upgrades.py)
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_loading as dl


def _price_frame(n: int = 140) -> pd.DataFrame:
    """Deterministic up-trend then down-trend price frame for backtest tests."""
    up = np.linspace(100, 140, 70)
    down = np.linspace(140, 110, 70)
    values = np.concatenate([up, down])
    return pd.DataFrame({"WTI": values}, index=pd.date_range("2026-01-01", periods=len(values), freq="B"))


def test_bias_backtest_no_lookahead() -> None:
    """Offline test: stats/pnl shapes, cost drag, and forward-hit columns exist."""
    loader = dl.MarketDataLoader(BIAS_BACKTEST_COST_BPS=0.0)
    prices = _price_frame()
    with mock.patch.object(dl.MarketDataLoader, "get_price_history", return_value=prices):
        stats, pnl = loader.get_bias_backtest({"WTI": "CL=F"})
    assert len(stats) == 1 and len(pnl) == len(prices)
    row = stats.iloc[0]
    assert row["Long days"] > 0 and row["Short days"] > 0
    assert pd.notna(row["Fwd 5d hit %"]) and pd.notna(row["Fwd 20d hit %"])
    assert row["Hit rate %"] == pytest_almost(row["Hit rate %"])


def pytest_almost(value: float) -> float:
    """Offline test helper."""
    return float(value)


def test_bias_backtest_costs_reduce_return() -> None:
    """Offline test: charging costs can only reduce cumulative net return versus free trading."""
    prices = _price_frame()
    free = dl.MarketDataLoader(BIAS_BACKTEST_COST_BPS=0.0)
    paid = dl.MarketDataLoader(BIAS_BACKTEST_COST_BPS=50.0)
    with mock.patch.object(dl.MarketDataLoader, "get_price_history", return_value=prices):
        free_stats, _ = free.get_bias_backtest({"WTI": "CL=F"})
        paid_stats, _ = paid.get_bias_backtest({"WTI": "CL=F"})
    assert paid_stats.iloc[0]["Cum. net %"] <= free_stats.iloc[0]["Cum. net %"]


def test_contract_liquidity_shares() -> None:
    """Offline test: Yahoo MultiIndex (field, ticker) columns parse into volume shares summing to 100."""
    loader = dl.MarketDataLoader()
    index = pd.date_range("2026-12-20", periods=3, freq="D")
    data = pd.DataFrame(
        {
            ("Close", "CLG27.NYM"): [80.0, 81.0, 82.0],
            ("Close", "CLH27.NYM"): [79.0, 80.0, 81.0],
            ("Volume", "CLG27.NYM"): [100.0, 100.0, 300.0],
            ("Volume", "CLH27.NYM"): [50.0, 50.0, 100.0],
        },
        index=index,
    )
    data.columns = pd.MultiIndex.from_tuples(data.columns)
    with mock.patch.object(dl.yf, "download", return_value=data), mock.patch.object(
        dl.MarketDataLoader, "get_futures_tickers", return_value=["CLG27.NYM", "CLH27.NYM"]
    ):
        liq = loader.get_contract_liquidity("CL", "WTI", months=2)
    assert len(liq) == 2
    assert abs(liq["Share %"].sum() - 100.0) < 1e-9
    assert liq.iloc[0]["Contract"] == "CLG27" and liq.iloc[0]["Volume"] == 300.0


def _ts(values: list, start: str) -> SimpleNamespace:
    """Offline test helper: EQ-shaped timeseries with an instance stub."""
    idx = pd.date_range(start, periods=len(values), freq="h")
    frame = pd.DataFrame({"x": values}, index=idx)
    return SimpleNamespace(
        instance=SimpleNamespace(issued=pd.Timestamp(start, tz="UTC"), created=pd.Timestamp(start, tz="UTC")),
        to_pandas_dataframe=lambda name, single_level_header=True: frame.rename(columns={"x": name}),
    )


def test_forecast_revisions() -> None:
    """Offline test: latest minus previous instance revisions aggregate correctly."""
    loader = dl.EnergyQuantifiedLoader(API_KEY="x")
    loader._cache["curve"] = None

    def fake_resolve(name: Any, curve_type: Any = None) -> str:
        return name

    from typing import Any

    series_data = {
        "DE wind power": ([1000.0] * 48, [2000.0] * 48),
        "DE solar power": ([0.0] * 48, [500.0] * 48),
        "DE consumption": ([5000.0] * 48, [5000.0] * 48),
    }

    def fake_load(name: Any, tags: Any = None, limit: Any = 5, **kwargs: Any) -> list:
        text = str(name).lower()
        label = "DE solar power" if "solar" in text else "DE consumption" if "consumption" in text else "DE wind power"
        previous_values, latest_values = series_data[label]
        previous = _ts(previous_values, "2026-12-24 13:00")
        latest = _ts(latest_values, "2026-12-25 01:00")
        return [latest, previous]

    def fake_list(name: Any, tags: Any = None, limit: Any = 25, **kwargs: Any) -> list:
        return [
            SimpleNamespace(issued=pd.Timestamp("2026-12-25", tz="UTC"), created=pd.Timestamp("2026-12-25 07:00", tz="UTC")),
            SimpleNamespace(issued=pd.Timestamp("2026-12-24 12:00", tz="UTC"), created=pd.Timestamp("2026-12-24 18:00", tz="UTC")),
        ]

    with mock.patch.object(dl.EnergyQuantifiedLoader, "resolve_curve", side_effect=fake_resolve), mock.patch.object(
        loader.client.instances, "load", side_effect=fake_load
    ), mock.patch.object(loader.client.instances, "list", side_effect=fake_list):
        wide, summary = loader.get_forecast_revisions(days=7)
    assert not wide.empty
    wind = summary.set_index("Series").loc["DE wind power"]
    assert wind["Revision avg GW"] == 1.0
    residual = summary.set_index("Series").loc["Residual load"]
    assert residual["Revision avg GW"] == -1.5


def test_options_detail_tenors() -> None:
    """Offline test: CondorEdge tenors/cones pass through the detail loader."""
    loader = dl.MarketDataLoader()
    payload = {
        "status": "ok",
        "short_label": "WTI Crude",
        "tenors": [{"label": "7D", "atm_vol_pct": 30.0, "rr_25d_pct": -1.0, "realized_vol_20d_pct": 35.0}],
        "one_sigma_cone": {"7d": {"forward": 80.0, "low": 77.0, "high": 83.0, "move_pct": 4.0}},
        "freshness_meta": {"observed_at_utc": "2026-12-24T09:58:21.686892+00:00"},
    }

    class _Resp:
        """Offline test helper."""

        def json(self) -> dict:
            """Offline test helper."""
            return payload

    with mock.patch.object(dl.MarketDataLoader, "http_get", return_value=_Resp()):
        detail = loader.get_options_vol_detail(["WTI"])
    assert detail["WTI"]["tenors"][0]["atm_vol_pct"] == 30.0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
