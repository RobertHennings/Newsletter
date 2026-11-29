"""Interactive, read-only Streamlit view of the Financial Newsletter data."""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as cfg  # noqa: E402
from data_loading import (  # noqa: E402
    EnergyFundamentalsLoader,
    EntsoeLoader,
    GasStorageLoader,
    MacroDataLoader,
    MarketDataLoader,
    PowerDataLoader,
    WeatherDataLoader,
    load_env_file,
)
from news_rss_feed_client import NewsFeedClient  # noqa: E402
from styling import style_figure  # noqa: E402

st.set_page_config(page_title="Financial Markets Dashboard", page_icon="📈", layout="wide")


def _apply_report_theme() -> None:
    """Mirror the report's active palette, paper background, type and accent rules."""
    theme = cfg.THEME
    st.markdown(
        f"""
        <style>
        :root {{
          --primary-color: {theme['brand']};
          --background-color: {theme['page_bg']};
          --secondary-background-color: {theme['zebra']};
          --text-color: {theme['text']};
          --font: sans-serif;
        }}
        html, body, [class*="css"] {{ font-family: Arial, Helvetica, sans-serif; }}
        [data-testid="stAppViewContainer"] {{ background: {theme['page_bg']}; color: {theme['text']}; }}
        [data-testid="stHeader"] {{ background: transparent; }}
        [data-testid="stMain"] .block-container {{
          background: {theme['paper']}; max-width: 1500px; padding: 2rem 2.5rem 3rem;
          border-top: 4px solid {theme['brand']};
        }}
        [data-testid="stSidebar"] {{ background: {theme['primary']}; }}
        [data-testid="stSidebar"] * {{ color: {theme['header_text']}; }}
        [data-testid="stSidebar"] [data-baseweb="slider"] [role="slider"] {{ background: {theme['brand']}; }}
        h1, h2, h3 {{ color: {theme['primary']} !important; font-family: Arial, Helvetica, sans-serif; }}
        h2, h3 {{ border-bottom: 2px solid {theme['brand']}; padding-bottom: .3rem; }}
        [data-testid="stMetric"] {{ background: {theme['zebra']}; border-top: 3px solid {theme['brand']}; padding: .8rem; }}
        [data-testid="stMetricLabel"] {{ color: {theme['neutral']} !important; }}
        [data-testid="stDataFrame"] {{ border: 1px solid {theme['grid']}; }}
        [data-testid="stAlert"] {{ border-color: {theme['brand']}; }}
        .stButton button {{ border-color: {theme['brand']}; color: {theme['primary']}; }}
        .stButton button:hover {{ background: {theme['brand']}; color: {theme['header_text']}; }}
        a {{ color: {theme['brand']} !important; }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _plotly_chart(figure: Any) -> None:
    """Apply the report's Plotly styling to every dashboard chart."""
    st.plotly_chart(style_figure(figure))


_apply_report_theme()


@st.cache_resource
def _loaders() -> dict[str, Any]:
    """Create reusable project loaders once per dashboard process."""
    load_env_file(str(ROOT / ".env"))
    market = MarketDataLoader.from_config(cfg)
    return {
        "market": market,
        "macro": MacroDataLoader.from_config(cfg),
        "power": PowerDataLoader.from_config(cfg, market=market),
        "fundamentals": EnergyFundamentalsLoader.from_config(cfg),
        "weather": WeatherDataLoader.from_config(cfg),
        "gas": GasStorageLoader.from_config(cfg),
        "entsoe": EntsoeLoader.from_config(cfg),
        "news": NewsFeedClient.from_config(cfg),
    }


@st.cache_data(ttl=900, show_spinner=False)
def _data(source: str, method: str, args: tuple = (), kwargs: dict | None = None) -> Any:
    """Cache loader results briefly so moving around the dashboard does not redownload data."""
    return getattr(_loaders()[source], method)(*(args or ()), **(kwargs or {}))


def _panel(title: str, source: str, method: str, *args: Any, **kwargs: Any) -> Any | None:
    """Run one optional data panel and show useful provider/API-key errors inline."""
    with st.spinner(f"Loading {title.lower()}…"):
        try:
            result = _data(source, method, tuple(args), kwargs)
        except Exception as exc:  # individual providers should not take down the whole dashboard
            st.warning(f"{title} is unavailable: {exc}")
            return None
    if result is None or (isinstance(result, pd.DataFrame) and result.empty):
        st.info(f"No {title.lower()} data was returned.")
        return None
    return result


def _chart_frame(data: pd.DataFrame, index_name: str = "Date") -> pd.DataFrame:
    frame = data.copy()
    frame.index.name = frame.index.name or index_name
    return frame.reset_index()


def _news_view(label: str, news: pd.DataFrame) -> None:
    if news is None:
        return
    if news.empty:
        st.info(f"No {label.lower()} in the selected period.")
        return
    view = news.copy()
    view["Published"] = pd.to_datetime(view["Published"], errors="coerce").dt.strftime("%Y-%m-%d %H:%M")
    if "Topic" in view:
        topics = ["All"] + sorted(view["Topic"].dropna().unique().tolist())
        chosen = st.selectbox(f"Filter {label} by topic", topics, key=f"topic_{label}")
        if chosen != "All":
            view = view[view["Topic"] == chosen]
    columns = [c for c in ["Published", "Topic", "Source", "Title", "Summary", "Link"] if c in view]
    column_config = {"Link": st.column_config.LinkColumn("Link", display_text="Open story")}
    st.dataframe(view[columns], hide_index=True, use_container_width=True, column_config=column_config)


loaders = _loaders()
st.title("Financial Markets Dashboard")
st.caption("Interactive view of the newsletter’s market, energy, macro and news data. Values are indicative; confirm with primary market sources.")

with st.sidebar:
    st.header("Explore")
    page = st.radio("Dashboard", ["Overview", "Markets & risk", "Energy fundamentals", "Power", "Macro", "News"], label_visibility="collapsed")
    days = st.slider("History window (days)", min_value=7, max_value=365, value=90, step=7)
    if st.button("Refresh data"):
        _data.clear()
        for loader in loaders.values():
            loader.clear_cache()
        st.rerun()
    st.caption("Data cache: 15 minutes. Refresh clears dashboard and loader caches.")


if page == "Overview":
    st.subheader("Market snapshot")
    perf = _panel("Market snapshot", "market", "get_performance_table", cfg.ENERGY_FUTURES)
    if perf is not None:
        key_names = [name for name in cfg.KPI_TILES if name in perf.index]
        metrics = st.columns(max(1, len(key_names)))
        for col, name in zip(metrics, key_names):
            row = perf.loc[name]
            col.metric(name, f"{row['Price']:,.2f}" if pd.notna(row["Price"]) else "—", f"{row['1-Day %']:+.2f}%" if pd.notna(row["1-Day %"]) else None)
        st.dataframe(perf)
    left, right = st.columns(2)
    with left:
        st.markdown("#### Relative performance")
        universe = {**cfg.ENERGY_FUTURES, **cfg.ENERGY_EQUITIES}
        selected = st.multiselect("Instruments", list(universe), default=list(cfg.ENERGY_REBASE_NAMES), key="overview_rebase")
        if selected:
            frame = _panel("Relative performance", "market", "get_rebased_prices", {n: universe[n] for n in selected}, days)
            if frame is not None:
                _plotly_chart(px.line(frame, x="Date", y="Index", color="Instrument", title=f"Indexed performance (start = 100, {days} days)"))
    with right:
        st.markdown("#### Cross-asset correlations")
        corr = _panel("Correlation matrix", "market", "get_correlation_matrix", days)
        if corr is not None:
            _plotly_chart(px.imshow(corr, text_auto=".2f", color_continuous_scale=[(0, cfg.THEME["primary"]), (0.5, cfg.THEME["paper"]), (1, cfg.THEME["brand"])], zmin=-1, zmax=1, aspect="auto"))
    st.markdown("#### Energy spreads")
    spreads = _panel("Energy spreads", "market", "get_energy_spreads", days)
    if spreads is not None:
        _plotly_chart(px.line(_chart_frame(spreads), x=spreads.index, y=spreads.columns, labels={"x": "Date", "value": "Spread"}))


elif page == "Markets & risk":
    st.subheader("Price history and risk")
    universe = {**cfg.ENERGY_FUTURES, **cfg.ENERGY_EQUITIES}
    selected = st.multiselect("Instruments", list(universe), default=list(cfg.ENERGY_FUTURES)[:4], key="market_instruments")
    if selected:
        hist = _panel("Price history", "market", "get_price_history", {n: universe[n] for n in selected}, days)
        if hist is not None:
            _plotly_chart(px.line(_chart_frame(hist), x=hist.index, y=hist.columns, labels={"x": "Date", "value": "Price"}))
    risk = _panel("Risk statistics", "market", "get_market_risk_table", universe)
    if risk is not None:
        st.markdown("#### Realised volatility, range position and moving average gap")
        st.dataframe(risk, hide_index=True)
        numeric = [c for c in risk.select_dtypes(include=np.number).columns if c != "Price"]
        if numeric:
            metric = st.selectbox("Compare risk measure", numeric)
            _plotly_chart(px.bar(risk, x="Instrument", y=metric, color="Instrument"))
    st.markdown("#### Futures curve and curve shape")
    curve_labels = {"Brent": ("BZ", "Brent"), "WTI": ("CL", "WTI"), "Henry Hub": ("NG", "Henry Hub")}
    selected_curve = st.selectbox("Commodity curve", list(curve_labels))
    root, label = curve_labels[selected_curve]
    curve = _panel(f"{label} futures curve", "market", "get_commodity_futures_curve", root, label)
    if curve is not None:
        _plotly_chart(px.line(curve, x="Expiry", y="Close", markers=True, title=f"{label} futures curve"))
        st.dataframe(_loaders()["market"].get_curve_structure({label: curve}), hide_index=True)


elif page == "Energy fundamentals":
    st.subheader("Inventories and positioning")
    a, b = st.columns(2)
    with a:
        st.markdown("#### EIA inventory balance")
        eia = _panel("EIA inventory summary", "fundamentals", "get_eia_summary")
        if eia is not None:
            st.dataframe(eia, hide_index=True)
            names = [n for n in cfg.EIA_BAND_SERIES if n in cfg.EIA_SERIES]
            series = st.selectbox("Seasonal inventory series", names)
            band = _panel("EIA seasonal range", "fundamentals", "get_eia_seasonal_band", series)
            if band is not None:
                _plotly_chart(px.line(band, x="Week", y=[c for c in ["Avg", "Min", "Max", "Current"] if c in band], title=series))
    with b:
        st.markdown("#### Managed-money positioning")
        pos = _panel("CFTC positioning", "fundamentals", "get_cftc_positioning")
        if pos is not None:
            summary = _loaders()["fundamentals"].get_positioning_summary(pos)
            st.dataframe(summary, hide_index=True)
            markets = st.multiselect("Markets", sorted(pos["Market"].unique()), default=[x for x in cfg.CFTC_PLOT_MARKETS if x in pos["Market"].unique()], key="cftc_markets")
            if markets:
                _plotly_chart(px.line(pos[pos["Market"].isin(markets)], x="Date", y="Net % OI", color="Market", title="Managed money net position (% of open interest)"))
    st.markdown("#### European gas storage")
    gas = _panel("Gas storage summary", "gas", "get_gas_storage_summary")
    if gas is not None:
        st.dataframe(gas, hide_index=True)
        region = st.selectbox("Storage region", list(cfg.GAS_STORAGE_REGIONS))
        band = _panel("Storage seasonal range", "gas", "get_gas_storage_band", region)
        if band is not None:
            _plotly_chart(px.line(band, x="Week", y=[c for c in ["Avg", "Min", "Max", "Current"] if c in band], title=f"{region} storage fill: seasonal comparison"))
        flows = _panel("Storage flows", "gas", "get_gas_storage_flows", region, days)
        if flows is not None:
            _plotly_chart(px.line(_chart_frame(flows, "Gas day"), x=flows.index, y=[c for c in ["Injection", "Withdrawal", "7d net"] if c in flows], title="Injection and withdrawal (GWh/day)"))
        outlook = _panel("Storage outlook scenarios", "gas", "get_gas_storage_outlook", region)
        if outlook is not None:
            st.caption("Mechanical run-rate and prior-year scenarios; these are not forecasts.")
            st.dataframe(outlook, hide_index=True)


elif page == "Power":
    st.subheader("German power market")
    price = _panel("Day-ahead prices", "power", "get_day_ahead_prices", min(days, 30), 1)
    if price is not None:
        left, right = st.columns([2, 1])
        with left:
            _plotly_chart(px.line(price, x="Time", y="Price", title="DE-LU hourly day-ahead price (EUR/MWh)"))
        with right:
            st.markdown("#### Price distribution")
            _plotly_chart(px.histogram(price, x="Price", nbins=40))
            stats = _loaders()["power"].get_power_price_stats(price)
            st.dataframe(stats, hide_index=True)
    fundamental_days = min(days, 180)
    fundamentals = _panel("Power price drivers", "power", "get_power_fundamentals", fundamental_days)
    if fundamentals is not None:
        st.markdown("#### Price versus residual load")
        _plotly_chart(px.scatter(fundamentals, x="Residual", y="Price", color="RE share %", trendline=None, opacity=.55, title="Hourly price against residual load (GW)"))
        x = pd.to_numeric(fundamentals["Residual"], errors="coerce")
        y = pd.to_numeric(fundamentals["Price"], errors="coerce")
        valid = x.notna() & y.notna()
        if valid.sum() > 2:
            slope, intercept = np.polyfit(x[valid], y[valid], 1)
            corr = x[valid].corr(y[valid])
            c1, c2, c3 = st.columns(3)
            c1.metric("Price-residual load correlation", f"{corr:.2f}")
            c2.metric("Linear sensitivity", f"{slope:.2f} €/MWh per GW")
            c3.metric("Sample hours", f"{valid.sum():,}")
        with st.expander("Power fundamentals data"):
            st.dataframe(fundamentals, hide_index=True)
    left, right = st.columns(2)
    with left:
        generation = _panel("Generation mix", "power", "get_power_generation", min(days, 90))
        if generation is not None:
            _plotly_chart(px.area(generation, x="Date", y="GW", color="Technology", color_discrete_map=cfg.POWER_COLOR_MAP, title="German generation mix (daily average GW)"))
    with right:
        spark = _panel("Clean spark spread", "power", "get_clean_spark_spread", min(days, 180))
        if spark is not None:
            _plotly_chart(px.line(_chart_frame(spark), x=spark.index, y="Clean spark spread", title="Indicative clean spark spread (EUR/MWh)"))
    outlook = _panel("Weather-driven renewables outlook", "weather", "get_daily_outlook")
    if outlook is not None:
        st.markdown("#### Weather-driven supply and heating indicators")
        st.dataframe(outlook, hide_index=True)
        st.caption("Weather-derived generation indicators are directional estimates, not TSO forecasts.")
    errors = _panel("ENTSO-E forecast errors", "entsoe", "get_forecast_error")
    if errors is not None:
        st.markdown("#### Forecast error")
        st.dataframe(errors.tail(100), hide_index=True)


elif page == "Macro":
    st.subheader("Rates, credit and macro regime")
    left, right = st.columns(2)
    with left:
        formations = _panel("Yield curve formations", "macro", "get_curve_formations")
        if formations is not None:
            st.markdown("#### Curve signals")
            st.dataframe(formations, hide_index=True)
        rates = _panel("Central bank policy rates", "macro", "get_central_bank_rates")
        if rates is not None:
            st.markdown("#### Central bank rates")
            st.dataframe(rates, hide_index=True)
    with right:
        credit = _panel("Credit spreads", "macro", "get_credit_spreads")
        if credit is not None:
            st.markdown("#### Credit spreads")
            _plotly_chart(px.line(_chart_frame(credit), x=credit.index, y=credit.columns))
        ecb = _panel("ECB yield curve", "macro", "get_ecb_yield_curve")
        if ecb is not None:
            summary, long_curve = ecb
            st.markdown("#### ECB AAA yield curve")
            if long_curve is not None and not long_curve.empty:
                _plotly_chart(px.line(long_curve, x="Gov. Bond Maturity", y="Gov. Bond Yield", color="T Comp", markers=True))
            st.dataframe(summary, hide_index=True)
    calendar_start = st.date_input("Calendar from", value=date.today())
    calendar = _panel("Economic calendar", "macro", "get_economic_calendar", pd.Timestamp(calendar_start))
    if calendar is not None:
        st.dataframe(calendar, hide_index=True)


else:  # News
    st.subheader("News and RSS monitor")
    lookback = st.slider("Look back (days)", 1, 30, 7, key="news_lookback")
    since = pd.Timestamp.now() - pd.Timedelta(days=lookback)
    tabs = st.tabs(["Energy", "Markets", "Economics"])
    with tabs[0]:
        news = _panel("Energy news", "news", "get_energy_news", since)
        if news is not None:
            topic_terms = {
                "Oil & refining": ["oil", "crude", "brent", "opec", "refinery", "gasoline", "diesel"],
                "Gas & LNG": ["gas", "lng", "ttf", "pipeline", "storage", "henry hub"],
                "Power & renewables": ["power", "electricity", "wind", "solar", "renewable", "grid", "battery", "nuclear"],
                "Carbon & climate": ["carbon", "emission", "climate", "eua"],
                "Policy & security": ["sanction", "policy", "regulation", "tariff", "security"],
            }
            search_text = (news["Title"].fillna("") + " " + news["Summary"].fillna("")).str.lower()
            news = news.copy()
            news["Topic"] = "Other"
            for topic, terms in topic_terms.items():
                pattern = "|".join(re.escape(term) for term in terms)
                mask = search_text.str.contains(pattern, regex=True)
                news.loc[mask & news["Topic"].eq("Other"), "Topic"] = topic
            _news_view("Energy news", news)
    with tabs[1]:
        _news_view("Market news", _panel("Market news", "news", "get_market_news", since))
    with tabs[2]:
        _news_view("Economic news", _panel("Economic news", "news", "get_economics_news", since))
    st.caption("RSS availability depends on each publisher. Empty results can reflect an unavailable feed or a quiet lookback window.")
