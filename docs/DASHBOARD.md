# Interactive dashboard

Run the dashboard from the project root after installing `requirements.txt`:

```bash
streamlit run dashboard/app.py
```

The dashboard is a read-only interface to the project's existing data loaders. It does not generate the PDF or
send e-mail. It loads `.env` from the project root when available and uses the same settings as the newsletter in
`config.py`.

## Pages and analysis

| Page | Contents |
|---|---|
| Overview | Price and daily-change tiles, indexed relative performance, return correlation matrix, energy spreads |
| Markets & risk | Selectable price histories, realised volatility, volatility percentile, 52-week range position, moving-average gap, commodity futures curves and curve shape |
| Energy fundamentals | EIA inventory levels and seasonal bands, CFTC managed-money positioning and percentiles, gas storage seasonal range, flows and mechanical outlook scenarios |
| Power | German day-ahead prices and distribution, rolling price statistics, price versus residual load, generation mix, clean spark spread, weather-derived outlook and ENTSO-E forecast errors |
| Macro | Yield curve formations, central bank rates, credit spreads, ECB yield curve and economic calendar |
| News | Energy, market and economic feeds with a configurable lookback; energy headlines can be filtered by topic |

The Energy news topic labels are assigned from headline and summary keywords. They are intended for navigation, not
as model-generated classifications. A feed can return no rows if the publisher is unavailable or no stories match
the lookback window.

## Controls and data availability

- The sidebar history control changes the analysis window where the loader supports it.
- Select instruments, CFTC markets, gas regions, seasonal series, and news topics from the page controls.
- **Refresh data** clears both the Streamlit cache and each loader's per-instance cache. Otherwise results are
  cached for 15 minutes.
- Key-protected sources remain unavailable until their credentials are set; see [API_KEYS.md](API_KEYS.md).
- Use [MAINTENANCE.md](MAINTENANCE.md) and `python tools/check_sources.py` to investigate live source failures.

## Theme

The dashboard reads the active palette from `config.THEME` and applies the shared Plotly style helper from
`styling.py`. Change `THEME_NAME` or `THEME_OVERRIDES` in `config.py` to update the newsletter and dashboard
together; see [THEMING.md](THEMING.md).
