# Theming: change the look in one place

All colours live in `config.py` in the block `THEME_NAME / THEMES / THEME`. Nothing in `styling.py` or `Newsletter.py` contains a hex colour any more.

## Switch the whole look (10 seconds)
Set `THEME_NAME` in `config.py` to one of: `navy_magenta` (default), `graphite_teal`, `corporate_blue`, `forest_amber`. Re-run; PDF, charts, e-mail HTML, cover and the Streamlit dashboard all follow. The dashboard reads `cfg.THEME` for its page palette and uses the shared `styling.style_figure` helper for Plotly charts.

## Change a single colour
```python
THEME_OVERRIDES = {"brand": "#c0392b", "highlight": "#fff3cd"}
```

## Create your own preset
Add an entry to `THEMES`; only list what differs from `_BASE_THEME`:
```python
THEMES["my_house_style"] = {"primary": "#002b5c", "brand": "#e4002b", "zebra": "#f5f7fa"}
THEME_NAME = "my_house_style"
```

## Colour roles
| Key | Used for |
|---|---|
| primary | titles, table header bands, cover band, first chart colour |
| brand | accent rule, links, heatmap high end, second chart colour |
| teal, orange, gold, neutral | chart colours 3 to 6 (teal = wind, orange = gas) |
| neutral_light | reference series (history, other) |
| text, grey_dark | body text, chart text |
| header_text, cover_kicker, cover_sub | text on the primary band and cover |
| zebra, grid, highlight | alternate rows, table lines, highlighted rows |
| page_bg, paper | e-mail background and the white sheet; chart background |
| axis | chart axes, zero lines |
| positive_bg/text, negative_bg/text | up/down cells in performance tables |
| solar, hydro, biomass, lignite, hard_coal | generation-mix colours |

Per-series colours (for example `POWER_COLOR_MAP`, `CUSTOM_COLOR_MAP`) are built from these roles right below the theme block; edit them there if one series needs its own colour. Fonts and sizes are separate (`_FONT` and the paragraph styles in `styling.py`).

In code, read colours with `cfg.THEME["brand"]`; never write hex values into section code.
