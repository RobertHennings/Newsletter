"""Health check for every data source: calls one representative loader method per source and reports OK / FAIL.

Run from the project folder:   python tools/check_sources.py            (all sources)
                               python tools/check_sources.py power      (only names containing 'power')
Sources that need an API key report NOKEY until the key is set (not a failure).
Exit code 1 if any source fails, so it can run in a scheduler / CI before the weekly newsletter.
"""

import sys
import time
import warnings
from pathlib import Path
from typing import Callable, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore")

import pandas as pd  # noqa: E402

import config as cfg  # noqa: E402
import data_loading as dl  # noqa: E402
import news_rss_feed_client as feeds  # noqa: E402

MARKET = dl.MarketDataLoader.from_config(cfg)
MACRO = dl.MacroDataLoader.from_config(cfg)
POWER = dl.PowerDataLoader.from_config(cfg, market=MARKET)
FUND = dl.EnergyFundamentalsLoader.from_config(cfg)
NEWS = feeds.NewsFeedClient.from_config(cfg)
WEATHER = dl.WeatherDataLoader.from_config(cfg)
GAS = dl.GasStorageLoader.from_config(cfg)
ENTSOE = dl.EntsoeLoader.from_config(cfg)
EQ = dl.EnergyQuantifiedLoader.from_config(cfg)
REBASE = dl.RebaseEnergyLoader.from_config(cfg)
SOME = {"Brent": "BZ=F", "WTI": "CL=F"}

# name -> callable returning a DataFrame / Series / tuple. ADD ONE LINE HERE FOR EVERY NEW SOURCE.
CHECKS: Dict[str, Callable[[], object]] = {
    "market: performance table (Yahoo)": lambda: MARKET.get_performance_table(SOME),
    "market: futures curve (Yahoo NYMEX)": lambda: MARKET.get_commodity_futures_curve("NG", "HH"),
    "market: energy spreads": lambda: MARKET.get_energy_spreads(30),
    "market: risk table": lambda: MARKET.get_market_risk_table(SOME),
    "market: bias backtest (trend core)": lambda: MARKET.get_bias_backtest(SOME)[0],
    "market: contract liquidity (Yahoo volumes)": lambda: MARKET.get_contract_liquidity("CL", "WTI"),
    "market: options vol detail (CondorEdge)": lambda: MARKET.get_options_vol_detail(),
    "market: factor ETF history": lambda: MARKET.get_factor_olympics(),
    "macro: economic calendar (TradingView)": lambda: MACRO.get_economic_calendar(pd.Timestamp.now().normalize()),
    "macro: ECB yield curve": lambda: MACRO.get_ecb_yield_curve()[0],
    "macro: ECB systemic stress (CISS)": lambda: MACRO.get_ecb_stress_indicator(),
    "macro: Euribor": lambda: MACRO.get_euribor_rates(),
    "macro: German bond auctions": lambda: MACRO.get_german_bond_issuance(),
    "macro: Eurex deliverable bonds": lambda: MACRO.get_eurex_deliverable_bonds(),
    "macro: Eurex statistics": lambda: MACRO.get_eurex_daily_stats(),
    "macro: central bank rates (BIS)": lambda: MACRO.get_central_bank_rates(),
    "macro: sovereign ratings (Wikipedia)": lambda: MACRO.get_credit_ratings(),
    "macro: credit spreads (FRED)": lambda: MACRO.get_credit_spreads(),
    "macro: curve formations (ECB + FRED)": lambda: MACRO.get_curve_formations(),
    "macro: Bund proxies (Yahoo ETFs)": lambda: MARKET.get_rebased_prices(cfg.BUND_PROXY_TICKERS, 30),
    "macro: MarketWatch Bund (known: bot protection)": lambda: MACRO.get_market_watch_data(
        "fgbl00", "future", pd.Timestamp.now()
    ),
    "power: day-ahead (Energy-Charts)": lambda: POWER.get_day_ahead_prices(),
    "power: generation": lambda: POWER.get_power_generation(),
    "power: installed capacity transition (Energy-Charts)": lambda: POWER.get_installed_power_transition(),
    "power: renewable capture prices (Energy-Charts)": lambda: POWER.get_renewable_capture_prices(),
    "power: fundamentals": lambda: POWER.get_power_fundamentals(),
    "power: clean spark spread": lambda: POWER.get_clean_spark_spread(),
    "fundamentals: EIA weekly": lambda: FUND.get_eia_summary(),
    "fundamentals: CFTC positioning": lambda: FUND.get_cftc_positioning(),
    "fundamentals: ESMA energy positioning": lambda: FUND.get_esma_energy_positioning(),
    "weather: renewables outlook (Open-Meteo)": lambda: WEATHER.get_daily_outlook(),
    "power: Energy-Charts forecast (today only)": lambda: POWER.get_power_outlook(),
    "gas storage (GIE AGSI+, key)": lambda: GAS.get_gas_storage_summary(),
    "gas storage flows (GIE AGSI+, key)": lambda: GAS.get_gas_storage_flows(),
    "gas storage outlook (GIE AGSI+, key)": lambda: GAS.get_gas_storage_outlook(),
    "LNG send-out (GIE ALSI, key)": lambda: GAS.get_lng_summary(),
    "ENTSO-E imbalance A85 (key)": lambda: ENTSOE.get_imbalance_prices(),
    "ENTSO-E actual generation A75 (key)": lambda: ENTSOE.get_actual_generation(),
    "ENTSO-E forecast error (key)": lambda: ENTSOE.get_forecast_error(),
    "ENTSO-E cross-border flows A11 (key)": lambda: ENTSOE.get_crossborder_flows(),
    "ENTSO-E outages A80 (key)": lambda: ENTSOE.get_outages(),
    "Energy Quantified forecast accuracy (key)": lambda: EQ.get_forecast_accuracy(),
    "Energy Quantified forward curve (key)": lambda: EQ.get_forward_curve(),
    "ENTSO-E day-ahead (key)": lambda: ENTSOE.get_day_ahead_prices(),
    "ENTSO-E load forecast (key)": lambda: ENTSOE.get_load_forecast(),
    "ENTSO-E wind / solar forecast (key)": lambda: ENTSOE.get_wind_solar_forecast(),
    "Energy Quantified forecasts (key)": lambda: EQ.get_forecast_table(),
    "Energy Quantified front month (key)": lambda: EQ.get_front_month(),
    "Energy Quantified EPEX spot history (key)": lambda: EQ.get_epex_spot_history(),
    "Energy Quantified EEX Base forward curve (key)": lambda: EQ.get_forward_curve(cfg.EQ_EEX_OHLC_CURVES["EEX DE Base"]),
    "Energy Quantified EEX Peak forward curve (key)": lambda: EQ.get_forward_curve(cfg.EQ_EEX_OHLC_CURVES["EEX DE Peak"]),
    "Rebase Grid German power (key/open access)": lambda: REBASE.get_german_power(),
    "fuel prices: Tankerkönig national statistics (key)": lambda: dl.TankerkoenigLoader.from_config(cfg).get_fuel_price_stats(),
    "fuel prices: InfraNode Kiel (keyless fallback)": lambda: dl.InfraNodeFuelLoader.from_config(cfg).get_fuel_price_stats(),
    "ram: prices (GeniusTechLab/MemoryIndex)": lambda: dl.RamPriceLoader.from_config(cfg).get_ram_prices(),
    "news: FinNews library": lambda: NEWS.get_finnews_news(),
}

# Keep one check per URL so a single dead endpoint cannot hide healthy feeds in an aggregate.
for source, url in {**cfg.GENERIC_RSS_FEEDS, **cfg.ENERGY_RSS_FEEDS}.items():
    CHECKS[f"news: RSS {source}"] = lambda url=url, source=source: NEWS.parse_feed(url, source)


def size_of(obj: object) -> str:
    """Short description of the returned object (rows x columns, latest timestamp when available)."""
    if isinstance(obj, tuple):
        obj = obj[0]
    if isinstance(obj, (pd.DataFrame, pd.Series)):
        return f"{len(obj)} rows" + (f" x {obj.shape[1]} cols" if isinstance(obj, pd.DataFrame) else "")
    return type(obj).__name__


def main(filters: List[str]) -> int:
    """Run all (or the filtered) checks, print a table, return the number of failures."""
    dl.load_env_file(str(Path(__file__).resolve().parent.parent / ".env"))
    failures = 0
    rows: List[Tuple[str, str, str, float]] = []
    for name, fn in CHECKS.items():
        if filters and not any(f.lower() in name.lower() for f in filters):
            continue
        t0 = time.time()
        try:
            result = fn()
            empty = hasattr(result, "empty") and result.empty
            status, info = ("EMPTY", "no data returned") if empty else ("OK", size_of(result))
        except dl.MissingApiKey as exc:
            status, info = "NOKEY", str(exc)[-60:]
        except Exception as exc:  # noqa: BLE001
            status, info = "FAIL", f"{type(exc).__name__}: {str(exc)[:90]}"
        failures += status not in ("OK", "NOKEY") and "known" not in name
        rows.append((name, status, info, time.time() - t0))
        print(f"{status:<6} {name:<46} {info:<60} {time.time() - t0:5.1f}s", flush=True)
    print(
        f"\n{sum(r[1] == 'OK' for r in rows)}/{len(rows)} sources OK, {sum(r[1] == 'NOKEY' for r in rows)} waiting for an API key; {failures} unexpected failure(s)."
    )
    return failures


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1:]) else 0)
