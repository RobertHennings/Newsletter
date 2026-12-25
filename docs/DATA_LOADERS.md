# Data loaders: design and reuse

All data access lives in classes in `data_loading.py` (plus `NewsFeedClient` in `news_rss_feed_client.py`).

| Class | Domain | Main sources |
|---|---|---|
| `MarketDataLoader` | prices, performance, spreads, futures curves, contract liquidity, bias backtest, options vol, volatility, correlation | Yahoo Finance, CondorEdge (delayed options) |
| `MacroDataLoader` | economic calendar + event risk, ECB curve, central bank rates (BIS→FRED fallback), ratings, curve formations, credit spreads, Euribor, bond auctions, Eurex | TradingView, ECB, BIS, FRED, Wikipedia, Eurex |
| `PowerDataLoader` | German day-ahead, generation, price drivers, clean spark spread, today's wind / solar forecast | Energy-Charts API |
| `TankerkoenigLoader` (key) | Germany-wide E5, E10 and diesel price statistics | Tankerkönig / MTS-K |
| `InfraNodeFuelLoader` | Keyless city-level E5/E10/diesel snapshot (fallback) | InfraNode |
| `EuropeanCommissionFuelHistoryLoader` | Weekly taxed fuel-price history workbook | European Commission |
| `WeatherDataLoader` | seven-day wind / solar / temperature outlook for Germany | Open-Meteo |
| `GasStorageLoader` (key) | EU and country gas storage, band, flows, utilisation, fill outlook; LNG send-out and tank fill | GIE AGSI+ and ALSI |
| `EntsoeLoader` (key) | day-ahead prices by zone, load and wind / solar forecasts, forecast error, actual generation, cross-border flows, imbalance prices, outages | ENTSO-E |
| `EnergyQuantifiedLoader` (key) | forecasts + run-to-run revisions, time series, exchange settlements/liquidity (front month, OI/volume), curve search | Energy Quantified |
| `RebaseEnergyLoader` (key/open) | German price/load/wind/solar actuals | Rebase Grid |
| `EnergyFundamentalsLoader` | EIA weekly inventories with 5-year bands + consensus surprises, CFTC managed-money positioning, ESMA European energy-derivative positions | EIA, CFTC, ESMA |
| `RamPriceLoader` | Daily computer RAM prices: US retail DDR5 kits and DRAM spot chips (USD) | GeniusTechLab / MemoryIndex (free JSON, CC BY 4.0) |
| `NewsFeedClient` | RSS / Atom, FinNews, Trading Economics, Eurex events | feeds |

Method reference: [DATA_LOADERS_API.md](DATA_LOADERS_API.md) (generated).

## Design rules

1. **Standalone.** `data_loading.py` imports no project module. Copy the file into any project; it needs
   `pandas numpy requests yfinance` (and `xlrd` for EIA; `exchange-calendars`/`pandas-market-calendars`
   only for the Market Hours calendars in `Newsletter.py`, not here). `NewsFeedClient` additionally needs
   the same file and `feedparser`.
2. **Settings are class attributes in UPPER_CASE** with working defaults (URLs, tickers, windows).
   Override per instance: `PowerDataLoader(POWER_COUNTRY="fr", POWER_BIDDING_ZONE="FR")`.
   Unknown names raise `AttributeError`, so typos are caught immediately.
3. **Config injection.** `Loader.from_config(config)` copies every matching UPPER_CASE attribute from a module or object.
   In this project `config.py` is therefore the single place to change a setting; the class defaults only matter outside this project.
4. **Return values.** Every `get_*` returns a DataFrame / Series (or a tuple of them). Dates are tz-naive local time.
   Long ("tidy") frames are used where the next step is a plotly chart, wide frames for tables.
5. **Caching.** Methods decorated with `@cached` are memoised per instance. Use `loader.clear_cache()` between runs in long-lived processes.
6. **Failures.** Loaders raise on errors (no silent empty frames), except news methods decorated with `@safe_call`.
   The main script isolates failures per section.
7. **Composition.** `PowerDataLoader(market=...)` uses a `MarketDataLoader` for TTF / carbon prices in the spark spread.

## Loaders that need an API key

`GasStorageLoader`, `TankerkoenigLoader`, `EntsoeLoader`, `EnergyQuantifiedLoader` and `RebaseEnergyLoader`
read the key from `API_KEY` (setting) or from the environment variable named by `API_KEY_ENV`
(class default, for example `ENTSOE_API_KEY`; Rebase uses the mixed-case `RebaseEnergyAPI`). Without a key
every method raises `MissingApiKey`, which the main script treats as "skip this section quietly"
(Rebase retries open access when its key is rejected). Details: [API_KEYS.md](API_KEYS.md).
`data_loading.load_env_file(".env")` reads a simple `.env` file into the environment.

## Using a loader elsewhere

```python
from data_loading import MarketDataLoader, PowerDataLoader, EnergyFundamentalsLoader

market = MarketDataLoader(VOL_WINDOW=30)
risk = market.get_market_risk_table({"Brent": "BZ=F", "TTF": "TTF=F"})

power = PowerDataLoader(market=market)
spark = power.get_clean_spark_spread(days=90)          # Power, Gas cost, Carbon cost, Clean spark spread

fund = EnergyFundamentalsLoader(EIA_BAND_YEARS=10)
band = fund.get_eia_seasonal_band("US Natural Gas Storage (L48)")   # Week, Avg, Min, Max, Current
```

## Writing a new loader class

```python
from typing import Optional
import pandas as pd
from data_loading import BaseLoader, cached


class MyLoader(BaseLoader):
    """One-line description of the data domain."""

    MY_URL = "https://example.com/api"      # UPPER_CASE = overridable setting
    MY_DAYS = 30

    @cached
    def get_my_series(self, days: Optional[int] = None) -> pd.DataFrame:
        """What it returns: columns, units, time zone."""
        days = days or self.MY_DAYS
        data = self.http_get(self.MY_URL, params={"days": days}).json()
        return pd.DataFrame(data)
```

Then: add the settings to `config.py` (same names), instantiate with `MyLoader.from_config(cfg)` in `Newsletter.py`,
add a line to `CHECKS` in `tools/check_sources.py`, run `python tools/gen_loader_docs.py`. Full recipe: [EXTENDING.md](EXTENDING.md).
