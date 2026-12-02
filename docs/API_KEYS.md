# API-key sources

Five sources can use a key. Everything else in the project is free and keyless. The loaders, sections, config entries
and tests for the key sources are already in place, so switching one on is only a matter of providing the key.

| Source | Loader class | Environment variable | Sections it feeds | Where to get the key |
|---|---|---|---|---|
| GIE AGSI+ (EU gas storage) | `GasStorageLoader` | `GIE_API_KEY` | `gas_storage`, `lng` | https://agsi.gie.eu, free account, key in the account settings; one key also covers ALSI (LNG) |
| ENTSO-E Transparency Platform | `EntsoeLoader` | `ENTSOE_API_KEY` | `entsoe_zones`, `entsoe_forecasts`, `entsoe_accuracy`, `entsoe_flows`, `entsoe_imbalance`, `entsoe_outages` | https://transparency.entsoe.eu, register, then e-mail the support desk (subject "Restful API access") to enable the token |
| Energy Quantified | `EnergyQuantifiedLoader` | `EQ_API_KEY` | `eq_forecasts`, `eq_accuracy`, `eq_futures` | https://energyquantified.com, free key with limited catalogue |
| Rebase Grid | `RebaseEnergyLoader` | `RebaseEnergyAPI` | `rebase_grid` | https://www.rebase.energy/grid-api; the configured Rebase endpoints can also allow lower-rate open access |
| FRED (optional) | `MacroDataLoader` | `FRED_API_KEY` | credit spreads, US curve | https://fred.stlouisfed.org/docs/api/api_key.html; works without key |

## Switching a source on

1. Copy `.env.example` to `.env` and paste the key after the `=` sign (or set a real environment variable).
   `.env` is read at start-up and is listed in `.gitignore`.
2. Check the source: `python tools/check_sources.py ENTSO` (status changes from NOKEY to OK).
3. Run `python Newsletter.py`. The sections are already listed in `config.ENABLED_SECTIONS`; they appear in the
   PDF and the HTML body as soon as the key is present. Without a key the log shows
   `Section 'gas_storage' skipped (no API key yet)` and the rest of the report is unaffected.

The key can also be passed in code: `GasStorageLoader(API_KEY="...")`, or use another variable name with
`EntsoeLoader(API_KEY_ENV="MY_ENTSOE_VAR")`.

## Energy Quantified

The free key only unlocks part of the catalogue, and curve names depend on your subscription. After setting the key:

```python
import data_loading as dl
eq = dl.EnergyQuantifiedLoader()
print(eq.search_curves("wind germany forecast"))     # names, types, areas, units you can use
```

Put the curve names you can access into `EQ_FORECAST_CURVES` (INSTANCE curves, i.e. forecasts) and `EQ_OHLC_CURVES`
(exchange settlements, front month) in `config.py`. Unavailable curves in `EQ_FORECAST_CURVES` are skipped one by one
with a log line; the section only fails if none is available. The default names follow the vendor's naming scheme but
were not verified against a live account, so expect to adjust them once.

The Energy Quantified OHLC curves are the configured route to exchange settlement history (EEX power and carbon, ICE
gas and carbon). Check the exchange and provider terms for your intended use and publication. The project also contains
an optional public EEX dashboard client in `eex_market_data.py`; it is not required by the newsletter build.

German EEX Base and Peak settlements and the EPEX day-ahead spot curve are configured separately in
`EQ_EEX_OHLC_CURVES` and `EQ_SPOT_SEARCH`. The newsletter includes current forward settlements, a continuous
front-month history, the latest EPEX delivery-day profile, and a power-benchmark comparison chapter. Access to each
curve depends on your Energy Quantified subscription. The benchmark labels continuous-front-month returns as price
proxies because it does not simulate a custom roll schedule or collateral interest.

## ENTSO-E notes

- Bidding zones are mapped to EIC codes in `EntsoeLoader.ENTSOE_ZONES`; add zones there.
- `ENTSOE_PRICE_ZONES` selects the zones of the cross-border price table, `ENTSOE_HOME_ZONE` the zone for load and forecasts.
- The platform answers a missing period with an "Acknowledgement" document; the loader turns it into a readable error.
- Not verified against the live API because no key was available during development: the XML parser was tested with
  documents in the platform's format, and the request parameters follow the official API guide.
  If a call returns an error on first use, `python tools/check_sources.py ENTSO` shows the reason.

## GIE AGSI+ notes

- Regions are set in `GAS_STORAGE_REGIONS` (`eu` for the EU aggregate, otherwise a two-letter country code).
- Five years of history are downloaded (paged, 300 rows per request) to build the seasonal band; results are cached per run.
- Like ENTSO-E, the parser was tested with a response in the documented format, not against the live service.

## What each key unlocks (analysis per source)

Built from the vendor documentation: GIE API manual v013, ENTSO-E RESTful API guide, Energy Quantified Python docs.

| Key | Section | Analysis | Vendor endpoint / document type |
|---|---|---|---|
| GIE | `gas_storage` | EU and country fill vs 5y band, injection/withdrawal flows, utilisation of technical capacity, fill outlook (1 Feb, 1 Mar, 1 Apr) vs prior-year analog | AGSI `/api` with header `x-key`, 60 calls per minute, page size max 300 |
| GIE | `lng` | LNG send-out vs 30d average, terminal tank fill, send-out by country | ALSI `/api` (`inventory`, `sendOut`, `dtmi`, `dtrs`) |
| ENTSO-E | `entsoe_zones` | Cross-border day-ahead price comparison and spreads to the home zone | A44 |
| ENTSO-E | `entsoe_forecasts` | TSO load, wind, solar forecast and residual load | A65 (A01), A69 |
| ENTSO-E | `entsoe_accuracy` | Wind and solar forecast vs actual, bias and error by day | A69 vs A75 |
| ENTSO-E | `entsoe_flows` | Physical cross-border flows, net position of the home zone | A11 |
| ENTSO-E | `entsoe_imbalance` | Imbalance price vs day-ahead, premium/discount | A85 (control area) |
| ENTSO-E | `entsoe_outages` | Unavailable production and generation units above `ENTSOE_OUTAGE_MIN_MW` | A77 + A80 (may return paged zip files) |
| Energy Quantified | `eq_forecasts` | Latest wind, solar, load, residual forecasts (needs a subscription for the curves) | instances / timeseries |
| Energy Quantified | `eq_accuracy` | Day-ahead model forecast vs actual, bias and MAE | `instances.relative` + actuals |
| Energy Quantified | `eq_futures` | Front-month history and forward strip (EEX power, TTF, EUA) | OHLC curves |
| Rebase Grid | `rebase_grid` | Recent German day-ahead price, load, wind and solar actuals; simplified residual load and freshness | `/entities/{entity}/timeseries/{slug}/values` |
| Energy Quantified | `epex_spot`, `eex_settlements`, `power_benchmarks` | Hourly EPEX prices, EEX Base/Peak settlements and historical price-return proxies | subscribed TIMESERIES and OHLC curves |
| Tankerkönig | `fuel_prices` | Nationwide Super E5, Super E10 and diesel mean / median price snapshot | `/api/v4/stats` (requires `TANKERKOENIG_API_KEY`) |

Tuning knobs, all in `config.py`: `GAS_STORAGE_REGIONS`, `LNG_REGIONS`, `GAS_OUTLOOK_TARGETS`, `ENTSOE_HOME_ZONE`,
`ENTSOE_PRICE_ZONES`, `ENTSOE_CONTROL_AREAS`, `ENTSOE_FLOW_NEIGHBORS`, `ENTSOE_OUTAGE_MIN_MW`,
`ENTSOE_OUTAGE_DAYS_AHEAD`, `REBASE_ENTITY`, `REBASE_PROVIDER`, `REBASE_HISTORY_DAYS`, `REBASE_SERIES`,
`EQ_ACTUAL_CURVES`, `EQ_FORECAST_CURVES`, `EQ_FORECAST_TAG`, `EQ_OHLC_CURVES`, `EQ_EEX_OHLC_CURVES`,
`EQ_SPOT_SEARCH`, `EQ_POWER_BENCHMARK_DAYS`, `EQ_FORWARD_STRIP`.

## First live run checklist

The GIE, ENTSO-E and Energy Quantified API loaders have offline mocked-response checks (`python tests/test_key_loaders.py`),
which verify parsing behavior, not live access. The Rebase Grid integration uses `tools/check_sources.py rebase` for a
live request check; it retries without the configured key after a 401. On the first run with real keys:

1. `python tools/check_sources.py key` - every line should turn from NOKEY to OK. Failures show the vendor message.
2. ENTSO-E: access is granted by e-mail to transparency@entsoe.eu (subject "Restful API access"); a 401 means it is not active yet.
3. Energy Quantified: the free tier only shows the last 30 days of forecast instances and part of the catalogue. Run
   `EnergyQuantifiedLoader().search_curves("...")` and put accessible names in `EQ_*_CURVES`. Entries may also be search
   phrases; the loader resolves them and prefers curves your key can read.
4. GIE: the manual says `gasDayStart`, live data uses `gasDayStartedOn`; both are handled. If a column is empty, compare with the raw JSON.
5. ENTSO-E imbalance (A85) uses the control area EIC from `ENTSOE_CONTROL_AREAS`; correct it if the response is empty.
