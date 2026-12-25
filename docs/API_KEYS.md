# API-key sources

Six data sources can use a key (Tankerkönig included below). Everything else in the project is free and keyless.
The loaders, sections, config entries and tests for the key sources are already in place, so switching one on is
only a matter of providing the key. All six were live-checked against the real APIs on 24 Dec 2026
(`tools/check_sources.py`); GIE, ENTSO-E day-ahead/load/forecasts/flows/outages, Energy Quantified and Tankerkönig
returned OK, ENTSO-E imbalance (A85) has no published DE-LU series and its section skips with the platform's reason.

| Source | Loader class | Environment variable | Sections it feeds | Where to get the key |
|---|---|---|---|---|
| GIE AGSI+ (EU gas storage) | `GasStorageLoader` | `GIE_API_KEY` | `gas_storage`, `lng` | https://agsi.gie.eu, free account, key in the account settings; one key also covers ALSI (LNG) |
| ENTSO-E Transparency Platform | `EntsoeLoader` | `ENTSOE_API_KEY` | `entsoe_zones`, `entsoe_forecasts`, `entsoe_accuracy`, `entsoe_flows`, `entsoe_imbalance`, `entsoe_outages` | https://transparency.entsoe.eu, register, then e-mail the support desk (subject "Restful API access") to enable the token |
| Energy Quantified | `EnergyQuantifiedLoader` | `EQ_API_KEY` | `eq_forecasts`, `eq_accuracy`, `eq_futures`, plus TTF settlements in `energy_bias`, `source_status` | https://energyquantified.com, free key with limited catalogue |
| Rebase Grid | `RebaseEnergyLoader` | `RebaseEnergyAPI` | `rebase_grid` | https://www.rebase.energy/grid-api; the configured Rebase endpoints can also allow lower-rate open access |
| Tankerkönig (optional) | `TankerkoenigLoader` | `TANKERKOENIG_API_KEY` | `fuel_prices` (national statistics; InfraNode Kiel fallback is keyless) | https://creativecommons.tankerkoenig.de |
| FRED (optional) | `MacroDataLoader` | `FRED_API_KEY` | credit spreads, US curve, BIS-fallback central-bank rates | https://fred.stlouisfed.org/docs/api/api_key.html; works without key |

## GitHub Actions secrets

The daily and monthly workflows read these **repository secrets** (Settings → Secrets and variables → Actions).
Names must match exactly — including the mixed-case `RebaseEnergyAPI`. Optional keys may be left unset;
their sections then skip or fall back as documented.

| Secret | Used by | Required for a full cloud run? |
|---|---|---|
| `GIE_API_KEY` | daily + monthly | only for `gas_storage` / `lng` |
| `ENTSOE_API_KEY` | daily + monthly | only for the ENTSO-E sections |
| `EQ_API_KEY` | daily + monthly | only for EQ sections and TTF settlement rows |
| `RebaseEnergyAPI` | daily + monthly | optional (open tier works, lower rate limits) |
| `FRED_API_KEY` | daily + monthly | optional (CSV endpoint works without it) |
| `TANKERKOENIG_API_KEY` | daily + monthly | optional (InfraNode fallback is keyless) |
| `SENDER_EMAIL` | daily only | yes, if the cloud run should send mail |
| `SENDER_PASSWORD` | daily only | yes, if the cloud run should send mail |
| `RECIPIENT_EMAIL` | daily only | yes, if the cloud run should send mail |

`NEWSLETTER_SMTP_PASSWORD` in `.env.example` is only for the built-in SMTP path with local config users;
the active `send_newsletter()` code reads `SENDER_EMAIL` / `SENDER_PASSWORD` directly.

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
- Verified live on 24 Dec 2026 with a real token: day-ahead (A44), load forecast/actual (A65), wind/solar
  forecast (A69), actual generation (A75), cross-border flows (A11) and outages (A77/A80) return data.
  A85 imbalance prices return "No matching data found" for DE-LU even over a full week — the series is
  not published for that control area, so `entsoe_imbalance` skips with that reason.
- The platform gateway intermittently answers HTTP 599 with a JSON body; `_roots` retries 429/503/599
  and surfaces the platform's message for other errors instead of a raw XML parse error.

## GIE AGSI+ notes

- Regions are set in `GAS_STORAGE_REGIONS` (`eu` for the EU aggregate, otherwise a two-letter country code).
- Five years of history are downloaded (paged, 300 rows per request) to build the seasonal band; results are cached per run.
- Verified live on 24 Dec 2026: summary, flows, outlook and LNG checks all returned OK. The manual says
  `gasDayStart`, live data uses `gasDayStartedOn`; both are handled.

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
| Energy Quantified | `energy_bias`, `source_status` | TTF (and EUA when subscribed) exchange settlements replace Yahoo proxies for price/momentum/MA inputs | `get_settlement_summary` (OHLC front-month) |
| Energy Quantified | `eq_forecasts` (revision table) | Latest vs previous `ec` instance revisions for wind/solar/load and residual load | `instances.load/list` (issued/created metadata) |
| Rebase Grid | `rebase_grid` | Recent German day-ahead price, load, wind and solar actuals; simplified residual load and freshness | `/entities/{entity}/timeseries/{slug}/values` |
| Energy Quantified | `epex_spot`, `eex_settlements`, `power_benchmarks` | Hourly EPEX prices, EEX Base/Peak settlements and historical price-return proxies | subscribed TIMESERIES and OHLC curves |
| Tankerkönig | `fuel_prices` | Nationwide Super E5, Super E10 and diesel mean / median price snapshot | `/api/v4/stats` (requires `TANKERKOENIG_API_KEY`) |

Tuning knobs, all in `config.py`: `GAS_STORAGE_REGIONS`, `LNG_REGIONS`, `GAS_OUTLOOK_TARGETS`, `ENTSOE_HOME_ZONE`,
`ENTSOE_PRICE_ZONES`, `ENTSOE_CONTROL_AREAS`, `ENTSOE_FLOW_NEIGHBORS`, `ENTSOE_OUTAGE_MIN_MW`,
`ENTSOE_OUTAGE_DAYS_AHEAD`, `REBASE_ENTITY`, `REBASE_PROVIDER`, `REBASE_HISTORY_DAYS`, `REBASE_SERIES`,
`EQ_ACTUAL_CURVES`, `EQ_FORECAST_CURVES`, `EQ_FORECAST_TAG`, `EQ_OHLC_CURVES`, `EQ_EEX_OHLC_CURVES`,
`EQ_SPOT_SEARCH`, `EQ_POWER_BENCHMARK_DAYS`, `EQ_FORWARD_STRIP`.

## First live run checklist

Done on 24 Dec 2026 with the keys in `.env` (`python tools/check_sources.py`): GIE, ENTSO-E (except A85,
see below), Energy Quantified, Tankerkönig and Rebase all returned OK; FRED worked without needing its key.
Re-running the checklist after rotating keys or changing subscriptions:

1. `python tools/check_sources.py` - every keyed line should turn from NOKEY to OK. Failures show the vendor message.
2. ENTSO-E: access is granted by e-mail to transparency@entsoe.eu (subject "Restful API access"); a 401 means it is not active yet.
3. Energy Quantified: the free tier only shows the last 30 days of forecast instances and part of the catalogue. Run
   `EnergyQuantifiedLoader().search_curves("...")` and put accessible names in `EQ_*_CURVES`. Entries may also be search
   phrases; the loader resolves them and prefers curves your key can read.
4. GIE: the manual says `gasDayStart`, live data uses `gasDayStartedOn`; both are handled. If a column is empty, compare with the raw JSON.
5. ENTSO-E imbalance (A85) uses the control area EIC from `ENTSOE_CONTROL_AREAS`; DE-LU publishes no A85 series
   ("No matching data found"), so that section skips until/unless the TSO publishes it.
