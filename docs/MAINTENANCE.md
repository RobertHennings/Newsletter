# Maintenance guide

## Routine

| When | What | How |
|---|---|---|
| Before each send (or in the scheduler) | Are all sources alive? | `python tools/check_sources.py` (exit code 1 on unexpected failures) |
| Each send | Look at the output | Open the PDF and the `.html`; check that no section is missing and no chart shows "could not be rendered" |
| Monthly | Futures month codes, contract roll | WTI / HH curves use the next 24 months automatically; check the log for `No data found` on far contracts |
| Quarterly | Feed list | Remove dead feeds from `ENERGY_RSS_FEEDS` / `GENERIC_RSS_FEEDS` (the log shows `RSS feed X failed`) |
| Yearly | Eurex deliverable bonds file, CFTC market names, EIA series ids | URLs / names in `config.py` |
| After `pip` upgrades | pandas / yfinance / plotly / kaleido are the usual breakers | rerun a full build; pin versions in `requirements.txt` once stable |

## Where do I look when something is wrong

Run with the console visible; every section logs `Building section: <name>` and, on failure, `Section '<name>' skipped: <reason>`.

| Symptom | Likely cause | Fix |
|---|---|---|
| Section missing from report | its loader raised; see `Section ... skipped` in the log | run `python tools/check_sources.py <word>`; fix the loader or switch the section off in `ENABLED_SECTIONS` |
| `No <table> in ... JavaScript` | site now renders with JavaScript | replace the source by an API / CSV (see `get_ecb_yield_curve` as the example) or drop the section |
| `HTTP 401 / 403` | site blocks automated access | find an official API or CSV; do not try to bypass blocks |
| `HTTP 429` | rate limit (Energy-Charts, CFTC) | already throttled with retries in `PowerDataLoader._energy_charts`; reduce the number of calls or history days |
| `HTTP 404` on a futures ticker | contract not listed / Yahoo changed ticker | harmless for far months (skipped); if the front month fails, check the ticker on finance.yahoo.com |
| Prices look wrong | Yahoo symbol maps to a different contract or a proxy | verify against your terminal; TTF (`TTF=F`) and carbon (`CO2.L`) are proxies; replace with an exchange feed if you have one |
| Charts replaced by a note | kaleido cannot find Chrome | `plotly_get_chrome`, or install Chrome / Chromium |
| Weekend run shows next week | by design (`WEEKEND_ROLLS_TO_NEXT_WEEK`) | set to `False` in `config.py` to report the finished week |
| E-mail has no images | client blocks data URIs | use the `.eml` / cid variant, see [EMAIL.md](EMAIL.md) |
| Gmail shows "message clipped" | HTML body above ~102 KB | the build already trims long tables stepwise to `HTML_MAX_KB`; lower `HTML_MAX_KB` / `HTML_ROW_STEPS` or remove sections |
| `Section ... skipped (no API key yet)` | key not set | see [API_KEYS.md](API_KEYS.md) |
| `AttributeError: ... has no setting 'X'` | a loader was created with a misspelt setting | check the name against `docs/DATA_LOADERS_API.md` |
| Dashboard says `streamlit: command not found` | Streamlit dependencies are not installed in the active environment | activate the project environment, run `pip install -r requirements.txt`, then `streamlit run dashboard/app.py` |
| Dashboard panel is empty or unavailable | provider returned no recent rows, a feed is unavailable, or a key-protected source has no key | use **Refresh data**, widen the date window, check the inline panel message, then run `python tools/check_sources.py` |

## Known fragile or unavailable sources

| Source | Status | What the project does instead |
|---|---|---|
| MarketWatch Bund / Schatz / Bobl futures | bot protection (HTTP 401), the loader `get_market_watch_data` is kept but not used | `bund_futures` shows iShares EUR government bond ETFs by maturity (Yahoo) as duration proxies; set `BUND_FUTURES_SOURCE = "marketwatch"` to try the original |
| worldgovernmentbonds.com | JavaScript pages, replaced | central banks from BIS, ratings from Wikipedia lists, curve spreads from ECB and FRED, credit spreads from FRED (ICE BofA indices). CDS spreads are not available without a licence |
| Energy-Charts power forecast | publishes the current day only | `section_power_outlook` uses Open-Meteo weather (7 days) converted to wind / solar; the Energy-Charts forecast of today is added as a cross-check |
| EEX / ICE prices | no free API | via Energy Quantified (`eq_futures`) once the key and curve names are set, or a licensed feed, see [API_KEYS.md](API_KEYS.md) |
| FRED CSV endpoint | blocks browser-like User-Agents (the request then hangs) | `get_fred_series` sends plain python-requests headers; do not "fix" this by setting a browser User-Agent |
| BIS SDMX API (`stats.bis.org`) | returns HTTP 503 (maintenance page) since Dec 2026; `api.bis.org` times out | `get_central_bank_rates` falls back to FRED (fed funds target midpoint, ECB deposit facility, IMF 3-month interbank for the rest); Sweden's IMF series is discontinued, that row is dropped |
| Wikipedia rating tables | layout can change | `get_credit_ratings` finds the tables by their section headings; if it fails, check the page |
| FinNews package | needs `pkg_resources` (setuptools below 81) | `requirements.txt` pins `setuptools==80.10.2`; the client also installs a small stand-in if it is missing |
| CondorEdge options feed | free delayed surface; quota/terms can change | Risk Monitor vol tables are optional-context (section survives without them); attribution required |
| EQ subscription catalogue | curves outside the subscription return empty/skipped | settlement/liquidity/revision helpers degrade per-curve; Source Status appendix labels Yahoo proxies until EQ coverage widens |
| Yahoo Finance | unofficial API; occasional gaps and symbol changes | keep `yfinance` current; do not rely on it for settlement prices; carbon (`CO2.L`) is a proxy ETC |
| EIA `.xls` files | old Excel format (needs `xlrd`) | EIA also offers an API (free key) if the files are ever retired |
| Weather outlook | simple turbine and PV model, capacities are assumptions | calibrated against Energy-Charts actuals (daily correlation about 0.98, level within roughly 10 to 30 percent); adjust `WIND_CAPACITY_GW`, `SOLAR_CAPACITY_GW` or re-calibrate `WIND_RATED_MS` yearly |

## Tests

`python tests/test_key_loaders.py` runs offline tests of the GIE, ENTSO-E and Energy Quantified loaders with mocked
responses (no keys, no network). Run it after every change to those loaders. The live checklist is in
[API_KEYS.md](API_KEYS.md#first-live-run-checklist). The remaining suites (`tests/test_*.py`: bias/backtest,
liquidity, revisions, vol detail, market hours, forecast timeline, event risk, Eurex events, central-bank
fallback, RAM) are likewise offline; run them with `for f in tests/test_*.py; do python "$f"; done`.
Regenerate `docs/DATA_LOADERS_API.md` with `python tools/gen_loader_docs.py` after loader changes — do not
hand-edit it. Refresh `requirements.txt` pins deliberately (see its header) and re-run a full build afterwards.
