"""Offline tests for MarketDataLoader.get_energy_bias: all inputs are hand-built frames.

Run: python -m pytest tests/test_energy_bias.py -q   (or: python tests/test_energy_bias.py)
"""

import sys
from pathlib import Path
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_loading as dl


def _frames() -> tuple:
    """Hand-built performance, risk, curve, positioning and storage frames with known sub-scores."""
    performance = pd.DataFrame(
        {
            "Price": [80.0, 82.0, 3.0, 40.0, 100.0],
            "30-Day %": [6.0, 2.0, -4.0, -3.0, -1.0],
        },
        index=[
            "WTI Crude (USD/bbl)",
            "Brent Crude (USD/bbl)",
            "Henry Hub Gas (USD/MMBtu)",
            "TTF Gas (EUR/MWh)",
            "Carbon ETC (CO2.L)",
        ],
    )
    risk = pd.DataFrame(
        {
            "Instrument": performance.index,
            "vs 50d MA %": [3.0, 1.0, -2.0, -1.0, 2.0],
        }
    )
    curves = pd.DataFrame(
        {
            "Market": ["Crude Oil (WTI)", "Nat. Gas (Henry Hub)"],
            "Shape (M12)": ["Backwardation", "Contango"],
        }
    )
    positioning = pd.DataFrame(
        {
            "Market": ["WTI (NYMEX)", "Brent (NYMEX)", "Henry Hub (NYMEX)"],
            "3y percentile": [95.0, 50.0, 5.0],
        }
    )
    storage = pd.DataFrame(
        {"vs 5y avg %": [-5.0, 5.0]},
        index=["US Crude Stocks ex SPR", "US Natural Gas Storage (L48)"],
    )
    return performance, risk, curves, positioning, storage


def test_energy_bias() -> None:
    """Offline test of the bias sub-scores, weighting, labels and conviction."""
    performance, risk, curves, positioning, storage = _frames()
    bias = dl.MarketDataLoader().get_energy_bias(performance, risk, curves, positioning, storage).set_index("Instrument")
    wti = bias.loc["WTI Crude (USD/bbl)"]
    assert (wti["Trend"], wti["Curve"], wti["Fundamental"], wti["Positioning"]) == (1.0, 1.0, 1.0, -1.0)
    assert wti["Score"] == 3 and wti["Bias"] == "Long" and wti["Conviction"] == "High"
    brent = bias.loc["Brent Crude (USD/bbl)"]
    assert np.isnan(brent["Curve"]) and brent["Score"] == 3 and brent["Bias"] == "Long" and brent["Conviction"] == "Medium"
    henry_hub = bias.loc["Henry Hub Gas (USD/MMBtu)"]
    assert (henry_hub["Trend"], henry_hub["Curve"], henry_hub["Fundamental"], henry_hub["Positioning"]) == (-1.0, -1.0, -1.0, 1.0)
    assert henry_hub["Score"] == -3 and henry_hub["Bias"] == "Short" and henry_hub["Conviction"] == "High"
    ttf = bias.loc["TTF Gas (EUR/MWh)"]
    assert ttf["Score"] == -2 and ttf["Bias"] == "Short" and ttf["Conviction"] == "Low"
    assert np.isnan(ttf["Fundamental"]) and np.isnan(ttf["Positioning"])
    carbon = bias.loc["Carbon ETC (CO2.L)"]
    assert carbon["Trend"] == 0.0 and carbon["Bias"] == "Neutral" and carbon["Conviction"] == "—"


def test_energy_bias_without_optional_inputs() -> None:
    """Offline test: without curve/positioning/storage only the double-weighted trend remains."""
    performance, risk, _, _, _ = _frames()
    bias = dl.MarketDataLoader().get_energy_bias(performance, risk).set_index("Instrument")
    wti = bias.loc["WTI Crude (USD/bbl)"]
    assert wti["Score"] == 2 and wti["Bias"] == "Long" and wti["Conviction"] == "Low"
    assert np.isnan(wti["Curve"]) and np.isnan(wti["Fundamental"]) and np.isnan(wti["Positioning"])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
