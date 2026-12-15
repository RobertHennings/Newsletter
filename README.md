# Financial Markets & Energy Trading Newsletter

A weekly newsletter generator with an energy trading focus. One command pulls data from free public sources,
builds a styled **PDF** and an **HTML e-mail body** (charts embedded), and can send it through your e-mail client.

```
python Newsletter.py            # build PDF + HTML + .eml draft in Report_Archive/
python Newsletter.py --send     # additionally send the e-mail (or set SEND_EMAIL = True in config.py)
```

## What you get per run (folder `Report_Archive/`)

GitHub Actions commits generated PDF reports to `Report_Archive/` in the repository. HTML and EML files remain available only in the workflow artifact.

| File | Use |
| --- | --- |
| `Newsletter_YYYY-MM-DD.pdf` | Printable report (A4, cover page, running header/footer) |
| `Newsletter_YYYY-MM-DD.html` | Self-contained HTML (charts embedded as data URIs). Open in a browser, paste into Outlook / Apple Mail / Thunderbird. |
| `Newsletter_YYYY-MM-DD.eml` | Ready-to-open e-mail draft: HTML body with inline charts (cid), PDF attached. Double-click, check, send. |

See [docs/EMAIL.md](docs/EMAIL.md) for the e-mail details (which variant to use for which client, connecting your own client).

## Project layout

| File | Responsibility | Depends on |
| --- | --- | --- |
| `config.py` | **All settings and main variables**: sections on/off, tickers, feeds, URLs, colours, e-mail | nothing |
| `data_loading.py` | **Standalone loader classes** (market, macro, power, weather, US fundamentals, gas storage, ENTSO-E, Energy Quantified) | pandas, numpy, requests, yfinance only (Energy Quantified: its own library, imported on use) |
| `news_rss_feed_client.py` | `NewsFeedClient`: every RSS / news source | `data_loading.BaseLoader`, feedparser |
| `styling.py` | Everything visual: tables, charts, cover page, running header, **HTML twin for e-mail** | config |
| `dashboard/app.py` | Interactive Streamlit dashboard using the shared loaders and report theme | Streamlit, project loaders |
| `util.py` | Small project helpers: folders, report window (calendar week), logging, e-mail message builder | config, data_loading |
| `Newsletter.py` | **Main**: one `section_*` function per report section, assembly of PDF / HTML / e-mail | all of the above |
| `tools/check_sources.py` | Health check: is every data source still alive? | loaders |
| `tests/test_key_loaders.py` | Offline tests of the key-based loaders with mocked responses | loaders |
| `tools/gen_loader_docs.py` | Regenerates `docs/DATA_LOADERS_API.md` | loaders |
| `docs/` | Guides (see below) | |

The newsletter follows a downward dependency flow (config -> data_loading -> util -> styling -> main). The
Streamlit dashboard is a separate consumer of config, the loaders, news client and shared styling helpers.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # optional: add API keys (docs/API_KEYS.md)
python tools/check_sources.py                            # optional: which sources are reachable today?
python Newsletter.py
```

## Interactive dashboard

Run the Streamlit dashboard from the project root:

```bash
streamlit run dashboard/app.py
```

It reuses the loaders in `data_loading.py`, the news client in `news_rss_feed_client.py`, and settings in
`config.py`. The app applies the active `config.THEME` and the shared `styling.style_figure` function, so its
palette and charts track the newsletter theme. Data is cached in the dashboard for 15 minutes; use **Refresh
data** to clear the cache. The dashboard is read-only and does not build or email a newsletter. It includes
market performance and risk, spreads, correlations, futures curves, EIA inventories, CFTC positioning, gas
storage scenarios, power price drivers and generation, macro rates and credit, and topic-filterable RSS news.

PNG export of the charts uses `kaleido`, which needs a Chrome / Chromium. If charts are missing run
`plotly_get_chrome` once (installed with kaleido). Charts that cannot be exported are replaced by a short note.

## How a run works

1. `get_report_window()` computes calendar week, report week (on weekends: the coming week) and look-back dates.
2. For every name in `config.ENABLED_SECTIONS` the matching `section_*` builder in `Newsletter.py` is called.
   Each builder calls loaders, then styling helpers, and returns a list of flowables.
   **A failing section is logged and skipped; the rest of the newsletter is still produced.**
3. The same flowables are written twice: to the PDF (reportlab) and, through the `_html` twin that every
   styling helper attaches, to the e-mail HTML. A section is therefore written once and appears in both formats.
4. HTML is saved with embedded images (`.html`), a cid variant is wrapped into a MIME message (`.eml`) and kept in memory for sending.

## Sections (order set in `config.ENABLED_SECTIONS`)

Energy dashboard with trading takeaways, a rule-based directional bias scorecard for the energy futures
(trend, curve, storage and positioning), energy prices and performance, spreads (3-2-1 crack, Brent-WTI, TTF-HH),
risk monitor and correlations, forward curves and term structure, US fundamentals (EIA, 5-year bands), positioning
(CFTC managed money), German power (day-ahead, price statistics and drivers, clean spark spread, generation mix),
energy headlines, economic calendar (energy-relevant rows shaded), performance tables, euro yield curve, Eurex events
and statistics, German bond auctions, Euribor, general market news.

Also included: central bank rates (BIS), sovereign ratings, curve formations, corporate credit spreads, German government
bond duration proxies (instead of the blocked Bund futures feed), a seven-day weather-based wind, solar and temperature outlook,
and computer RAM prices (US retail DDR5 kits and DRAM spot chips in USD, GeniusTechLab/MemoryIndex free feed, CC BY 4.0).

**Factor Olympics** compares small-cap, large-cap, momentum, value, quality, low-volatility and profitability ETF
proxies with SPY, ranking YTD return and charting adjusted-price history. These are long-only ETF proxies, not academic
long-short factor portfolios. Power analysis includes Rebase Grid price and grid-balance actuals, Energy Quantified
EPEX spot profiles, EEX German Base/Peak settlements, and a **Power Trading Benchmarks** chapter with a graph above a
comparison table. Benchmark returns are front-month price proxies, without a separately simulated roll schedule,
transaction costs or collateral interest.

Sections that need an API key (EU gas storage and fill outlook, LNG send-out, ENTSO-E cross-border prices, TSO forecasts, forecast accuracy, cross-border flows, imbalance and outages, Energy Quantified forecasts, model accuracy and futures) are already built in. Rebase Grid retries open access without a key if the configured key is rejected. See [docs/API_KEYS.md](docs/API_KEYS.md).
Known remaining limits are listed in [docs/MAINTENANCE.md](docs/MAINTENANCE.md).

## Guides

- [docs/EXTENDING.md](docs/EXTENDING.md): add a data source, a section, a chart, a new output channel (step by step, with templates)
- [docs/DASHBOARD.md](docs/DASHBOARD.md): dashboard pages, interactive analysis, data refresh and theme
- [docs/THEMING.md](docs/THEMING.md): colour presets, one-line theme switch, custom palettes
- [docs/MAINTENANCE.md](docs/MAINTENANCE.md): weekly / monthly routine, troubleshooting table, fragile sources, scheduling
- [docs/DATA_LOADERS.md](docs/DATA_LOADERS.md): using the loader classes in other projects, conventions
- [docs/DATA_LOADERS_API.md](docs/DATA_LOADERS_API.md): generated reference of every loader method
- [docs/API_KEYS.md](docs/API_KEYS.md): which sources need a key, how to get and set it, how to switch the sections on
- [docs/EMAIL.md](docs/EMAIL.md): HTML body, inline images, client integration, compatibility

## Data sources

Keyless: Yahoo Finance (prices, futures, bond ETFs), Energy-Charts / Fraunhofer ISE (German power), Open-Meteo (weather), EIA (US inventories), CFTC
(positioning), ECB (yield curve), BIS (policy rates), FRED (credit spreads, US Treasuries), Wikipedia (ratings), TradingView (economic calendar), Deutsche Finanzagentur (auctions), Eurex,
Euribor-rates.eu, the GeniusTechLab/MemoryIndex RAM price feed, the FinNews library and the RSS feeds listed in `config.py`. With keys: GIE AGSI+, ENTSO-E, Energy Quantified and Rebase Grid (which may also permit open access). Respect each provider's terms of use. Yahoo, TTF and
carbon series are indicative proxies, not exchange settlements; verify levels before trading on them.

## Conventions

- Every function has type hints and a docstring. Keep it that way (see EXTENDING.md for the audit snippet).
- Loaders return pandas objects only, never styled objects. Styling never downloads anything.
- All tunable values live in `config.py`; no magic numbers in loaders or sections.
