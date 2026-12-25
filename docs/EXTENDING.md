# Extending the project

Every addition follows the same five steps. Typical effort: 30 to 60 minutes for a new data source plus section.

1. **Settings** into `config.py` (URLs, tickers, windows, colours).
2. **Loader method** (or class) in `data_loading.py`.
3. **Chart / table helper** in `styling.py` only if the existing ones do not fit.
4. **Section builder** `section_<name>(win)` in `Newsletter.py`, registered in `SECTION_BUILDERS`.
5. **Switch it on** by adding the name to `ENABLED_SECTIONS` in `config.py`, then add a check to `tools/check_sources.py`.

## Worked example: add Brent time-spreads from a new CSV source

**1. config.py**
```python
BRENT_SPREAD_URL = "https://example.com/brent_spreads.csv"
ENABLED_SECTIONS = [..., "brent_spreads", ...]       # position in list = position in report
```

**2. data_loading.py** (inside the matching class, e.g. `MarketDataLoader`)
```python
BRENT_SPREAD_URL = "https://example.com/brent_spreads.csv"      # class default, same name as in config.py

@cached
def get_brent_spreads(self, days: Optional[int] = None) -> pd.DataFrame:
    """Daily Brent M1-M2 and M1-M6 spreads in USD/bbl; columns M1-M2, M1-M6; index = date."""
    df = self.read_csv_url(self.BRENT_SPREAD_URL, parse_dates=["Date"], index_col="Date")
    return df.tail(days or 180)
```
`from_config(cfg)` picks up the value from `config.py` automatically because the names match.

**3. Newsletter.py**
```python
def section_brent_spreads(win: Window) -> List:
    """Brent prompt spreads: chart and latest values."""
    df = MARKET.get_brent_spreads()
    fig = st.panel_chart(df)                       # one panel per column
    return [st.heading("Brent Time Spreads", "USD/bbl, last 180 days"),
            *_chart_or_note(fig, "BrentSpreads.png", height=480),
            *st.bullets([f"M1-M2 is {df['M1-M2'].iloc[-1]:+.2f} USD/bbl."]),
            st.source_note("Example provider.")]

SECTION_BUILDERS["brent_spreads"] = ("Brent Time Spreads", section_brent_spreads)   # or add to the dict literal
```

**4. tools/check_sources.py**: add `"market: brent spreads": lambda: MARKET.get_brent_spreads(),` to `CHECKS`.

Run `python Newsletter.py`; the section appears in PDF and HTML automatically.

## Building blocks for sections

All helpers are in `styling.py`; each returns a flowable with an HTML twin attached, so PDF and e-mail stay identical.

| Helper | Use |
|---|---|
| `st.heading(title, subtitle)` | section title with accent rule |
| `st.kpi_tiles([{label, value, change, caption}, ...])` | headline tiles |
| `st.build_table(df, style, col_widths, wrap_cols, html_cols, highlight_rows)` | any DataFrame; numbers auto right-aligned |
| `st.build_performance_table({title: df})` | green / red performance blocks |
| `st.build_news_table(df)` | clickable headlines |
| `st.bullets([...])`, `st.note(text)`, `st.source_note(text)` | text; reportlab mini-markup (`<b>`, `<font color>`, `<a href>`) |
| `st.line_chart / bar_chart / panel_chart / multi_panel_chart / band_chart / heatmap_chart / session_strip_chart` | plotly figures in the house style; market-data provenance/freshness rows use `build_table` in the Source Status appendix |
| `_chart_or_note(fig, filename, height)` (main file) | export PNG and wrap as image, or a note if export failed |
| `KeepTogether([...])` | keep a caption and its chart on one PDF page |

Rules that keep both outputs working:
- Always build content with these helpers (a raw reportlab `Paragraph` has no HTML twin and is silently left out of the e-mail).
- Pre-format numbers to strings (`f"{v:+.1f}%"`) before `build_table`; the table only right-aligns what looks numeric.
- Long tables are cut to `HTML_MAX_TABLE_ROWS` in the e-mail only; the PDF keeps all rows.
- Keep every figure at the standard width (`config.CHART_WIDTH`); height is a parameter of `_chart_or_note`.

## Recipes

**New RSS source.** Add `"Name": "https://feed-url"` to `ENERGY_RSS_FEEDS` (or `GENERIC_RSS_FEEDS`) in `config.py`. Nothing else.

**New instrument in tables / charts.** Add `"Display name": "YAHOO_TICKER"` to `ENERGY_FUTURES` (or `ENERGY_EQUITIES`, `PERFORMANCE_GROUPS`). Add the name to `ENERGY_REBASE_NAMES` to include it in the rebased chart and `CORRELATION_TICKERS` for the heatmap.

**New CFTC market / EIA series.** Add to `CFTC_MARKETS` (exact market name of the CFTC disaggregated report) or `EIA_SERIES` (`label: (area, series_id, divisor, unit)`; ids are in the EIA file URL, e.g. `WCESTUS1`). Add the label to `CFTC_PLOT_MARKETS` / `EIA_BAND_SERIES` to chart it.

**Other power market (e.g. France).** Set `POWER_COUNTRY = "fr"` and `POWER_BIDDING_ZONE = "FR"`; check generation group names in `POWER_GENERATION_GROUPS` against the Energy-Charts `public_power` response.

**New trading takeaway.** Add a small nested function to `_trading_takeaways()` in `Newsletter.py` and register it in the final `for fn in (...)` tuple. Each takeaway is isolated: if it fails it is skipped.

**Different section order / subset.** Reorder or remove names in `ENABLED_SECTIONS`. Removing a name removes it from PDF, HTML and the contents list.

**New output channel (Slack, Teams, web page).** `build_report()` returns `ReportFiles` (pdf, html, eml, `html_cid`, `images`). Write another sender next to `send_newsletter()` and call it from `main()`. The HTML in `files.html` is self-contained and can be published as is.

**Another colour theme.** Change the palette constants at the bottom of `config.py` (`NAVY`, `BRAND_COLOR`, ...). Both PDF and HTML read them.

**Logo.** Put the file in `Graphs_Logos/` and set `LOGO_FILE`; extend `_draw_cover` in `styling.py` to draw it (a few lines with `canvas.drawImage`).

## Quality checks before committing

```bash
python tools/check_sources.py                  # sources alive?
python tools/gen_loader_docs.py                # refresh the loader reference
python - <<'PY'                                # every function needs type hints and a docstring
import ast, pathlib
for f in pathlib.Path(".").glob("*.py"):
    for n in ast.walk(ast.parse(f.read_text())):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not ast.get_docstring(n): print(f, n.name, "missing docstring")
            if n.returns is None and n.name != "__init__": print(f, n.name, "missing return type")
            for a in n.args.args + n.args.kwonlyargs:
                if a.annotation is None and a.arg not in ("self", "cls"): print(f, n.name, a.arg, "missing hint")
PY
python Newsletter.py                    # full run; open the PDF and the .html
```


## Template: a loader that needs an API key

```python
class MyVendorLoader(BaseLoader):
    """One-line description of the source and where to get the key."""

    API_KEY_ENV = "MYVENDOR_API_KEY"          # read from the environment / .env
    MYVENDOR_URL = "https://api.example.com"
    MYVENDOR_SERIES = {"Label": "series-id"}  # settings in UPPER_CASE, overridable from config.py

    def get_series(self, label: str, days: int = 30) -> pd.DataFrame:
        """Daily values of one series: columns Time, Value."""
        data = self.http_get(f"{self.MYVENDOR_URL}/series/{self.MYVENDOR_SERIES[label]}",
                             headers={"Authorization": f"Bearer {self._api_key()}"}).json()
        return pd.DataFrame(data["values"])
```

`self._api_key()` raises `MissingApiKey` when no key is configured, so the section is skipped quietly. Then:
(1) create the object in `Newsletter.py` next to `GAS`, `ENTSOE`, `EQ`; (2) add a `section_*` function and register it in
`SECTION_BUILDERS`; (3) add the section name to `ENABLED_SECTIONS`; (4) add a line to `CHECKS` in `tools/check_sources.py`;
(5) document the key in `.env.example` and `docs/API_KEYS.md`. Test the parser against a saved sample response with
`unittest.mock.patch.object(BaseLoader, "http_get", ...)` before you have a live key.
